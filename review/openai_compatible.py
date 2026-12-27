"""A small OpenAI-compatible client: LM Studio, Ollama, vLLM, llama.cpp, ...

Only the endpoints this tool needs are used: GET /v1/models and
POST /v1/chat/completions.  No request is made until the translator asks for a
review or presses Test connection.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

import i18n

FORM_KEYS = {"", "_", "text", "string", "suggestion", "zero", "one", "two", "few", "many", "other"}


def _json_object(text) -> dict | None:
    """The first JSON object in [text], also when it is fenced or surrounded by prose."""
    value = str(text or "").strip()
    if not value:
        return None
    value = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", value)
    value = re.sub(r"\s*```$", "", value)
    start, end = value.find("{"), value.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(value[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _strip_json(text) -> str:
    """[text] without the JSON object it wraps, with leftover code fences removed."""
    value = str(text or "")
    start, end = value.find("{"), value.rfind("}")
    if start < 0 or end <= start:
        return value.strip()
    rest = value[:start] + value[end + 1 :]
    rest = re.sub(r"```[a-zA-Z0-9_-]*", "", rest).replace("```", "")
    return re.sub(r"\s{2,}", " ", rest).strip()


def _clean_value(value: str, depth: int = 0) -> str:
    text = value.strip()
    if depth > 3:
        return text
    parsed = _json_object(text)
    if parsed is not None:
        inner = _suggestion_map(parsed, depth + 1)
        if len(inner) == 1:
            return next(iter(inner.values()))
    return text


def _suggestion_map(value, depth: int = 0) -> dict:
    """A form -> translation map from a dict, a JSON string, or a plain translation."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(item, str) and item.strip():
                out[str(key)] = _clean_value(item, depth)
        return out
    if isinstance(value, str):
        parsed = _json_object(value)
        if parsed is not None:
            return _suggestion_map(parsed, depth + 1)
        return {"": value.strip()} if value.strip() else {}
    return {}


def _bare_map(value) -> dict:
    """A top-level `{"": "Salir"}` or `{"one": "..."}` map, without the review wrapper."""
    if not isinstance(value, dict) or not value:
        return {}
    if any(key in value for key in ("verdict", "suggestions", "suggestion", "notes", "error")):
        return {}
    if value.get("glossary_suggestions"):
        return {}
    if all(isinstance(item, str) for item in value.values()) and all(str(key) in FORM_KEYS for key in value):
        return value
    return {}


def _glossary_suggestions(value) -> list[dict]:
    """Glossary changes a model proposes, in the shapes models use.

    Accepts a list of objects (``english``/``spanish``/``forms``/``note``) or a
    plain ``{"english": "spanish"}`` map. Entries without both words are dropped,
    lengths are bounded, and the list is capped: these are proposals for a person
    to approve, never something applied automatically.
    """
    items = []
    if isinstance(value, list):
        items = value
    elif isinstance(value, dict):
        if any(key in value for key in ("english", "spanish", "term")):
            items = [value]
        else:
            items = [{"english": key, "spanish": item} for key, item in value.items()]
    out: list[dict] = []
    seen: set[str] = set()
    for item in items[:8]:
        if not isinstance(item, dict):
            continue
        english = item.get("english", item.get("term", ""))
        spanish = item.get("spanish", item.get("translation", ""))
        if not isinstance(english, str) or not isinstance(spanish, str):
            continue
        english = " ".join(english.split())[:120]
        spanish = " ".join(spanish.split())[:160]
        if not english or not spanish:
            continue
        key = english.casefold()
        if key in seen:
            continue
        seen.add(key)
        forms = item.get("forms")
        if isinstance(forms, str):
            forms = [forms]
        forms = [" ".join(str(form).split())[:80] for form in (forms or []) if str(form).strip()][:8]
        note = item.get("note", item.get("reason", ""))
        note = " ".join(str(note).split())[:300] if note else ""
        out.append({"english": english, "spanish": spanish, "forms": forms, "note": note})
        if len(out) >= 5:
            break
    return out


def normalize_review(value: dict) -> dict:
    """Accept the shapes models actually send, not only the one the prompt asks for."""
    result = dict(value)
    for key in ("glossary_suggestions", "glossary", "glossary_updates", "terms"):
        if key in result:
            suggestions = _glossary_suggestions(result.get(key))
            if suggestions:
                result["glossary_suggestions"] = suggestions
            break
    suggestions = _suggestion_map(result.get("suggestions"))
    if not suggestions and "suggestion" in result:
        suggestions = _suggestion_map(result.get("suggestion"))
    if not suggestions and "translations" in result:
        suggestions = _suggestion_map(result.get("translations"))
    if not suggestions:
        suggestions = _suggestion_map(_bare_map(result))
    result["suggestions"] = suggestions
    notes = result.get("notes")
    if isinstance(notes, str):
        notes = [notes]
    if not isinstance(notes, list):
        notes = []
    kept = []
    for note in notes:
        text = str(note)
        bare = _bare_map(_json_object(text) or {})
        if bare:
            for key, item in _suggestion_map(bare).items():
                suggestions.setdefault(key, item)
            rest = _strip_json(text)
            if rest:
                kept.append(rest)
            continue
        kept.append(text)
    result["notes"] = kept
    result.setdefault("glossary_suggestions", [])
    return result



def parse_review_changes(text) -> list[dict] | None:
    """Changes proposed by a review of all translations.

    Accepts the requested ``{"changes": [...]}`` object and the common aliases
    models use.  Returns None when the answer holds no JSON at all, so the caller
    can report a malformed batch instead of silently showing "no changes".
    """
    value = _json_object(text)
    items = None
    if isinstance(value, dict):
        for key in ("changes", "edits", "items", "suggestions", "issues", "corrections"):
            if key in value:
                candidate = value[key]
                if isinstance(candidate, list):
                    items = candidate
                    break
                if isinstance(candidate, dict):
                    items = [candidate]
                    break
                if candidate is None:
                    items = []
                    break
        if items is None and any(key in value for key in ("find", "old", "original")):
            items = [value]
        if items is None:
            items = []
    else:
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", str(text or "").strip())
        cleaned = re.sub(r"\s*```$", "", cleaned)
        start, end = cleaned.find("["), cleaned.rfind("]")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                items = parsed
        if items is None:
            return None
    out: list[dict] = []
    seen: set[tuple] = set()
    for item in items[:300]:
        if not isinstance(item, dict):
            continue
        entry = item.get("entry", item.get("entry_name", item.get("name", "")))
        form = item.get("form", item.get("key", item.get("quantity", "")))
        find = item.get("find", item.get("old", item.get("original", item.get("search", ""))))
        replace = item.get("replace", item.get("new", item.get("replacement", item.get("correction", ""))))
        kind = item.get("kind", item.get("type", item.get("category", "other")))
        reason = item.get("reason", item.get("note", item.get("explanation", item.get("message", ""))))
        if not isinstance(entry, str) or not isinstance(find, str) or not isinstance(replace, str):
            continue
        if form is None:
            form = ""
        if not isinstance(form, str):
            form = str(form)
        entry = entry.strip()
        if not entry or not find or find == replace:
            continue
        if len(find) > 1000 or len(replace) > 1000:
            continue
        kind = str(kind or "other").strip().casefold()
        if kind not in ("spelling", "grammar", "consistency", "wording", "punctuation", "other"):
            kind = "other"
        reason = " ".join(str(reason or "").split())[:400]
        key = (entry, form, find, replace)
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "entry": entry,
            "form": form,
            "find": find,
            "replace": replace,
            "kind": kind,
            "reason": reason,
        })
    return out


class ReviewError(Exception):
    pass


def normalize_endpoint(endpoint: str) -> str:
    """`http://localhost:1234`, `.../v1`, or a pasted full URL -> the /v1 base."""
    url = (endpoint or "").strip().rstrip("/")
    if not url:
        raise ReviewError(i18n.t("No endpoint is set. Open Settings and enter the server's address."))
    for suffix in ("/chat/completions", "/models"):
        if url.endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
    if not url.endswith("/v1"):
        url += "/v1"
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ReviewError(i18n.t("The endpoint must start with http:// or https://."))
    return url


def _readable_error(raw: str) -> str:
    """The server's own explanation, not a wall of JSON, when it gives one."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return raw.strip()[:500] or i18n.t("no explanation was sent.")
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("detail")
            if message:
                return str(message).strip()[:600]
        if isinstance(error, str) and error.strip():
            return error.strip()[:600]
        message = payload.get("message") or payload.get("detail")
        if message:
            return str(message).strip()[:600]
    return raw.strip()[:500] or i18n.t("no explanation was sent.")


def _request(url: str, *, api_key: str = "", body: dict | None = None, timeout: float = 60):
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", "replace")[:2000]
        detail = _readable_error(raw)
        raise ReviewError(i18n.t("The server answered HTTP {code}: {detail}", code=error.code, detail=detail)) from error
    except urllib.error.URLError as error:
        reason = getattr(error, "reason", error)
        raise ReviewError(i18n.t("Could not reach {url}: {reason}. Is the server running?", url=url, reason=reason)) from error
    except TimeoutError as error:
        raise ReviewError(i18n.t("{url} did not answer in {timeout} seconds.", url=url, timeout=f"{timeout:g}")) from error
    except json.JSONDecodeError as error:
        raise ReviewError(i18n.t("{url} did not answer with JSON.", url=url)) from error


def list_models(endpoint: str, api_key: str = "", timeout: float = 15) -> list[str]:
    url = normalize_endpoint(endpoint) + "/models"
    payload = _request(url, api_key=api_key, timeout=timeout)
    data = payload.get("data", payload if isinstance(payload, list) else [])
    models = []
    for item in data:
        if isinstance(item, dict):
            name = item.get("id") or item.get("name")
            if name:
                models.append(str(name))
    return sorted(set(models))


def _split_reasoning(content: str, reasoning: str = "") -> tuple[str, str]:
    """Separate inline think blocks that some servers leave inside content."""
    if "<think>" not in content:
        return content, reasoning
    kept: list[str] = []
    found: list[str] = []
    pos = 0
    while True:
        start = content.find("<think>", pos)
        if start < 0:
            kept.append(content[pos:])
            break
        kept.append(content[pos:start])
        end = content.find("</think>", start + len("<think>"))
        if end < 0:
            found.append(content[start + len("<think>"):])
            break
        found.append(content[start + len("<think>"):end])
        pos = end + len("</think>")
    parts = [reasoning.strip()] if reasoning.strip() else []
    parts.extend(part.strip() for part in found if part.strip())
    return "".join(kept), "\n\n".join(parts)


def chat_reply(endpoint: str, model: str, messages: list[dict], *, api_key: str = "", temperature: float = 0.2, timeout: float = 120, max_tokens: int = 700, disable_reasoning: bool = False) -> dict:
    """Return the answer and the model's reasoning separately.

    ``disable_reasoning`` asks servers that understand it (LM Studio, vLLM and
    recent OpenAI-compatible APIs) to skip thinking with reasoning_effort=none.
    """
    if not model:
        raise ReviewError(i18n.t("No model is set. Open Settings, fetch the models and pick one."))
    url = normalize_endpoint(endpoint) + "/chat/completions"
    body = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": int(max_tokens),
        "stream": False,
    }
    if disable_reasoning:
        body["reasoning_effort"] = "none"
    payload = _request(url, api_key=api_key, body=body, timeout=timeout)
    try:
        message = payload["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as error:
        raise ReviewError(i18n.t("The server answered without a message.")) from error
    if not isinstance(message, dict):
        raise ReviewError(i18n.t("The server answered without a message."))
    content = message.get("content")
    content = content if isinstance(content, str) else ""
    reasoning = message.get("reasoning_content")
    reasoning = reasoning if isinstance(reasoning, str) else ""
    content, reasoning = _split_reasoning(content, reasoning)
    return {"content": content, "reasoning": reasoning.strip()}


def chat(endpoint: str, model: str, messages: list[dict], *, api_key: str = "", temperature: float = 0.2, timeout: float = 120, max_tokens: int = 700, disable_reasoning: bool = False) -> str:
    reply = chat_reply(
        endpoint,
        model,
        messages,
        api_key=api_key,
        temperature=temperature,
        timeout=timeout,
        max_tokens=max_tokens,
        disable_reasoning=disable_reasoning,
    )
    content = reply["content"]
    if not content.strip() and reply["reasoning"].strip():
        # Thinking models may put the answer in reasoning_content when the
        # token budget ran out during reasoning.
        content = reply["reasoning"]
    return content


def parse_review(text: str) -> dict:
    """The model's JSON answer, or a readable fallback when it wrote prose."""
    cleaned = text.strip()
    value = _json_object(cleaned)
    if value is not None:
        return normalize_review(value)
    return {"verdict": "unclear", "notes": [text.strip()], "suggestions": {}}
