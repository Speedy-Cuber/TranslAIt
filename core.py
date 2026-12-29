"""The translation project: source and target files, state, history and checks.

One Project instance owns the files.  HTTP handlers call its methods under a lock;
nothing here talks to the network except `review_ai`, which is only called when the
translator asks for a review.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import tomllib
import unicodedata
from collections import Counter
from pathlib import Path

try:  # Python 3.11+
    import tomllib as _toml  # noqa: F401
except ImportError:  # pragma: no cover
    _toml = None

from formats import Entry, load as load_format, select as select_adapter
from rules import Rules
from rules import generic
from review import openai_compatible

import configedit
import i18n

TOOL_DIR = Path(__file__).resolve().parent
VALID_QUANTITY = re.compile(r"^[a-z]+$")
STOPWORDS = {
    "the", "and", "for", "with", "your", "you", "this", "that", "these", "those", "from", "into",
    "when", "what", "which", "while", "will", "have", "has", "are", "was", "were", "not", "but",
    "its", "their", "them", "they", "can", "may", "use", "using", "one", "two", "all", "any",
    "app", "pairfree", "settings", "device", "devices", "sound", "earbuds", "headphones",
}
REVIEW_ALL_MAX_ENTRIES = 20
REVIEW_ALL_MAX_CHARS = 6500
REVIEW_ALL_REFERENCE_LIMIT = 15


class ApiError(Exception):
    """A message the browser can show; no stack trace."""


class ConflictError(ApiError):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _project_key(source_path: Path, target_path: Path) -> str:
    """A short name for the file pair, used to keep each project's state apart."""
    pair = f"{Path(source_path).resolve()}|{Path(target_path).resolve()}"
    return hashlib.sha256(pair.encode("utf-8")).hexdigest()[:16]


_ANDROID_LOCALE_FOLDER = re.compile(
    r"^(?:[a-z]{2,3}(?:-r[A-Za-z]{2})?|b\+[a-z]{2,3}(?:\+[A-Za-z0-9]{3})?)$"
)
_JSON_LOCALE_FILE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,4})*$")


def _canonical_locale(code: str) -> str:
    """A locale code in one spelling: es-rCO and b+es+CO both become es-CO."""
    raw = str(code or "").strip()
    if raw.startswith("b+"):
        raw = "-".join(part for part in raw[2:].split("+") if part)
    parts = [part for part in raw.split("-") if part]
    if not parts:
        return ""
    out = [parts[0].lower()]
    for part in parts[1:]:
        if len(part) == 3 and part[0] in ("r", "R") and part[1:].isalpha():
            out.append(part[1:].upper())
        elif len(part) == 2 and part.isalpha():
            out.append(part.upper())
        else:
            out.append(part)
    return "-".join(out)


def _locale_translation_files(source_path: Path) -> list[tuple[str, Path]]:
    """Translation files beside a source file: (canonical locale, path), sorted."""
    source_path = Path(source_path)
    found: dict[str, Path] = {}
    if source_path.suffix.lower() == ".json":
        if not source_path.parent.is_dir():
            return []
        for candidate in sorted(source_path.parent.glob("*.json")):
            if candidate.resolve() == source_path.resolve():
                continue
            if not _JSON_LOCALE_FILE.fullmatch(candidate.stem):
                continue
            code = _canonical_locale(candidate.stem)
            if re.fullmatch(r"[a-z]{2,3}(?:-[A-Z0-9]{2,4})*", code):
                found.setdefault(code, candidate)
    else:
        values_dir = source_path.parent
        if values_dir.name != "values" or not values_dir.parent.is_dir():
            return []
        for folder in sorted(values_dir.parent.iterdir()):
            if not folder.is_dir() or not folder.name.startswith("values-"):
                continue
            raw = folder.name[len("values-"):]
            if not _ANDROID_LOCALE_FOLDER.fullmatch(raw):
                continue
            candidate = folder / source_path.name
            if not candidate.is_file():
                continue
            found.setdefault(_canonical_locale(raw), candidate)
    return sorted(found.items())


def _locale_rules_label(code: str) -> str:
    """The language name a matching rules file gives a localization, if any."""
    for path in sorted(configedit.RULES_DIR.glob("*.toml")):
        if _canonical_locale(path.stem) == code:
            return configedit.rules_language(path)
    return ""


def _atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, mode)
    os.replace(temporary, path)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _fold(text: str) -> str:
    import unicodedata

    return "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if unicodedata.category(c) != "Mn")


def _clip(text: str, limit: int = 260) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Project:
    def __init__(self, config_path: Path | str = TOOL_DIR / "config.toml"):
        self.config_path = Path(config_path).expanduser().resolve()
        self.config = tomllib.loads(self.config_path.read_text(encoding="utf-8"))
        i18n.load(str(self.config.get("ui", {}).get("language", "en")))
        self.lock = threading.RLock()
        self.state_dir = self._path(self.config.get("paths", {}).get("state", "state"))
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.state_dir / "state.json"
        self.settings_path = self.state_dir / "settings.json"
        self.history_path = self.state_dir / "history.jsonl"
        self.projects_dir = self.state_dir / "projects"
        self.backup_dir = self.state_dir / "backup"
        self.backup_dir.mkdir(parents=True, exist_ok=True)

        project = self.config.get("project", {})
        self.repo = self._path(project.get("repo", "."))
        self.source_path = self.repo / project.get("source", "android/app/src/main/res/values/strings.xml")
        self.target_path = self.repo / project.get("target", "android/app/src/main/res/values-es/strings.xml")
        self.source_language = project.get("source_language", "en")
        self.target_language = project.get("target_language", "es")
        self.include_vendor = bool(project.get("include_vendor", False))
        self.exclude_prefixes = list(project.get("exclude_prefixes", ["vendor_"]))

        format_name = self.config.get("format", {}).get("adapter", "auto")
        self.adapter = load_format(select_adapter(format_name, self.source_path))
        self.rules_path = self._path(self.config.get("rules", {}).get("file", f"rules/{self.target_language}.toml"))
        self.rules = Rules(self.rules_path)

        self.warnings: list[str] = []
        self.file_problems: list[str] = []
        self.review_all_job: dict | None = None
        self._review_all_thread: threading.Thread | None = None
        help_setting = str(project.get("help_localization", "") or "").strip()
        self.help_code = _canonical_locale(help_setting) if help_setting else ""
        self.help_path: Path | None = None
        self.help_label = _locale_rules_label(self.help_code) if self.help_code else ""
        self.help_entries: dict[str, Entry] = {}
        self.pf = self._load_pairfree()
        self.pf_english = self.pf.read(self.source_path) if self.pf else {}

        self.source_entries = self.adapter.read_source(self.source_path)
        self.source_by_name = {entry.name: entry for entry in self.source_entries}
        self.queue = self._make_queue()
        self.queue_names = {entry.name for entry in self.queue}
        self.target: dict[str, Entry] = {}
        self.header = self.config.get("project", {}).get("header") or self._default_header()
        self.state = {
            "version": 1,
            "current": 0,
            "status": {},
            "cursor": 0,
            "target_sha": "",
            "updated": _now(),
        }
        self.state.update(_read_json(self.state_path, {}) or {})
        self.state.setdefault("status", {})
        self.history: list[dict] = self._load_history()
        self.state.setdefault("project", "")
        self._select_project_state()
        self.settings = self._load_settings()
        self.reload(initial=True)

    # ------------------------------------------------------------------ paths

    def _path(self, value: str | Path) -> Path:
        path = Path(value).expanduser()
        return path if path.is_absolute() else (self.config_path.parent / path).resolve()

    def _default_header(self) -> str:
        if self.source_path.suffix.lower() != ".xml":
            return ""
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<!--\n"
            f"  {self.rules.language}: PairFree's text, translated. Only translated entries are here; an entry\n"
            "  left out shows in English (docs/TRANSLATING.md). Keep the names and the placeholders. Edited with\n"
            "  TranslAIt; the English file is the source of truth.\n"
            "-->"
        )

    def _load_pairfree(self):
        tools = self.repo / "tools"
        if not (tools / "translations.py").exists():
            if (self.repo / "android").is_dir():
                self.warnings.append(i18n.t("PairFree's tools were not found at {path}; using the tool's own checks only.", path=tools))
            return None
        sys.path.insert(0, str(tools))
        try:
            import translations  # type: ignore

            return translations
        except Exception as error:  # pragma: no cover - a broken checkout
            self.warnings.append(i18n.t("PairFree's checker could not be imported: {error}", error=error))
            return None

    # ------------------------------------------------------------------ queue

    def _make_queue(self) -> list[Entry]:
        queue = []
        for entry in self.source_entries:
            if not entry.translatable:
                continue
            if not self.include_vendor and any(entry.name.startswith(prefix) for prefix in self.exclude_prefixes):
                continue
            queue.append(entry)
        return queue

    def _status(self, name: str) -> str:
        if name in self.target:
            return "translated"
        value = self.state.get("status", {}).get(name)
        return value if value in ("kept", "skipped") else "pending"

    def progress(self) -> dict:
        counts = Counter(self._status(entry.name) for entry in self.queue)
        total = len(self.queue)
        done = counts.get("translated", 0) + counts.get("kept", 0) + counts.get("skipped", 0)
        return {
            "total": total,
            "translated": counts.get("translated", 0),
            "kept": counts.get("kept", 0),
            "skipped": counts.get("skipped", 0),
            "pending": counts.get("pending", 0),
            "done": done,
        }

    def current_index(self) -> int:
        if not self.queue:
            return 0
        return max(0, min(int(self.state.get("current", 0)), len(self.queue) - 1))

    def _advance(self, start: int) -> int:
        if not self.queue:
            return 0
        for step in range(1, len(self.queue) + 1):
            index = (start + step) % len(self.queue)
            if self._status(self.queue[index].name) == "pending":
                return index
        return start

    def _index_of(self, name: str) -> int:
        for index, entry in enumerate(self.queue):
            if entry.name == name:
                return index
        raise ApiError(i18n.t("{name} is not an entry this project translates.", name=name))

    # ------------------------------------------------------------------ state

    def _load_history(self) -> list[dict]:
        if not self.history_path.exists():
            return []
        lines = []
        for raw in self.history_path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            try:
                lines.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
        return lines

    def _state_key(self) -> str:
        """Which project the live sidecar belongs to: its source and target files."""
        return _project_key(self.source_path, self.target_path)

    def _snapshot_paths(self, key: str) -> tuple[Path, Path]:
        folder = self.projects_dir / key
        return folder / "state.json", folder / "history.jsonl"

    def _fresh_state(self, key: str) -> dict:
        return {
            "version": 1,
            "project": key,
            "current": 0,
            "status": {},
            "cursor": 0,
            "target_sha": "",
            "updated": _now(),
        }

    def _write_snapshot(self) -> None:
        """Store the live decisions and history under the project they describe."""
        if not self.state.get("status") and not self.history:
            return
        key = str(self.state.get("project") or self.state_key)
        state_path, history_path = self._snapshot_paths(key)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state["project"] = key
        _atomic_write(state_path, json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", 0o600)
        text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in self.history)
        _atomic_write(history_path, text, 0o600)

    def _restore_snapshot(self, key: str) -> bool:
        state_path, history_path = self._snapshot_paths(key)
        if not state_path.is_file():
            return False
        stored = _read_json(state_path, None)
        if not isinstance(stored, dict):
            return False
        self.state = self._fresh_state(key)
        self.state.update(stored)
        self.state["project"] = key
        self.history = []
        if history_path.is_file():
            for raw in history_path.read_text(encoding="utf-8").splitlines():
                if not raw.strip():
                    continue
                try:
                    self.history.append(json.loads(raw))
                except json.JSONDecodeError:
                    continue
        return True

    def _select_project_state(self) -> None:
        """Keep one project's decisions when another project becomes active.

        The live state files hold the active project. When they describe a
        different source/target pair, that pair is snapshotted under
        ``state/projects/<key>``, and the incoming project's snapshot (if any) is
        restored. The target files themselves are never touched.
        """
        self.state_key = self._state_key()
        current = str(self.state.get("project") or "")
        if not current:
            # First run with this state: adopt whatever is there.
            self.state["project"] = self.state_key
            return
        if current == self.state_key:
            return
        self.state["project"] = current
        self._write_snapshot()
        if not self._restore_snapshot(self.state_key):
            self.state = self._fresh_state(self.state_key)
            self.history = []
        self._save_state()
        self._save_history()

    def _save_state(self) -> None:
        self.state["version"] = 1
        self.state["updated"] = _now()
        if self.target_path.exists():
            self.state["target_sha"] = _sha256(self.target_path)
        else:
            self.state["target_sha"] = ""
        _atomic_write(self.state_path, json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", 0o600)

    def _save_history(self) -> None:
        text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in self.history)
        _atomic_write(self.history_path, text, 0o600)

    @staticmethod
    def _endpoint_label(endpoint: str) -> str:
        label = re.sub(r"^https?://", "", str(endpoint or "").strip()).rstrip("/")
        if label.endswith("/v1"):
            label = label[:-3]
        return label or "Default"

    @staticmethod
    def _key_hint(key: str) -> str:
        key = str(key or "")
        return (key[:3] + "…" + key[-3:]) if len(key) > 8 else ("set" if key else "")

    @staticmethod
    def _provider_id(raw: object, used: set[str]) -> str:
        candidate = str(raw or "").strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", candidate) and candidate not in used:
            return candidate
        index = 1
        while f"provider-{index}" in used:
            index += 1
        return f"provider-{index}"

    def _clean_temperature(self, value: object, fallback: float) -> float:
        try:
            return max(0.0, min(2.0, float(value)))
        except (TypeError, ValueError):
            raise ApiError(i18n.t("Temperature must be a number between 0 and 2.")) from None

    def _clean_timeout(self, value: object, fallback: float) -> float:
        try:
            return max(1.0, min(1200.0, float(value)))
        except (TypeError, ValueError):
            raise ApiError(i18n.t("Timeout must be a number of seconds.")) from None

    def _make_provider(self, item: dict, existing: dict | None = None, used: set[str] | None = None) -> dict:
        existing = existing or {}
        used = used if used is not None else set()
        pid = self._provider_id(item.get("id") or existing.get("id"), used)
        used.add(pid)
        endpoint = str(item.get("endpoint", existing.get("endpoint", ""))).strip()
        model = str(item.get("model", existing.get("model", ""))).strip()
        name = str(item.get("name", existing.get("name", ""))).strip() or self._endpoint_label(endpoint)
        temperature = self._clean_temperature(
            item["temperature"] if "temperature" in item else existing.get("temperature", 0.2),
            float(existing.get("temperature", 0.2)),
        )
        timeout = self._clean_timeout(
            item["timeout"] if "timeout" in item else existing.get("timeout", 120),
            float(existing.get("timeout", 120)),
        )
        key = str(existing.get("api_key", ""))
        if item.get("clear_api_key"):
            key = ""
        elif item.get("api_key"):
            key = str(item["api_key"])
        return {
            "id": pid,
            "name": name,
            "endpoint": endpoint,
            "model": model,
            "temperature": temperature,
            "timeout": timeout,
            "api_key": key,
        }

    def _active_provider(self) -> dict:
        providers = self.settings.setdefault("providers", [])
        active = str(self.settings.get("provider") or "")
        for provider in providers:
            if provider.get("id") == active:
                return provider
        if not providers:
            provider = self._make_provider({
                "endpoint": self.settings.get("endpoint", ""),
                "model": self.settings.get("model", ""),
                "temperature": self.settings.get("temperature", 0.2),
                "timeout": self.settings.get("timeout", 120),
                "api_key": self.settings.get("api_key", ""),
            })
            providers.append(provider)
        self.settings["provider"] = providers[0]["id"]
        return providers[0]

    def _sync_active_fields(self) -> None:
        provider = self._active_provider()
        for key in ("endpoint", "model", "temperature", "timeout", "api_key"):
            self.settings[key] = provider.get(key, self.settings.get(key))

    def _provider_public(self, provider: dict) -> dict:
        key = str(provider.get("api_key", ""))
        return {
            "id": provider["id"],
            "name": provider.get("name", ""),
            "endpoint": provider.get("endpoint", ""),
            "model": provider.get("model", ""),
            "temperature": provider.get("temperature", 0.2),
            "timeout": provider.get("timeout", 120),
            "has_api_key": bool(key),
            "api_key_hint": self._key_hint(key),
        }

    def _load_settings(self) -> dict:
        review = self.config.get("review", {})
        stored = _read_json(self.settings_path, {})
        stored = stored if isinstance(stored, dict) else {}
        endpoint = str(stored.get("endpoint", review.get("endpoint", "http://localhost:1234/v1")))
        model = str(stored.get("model", review.get("model", "")))
        temperature = float(stored.get("temperature", review.get("temperature", 0.2)))
        timeout = float(stored.get("timeout", review.get("timeout", 120)))
        api_key = str(stored.get("api_key", review.get("api_key", "")))
        providers: list[dict] = []
        raw_providers = stored.get("providers")
        if isinstance(raw_providers, list):
            used: set[str] = set()
            for item in raw_providers:
                if not isinstance(item, dict):
                    continue
                try:
                    providers.append(self._make_provider(item, used=used))
                except ApiError:
                    fallback = dict(item)
                    fallback["temperature"] = 0.2
                    fallback["timeout"] = 120
                    providers.append(self._make_provider(fallback, used=used))
        if not providers:
            providers = [self._make_provider({
                "id": "default",
                "name": self._endpoint_label(endpoint),
                "endpoint": endpoint,
                "model": model,
                "temperature": temperature,
                "timeout": timeout,
                "api_key": api_key,
            })]
        active = str(stored.get("provider") or "")
        if active not in {provider["id"] for provider in providers}:
            active = providers[0]["id"]
        active_provider = next(provider for provider in providers if provider["id"] == active)
        settings = {
            "providers": providers,
            "provider": active,
            "rules_only": bool(stored.get("rules_only", review.get("rules_only", False))),
            "ai_prefill": bool(stored.get("ai_prefill", review.get("ai_prefill", False))),
            "disable_reasoning": bool(stored.get("disable_reasoning", review.get("disable_reasoning", True))),
            "endpoint": active_provider["endpoint"],
            "model": active_provider["model"],
            "temperature": active_provider["temperature"],
            "timeout": active_provider["timeout"],
            "api_key": active_provider["api_key"],
        }
        return settings

    def settings_public(self) -> dict:
        active = self._active_provider()
        key = str(active.get("api_key", ""))
        return {
            "endpoint": active.get("endpoint", ""),
            "model": active.get("model", ""),
            "temperature": active.get("temperature", 0.2),
            "timeout": active.get("timeout", 120),
            "rules_only": bool(self.settings.get("rules_only", False)),
            "ai_prefill": bool(self.settings.get("ai_prefill", False)),
            "disable_reasoning": bool(self.settings.get("disable_reasoning", True)),
            "has_api_key": bool(key),
            "api_key_hint": self._key_hint(key),
            "provider": active["id"],
            "providers": [self._provider_public(provider) for provider in self.settings.get("providers", [])],
        }

    def update_settings(self, payload: dict) -> dict:
        with self.lock:
            providers = [dict(provider) for provider in self.settings.get("providers", [])]
            by_id = {provider["id"]: provider for provider in providers}
            if "providers" in payload:
                raw = payload["providers"]
                if not isinstance(raw, list) or not raw:
                    raise ApiError(i18n.t("At least one saved endpoint is needed."))
                if len(raw) > 100:
                    raise ApiError(i18n.t("Too many saved endpoints."))
                rebuilt: list[dict] = []
                used: set[str] = set()
                for item in raw:
                    if not isinstance(item, dict):
                        raise ApiError(i18n.t("Each saved endpoint must be an object."))
                    old = by_id.get(str(item.get("id") or "").strip(), {})
                    rebuilt.append(self._make_provider(item, existing=old, used=used))
                providers = rebuilt
                by_id = {provider["id"]: provider for provider in providers}
                self.settings["providers"] = providers
                active = str(payload.get("provider") or self.settings.get("provider") or "")
                if active not in by_id:
                    active = providers[0]["id"]
                self.settings["provider"] = active
                self._sync_active_fields()
            elif "provider" in payload:
                active = str(payload.get("provider") or "")
                if active not in by_id:
                    raise ApiError(i18n.t("Unknown saved endpoint."))
                self.settings["provider"] = active
                self._sync_active_fields()

            active_provider = self._active_provider()
            endpoint = payload.get("endpoint")
            if endpoint is not None:
                active_provider["endpoint"] = str(endpoint).strip()
            model = payload.get("model")
            if model is not None:
                active_provider["model"] = str(model).strip()
            if "temperature" in payload:
                active_provider["temperature"] = self._clean_temperature(payload["temperature"], active_provider.get("temperature", 0.2))
            if "timeout" in payload:
                active_provider["timeout"] = self._clean_timeout(payload["timeout"], active_provider.get("timeout", 120))
            if payload.get("clear_api_key"):
                active_provider["api_key"] = ""
            elif payload.get("api_key"):
                active_provider["api_key"] = str(payload["api_key"])
            if not active_provider.get("name"):
                active_provider["name"] = self._endpoint_label(active_provider.get("endpoint", ""))
            if "rules_only" in payload:
                self.settings["rules_only"] = bool(payload["rules_only"])
            if "ai_prefill" in payload:
                self.settings["ai_prefill"] = bool(payload["ai_prefill"])
            if "disable_reasoning" in payload:
                self.settings["disable_reasoning"] = bool(payload["disable_reasoning"])
            self._sync_active_fields()
            _atomic_write(
                self.settings_path,
                json.dumps(self.settings, ensure_ascii=False, indent=2) + "\n",
                0o600,
            )
            return self.settings_public()

    # ------------------------------------------------------------------ loading

    def _read_target(self) -> dict[str, Entry]:
        if not self.target_path.exists():
            return {}
        entries = self.adapter.read_target(self.target_path)
        return {entry.name: entry for entry in entries}

    def _load_help(self) -> None:
        """Read the optional second localization shown under the source text."""
        self.help_entries = {}
        self.help_path = None
        if not self.help_code:
            return
        self.help_label = _locale_rules_label(self.help_code)
        for code, path in _locale_translation_files(self.source_path):
            if code == self.help_code and path.resolve() != self.target_path.resolve():
                self.help_path = path
                break
        if self.help_path is None or not self.help_path.is_file():
            message = i18n.t("The translation help file for {code} was not found.", code=self.help_code)
            if message not in self.warnings:
                self.warnings.append(message)
            return
        try:
            self.help_entries = {
                entry.name: entry for entry in self.adapter.read_target(self.help_path)
            }
        except Exception as error:
            message = i18n.t("The translation help file could not be read: {error}", error=error)
            if message not in self.warnings:
                self.warnings.append(message)

    def help_localization_options(self) -> list[dict]:
        """Other translation files beside the source, for the Translation help select."""
        options = []
        seen: set[str] = set()
        current = self.target_path.resolve()
        for code, path in _locale_translation_files(self.source_path):
            if path.resolve() == current or code in seen:
                continue
            seen.add(code)
            options.append({
                "code": code,
                "language": code.split("-", 1)[0],
                "label": _locale_rules_label(code),
            })
        return options

    def _check_pairfree(self) -> list[str]:
        if not self.pf:
            return []
        try:
            target = self.pf.read(self.target_path) if self.target_path.exists() else {}
            return list(self.pf.problems(self.pf_english, target))
        except Exception as error:
            return [i18n.t("The PairFree checker could not read the file: {error}", error=error)]

    def reload(self, initial: bool = False) -> dict:
        with self.lock:
            self.rules = Rules(self.rules_path)
            self.review_all_job = None
            self.target = self._read_target()
            self._load_help()
            self.file_problems = self._check_pairfree()
            if not initial and self.target_path.exists():
                self.state["target_sha"] = _sha256(self.target_path)
            self.state["cursor"] = max(0, min(int(self.state.get("cursor", 0)), len(self.history)))
            if self.queue:
                current = self.current_index()
                if not initial and self._status(self.queue[current].name) != "pending":
                    current = self._advance(current)
                self.state["current"] = current
            self._save_state()
            return self.bootstrap()

    def _check_conflict(self) -> None:
        expected = self.state.get("target_sha") or ""
        if not expected or not self.target_path.exists():
            return
        actual = _sha256(self.target_path)
        if actual != expected:
            raise ConflictError(
                i18n.t("The target file changed on disk since this page loaded. Press Reload to read it again before saving.")
            )

    # ------------------------------------------------------------------ rendering

    def _forms_to_json(self, forms: dict) -> dict:
        return {("" if quantity is None else quantity): text for quantity, text in forms.items()}

    def _forms_from_json(self, kind: str, forms: dict) -> dict:
        if kind == "string":
            return {None: forms.get("", forms.get("null", ""))}
        return {quantity: text for quantity, text in forms.items()}

    def _render(self) -> str:
        return self.adapter.render(list(self.target.values()), self.source_entries, self.header)

    def _write_target(self) -> None:
        text = self._render()
        _atomic_write(self.target_path, text, 0o644)
        self.state["target_sha"] = _sha256(self.target_path)

    # ------------------------------------------------------------------ entries

    def _display_forms(self, entry: Entry | None) -> dict:
        if entry is None:
            return {}
        if entry.kind == "string":
            text = entry.forms.get(None, entry.forms.get("", ""))
            return {None: self.adapter.display(text)}
        return {quantity: self.adapter.display(text) for quantity, text in entry.forms.items()}

    def _form_list(self, source: Entry, target: Entry | None) -> list[dict]:
        english = self._display_forms(source)
        spanish = self._display_forms(target)
        quantities = list(source.forms.keys())
        for quantity in target.forms.keys() if target else []:
            if quantity not in quantities:
                quantities.append(quantity)
        out = []
        for quantity in quantities:
            out.append(
                {
                    "quantity": "" if quantity is None else quantity,
                    "english": english.get(quantity, ""),
                    "spanish": spanish.get(quantity, ""),
                    "extra": quantity not in source.forms,
                    "placeholders": generic.placeholder_tokens(english.get(quantity, "")),
                }
            )
        return out

    def _help_payload(self, source: Entry) -> dict | None:
        if not self.help_code:
            return None
        entry = self.help_entries.get(source.name)
        forms = {}
        if entry is not None:
            for quantity, text in self._display_forms(entry).items():
                forms["" if quantity is None else quantity] = text
        return {
            "code": self.help_code,
            "label": self.help_label,
            "found": entry is not None,
            "forms": forms,
        }

    def entry_payload(self, index: int | None = None) -> dict:
        if not self.queue:
            return {}
        index = self.current_index() if index is None else index
        index = max(0, min(index, len(self.queue) - 1))
        source = self.queue[index]
        target = self.target.get(source.name)
        english = self._display_forms(source)
        spanish = self._display_forms(target)
        issues = self.rules.check(source.name, source.kind, english, spanish) if target else []
        return {
            "index": index,
            "total": len(self.queue),
            "name": source.name,
            "kind": source.kind,
            "comment": source.comment,
            "section": source.section,
            "status": self._status(source.name),
            "forms": self._form_list(source, target),
            "help": self._help_payload(source),
            "issues": issues,
            "file_problems": self._problems_for(source.name),
            "has_previous": index > 0,
            "has_next": index < len(self.queue) - 1,
        }

    def _problems_for(self, name: str) -> list[str]:
        out = []
        for problem in self.file_problems:
            if problem.startswith(f"{name}:") or problem.startswith(f"{name} ("):
                out.append(problem)
        return out

    def _payload_after(self) -> dict:
        return {
            "entry": self.entry_payload(),
            "progress": self.progress(),
            "history": {"undo": int(self.state.get("cursor", 0)), "redo": len(self.history) - int(self.state.get("cursor", 0))},
            "file_problems": self.file_problems,
        }

    # ------------------------------------------------------------------ checks

    def _raw_forms(self, source: Entry, texts: dict) -> dict:
        if source.kind == "string":
            value = None
            for key in ("", "_", "text", "string"):
                if key in texts:
                    value = texts[key]
                    break
            if value is None:
                value = next(iter(texts.values()), "")
            return {None: self.adapter.raw(str(value))}
        quantities = {quantity for quantity in source.forms if quantity is not None}
        out = {}
        for key, value in texts.items():
            if key in ("", "_"):
                continue
            quantity = str(key)
            if quantity not in quantities and not VALID_QUANTITY.fullmatch(quantity):
                raise ApiError(i18n.t("{quantity!r} is not a plural quantity name.", quantity=quantity))
            out[quantity] = self.adapter.raw(str(value))
        for quantity in quantities:
            if quantity not in out:
                raise ApiError(i18n.t('The "{quantity}" form is missing.', quantity=quantity))
        return out

    def _pairfree_entry_problems(self, name: str, candidate: Entry) -> list[str]:
        if not self.pf or name not in self.pf_english:
            return []
        english = {name: self.pf_english[name]}
        target = {name: self.pf.Entry(name, candidate.kind, dict(candidate.forms), True)}
        return list(self.pf.problems(english, target))

    def validate(self, name: str, texts: dict) -> dict:
        source = self.source_by_name.get(name)
        if source is None or name not in self.queue_names:
            raise ApiError(i18n.t("{name} is not an entry this project translates.", name=name))
        raw_forms = self._raw_forms(source, texts)
        candidate = Entry(name=name, kind=source.kind, forms=raw_forms, translatable=True)
        display = self._display_forms(candidate)
        english = self._display_forms(source)
        issues = self.rules.check(name, source.kind, english, display)
        codes = {issue.get("code") for issue in issues}
        for problem in self._pairfree_entry_problems(name, candidate):
            if "placeholders" in codes and "placeholder" in problem.casefold():
                continue
            issues.append({"level": "error", "code": "pairfree", "message": problem})
        errors = [issue for issue in issues if issue.get("level") == "error"]
        return {
            "ok": not errors,
            "issues": issues,
            "errors": errors,
            "forms": self._forms_to_json(display),
            "_raw_forms": raw_forms,
        }

    # ------------------------------------------------------------------ commits

    def _snapshot(self, name: str) -> dict:
        entry = self.target.get(name)
        kind = entry.kind if entry else self.source_by_name[name].kind
        return {
            "present": entry is not None,
            "kind": kind,
            "texts": self._forms_to_json(entry.forms) if entry else {},
            "status": self._status(name),
        }

    def _apply_snapshot(self, name: str, snapshot: dict) -> None:
        if snapshot.get("present"):
            forms = self._forms_from_json(snapshot.get("kind", "string"), snapshot.get("texts", {}))
            self.target[name] = Entry(name=name, kind=snapshot.get("kind", "string"), forms=forms, translatable=True)
        else:
            self.target.pop(name, None)
        status = snapshot.get("status")
        if status in ("kept", "skipped"):
            self.state.setdefault("status", {})[name] = status
        else:
            self.state.get("status", {}).pop(name, None)

    def _commit(self, kind: str, name: str, before: dict, after: dict, index_before: int, index_after: int) -> None:
        cursor = int(self.state.get("cursor", 0))
        if cursor < len(self.history):
            self.history = self.history[:cursor]
        self.history.append(
            {
                "ts": _now(),
                "kind": kind,
                "name": name,
                "before": before,
                "after": after,
                "index_before": index_before,
                "index_after": index_after,
            }
        )
        if len(self.history) > 2000:
            drop = len(self.history) - 2000
            self.history = self.history[drop:]
            cursor = max(0, cursor - drop)
        self.state["cursor"] = cursor + 1
        self._save_history()

    def save(self, name: str, texts: dict, *, stay: bool = False) -> dict:
        with self.lock:
            self._check_conflict()
            source = self.source_by_name.get(name)
            if source is None or name not in self.queue_names:
                raise ApiError(i18n.t("{name} is not an entry this project translates.", name=name))
            checked = self.validate(name, texts)
            if not checked["ok"]:
                return {
                    "ok": False,
                    "error": i18n.t("Fix the errors before saving."),
                    "issues": checked["issues"],
                    "entry": self.entry_payload(),
                    "progress": self.progress(),
                }
            before = self._snapshot(name)
            index_before = self.current_index()
            self.target[name] = Entry(name=name, kind=source.kind, forms=checked["_raw_forms"], translatable=True)
            self.state.setdefault("status", {}).pop(name, None)
            try:
                self._write_target()
            except Exception as error:
                self._apply_snapshot(name, before)
                raise ApiError(i18n.t("Could not write the target file: {error}", error=error)) from error
            self.file_problems = self._check_pairfree()
            index_after = index_before if stay else self._advance(index_before)
            self.state["current"] = index_after
            after = self._snapshot(name)
            self._commit("save", name, before, after, index_before, index_after)
            self._save_state()
            result = self._payload_after()
            result.update({"ok": True, "saved": name, "stay": stay})
            return result

    def keep(self, name: str) -> dict:
        with self.lock:
            self._check_conflict()
            if name not in self.queue_names:
                raise ApiError(i18n.t("{name} is not an entry this project translates.", name=name))
            before = self._snapshot(name)
            index_before = self.current_index()
            self.target.pop(name, None)
            self.state.setdefault("status", {})[name] = "kept"
            try:
                self._write_target()
            except Exception as error:
                self._apply_snapshot(name, before)
                raise ApiError(i18n.t("Could not write the target file: {error}", error=error)) from error
            self.file_problems = self._check_pairfree()
            index_after = self._advance(index_before)
            self.state["current"] = index_after
            after = self._snapshot(name)
            self._commit("keep", name, before, after, index_before, index_after)
            self._save_state()
            result = self._payload_after()
            result.update({"ok": True, "kept": name})
            return result

    def skip(self, name: str) -> dict:
        with self.lock:
            if name not in self.queue_names:
                raise ApiError(i18n.t("{name} is not an entry this project translates.", name=name))
            before = self._snapshot(name)
            index_before = self.current_index()
            self.state.setdefault("status", {})[name] = "skipped"
            index_after = self._advance(index_before)
            self.state["current"] = index_after
            after = self._snapshot(name)
            self._commit("skip", name, before, after, index_before, index_after)
            self._save_state()
            result = self._payload_after()
            result.update({"ok": True, "skipped": name})
            return result

    def _navigate_history(self, direction: int) -> dict:
        with self.lock:
            cursor = int(self.state.get("cursor", 0))
            if direction < 0:
                if cursor <= 0:
                    return {"ok": False, "error": i18n.t("Nothing to undo.")}
                operation = self.history[cursor - 1]
                snapshot, index = operation["before"], operation.get("index_before", self.current_index())
                cursor -= 1
            else:
                if cursor >= len(self.history):
                    return {"ok": False, "error": i18n.t("Nothing to redo.")}
                operation = self.history[cursor]
                snapshot, index = operation["after"], operation.get("index_after", self.current_index())
                cursor += 1
            self._check_conflict()
            before_snapshot = self._snapshot(operation["name"])
            self._apply_snapshot(operation["name"], snapshot)
            try:
                self._write_target()
            except Exception as error:
                self._apply_snapshot(operation["name"], before_snapshot)
                raise ApiError(i18n.t("Could not write the target file: {error}", error=error)) from error
            self.file_problems = self._check_pairfree()
            self.state["cursor"] = cursor
            self.state["current"] = max(0, min(int(index), len(self.queue) - 1))
            self._save_state()
            result = self._payload_after()
            result.update(
                {
                    "ok": True,
                    "kind": "undo" if direction < 0 else "redo",
                    "name": operation["name"],
                    "action": operation.get("kind", ""),
                }
            )
            return result

    def undo(self) -> dict:
        return self._navigate_history(-1)

    def redo(self) -> dict:
        return self._navigate_history(1)

    def goto(self, index: int | None = None, name: str | None = None) -> dict:
        with self.lock:
            if name:
                index = self._index_of(name)
            if index is None:
                raise ApiError(i18n.t("No entry was asked for."))
            index = max(0, min(int(index), len(self.queue) - 1))
            self.state["current"] = index
            self._save_state()
            return {"ok": True, "entry": self.entry_payload(index), "progress": self.progress()}

    # ------------------------------------------------------------------ migration

    def needs_migration(self) -> bool:
        if not self.target:
            return False
        identical = 0
        for name, entry in self.target.items():
            source = self.source_by_name.get(name)
            if source is None or not source.translatable:
                continue
            if self._display_forms(entry) == self._display_forms(source):
                identical += 1
        return identical > 50

    def migrate(self) -> dict:
        """Turn a full copy of the English file into a sparse target file, with a backup."""
        with self.lock:
            if not self.target_path.exists():
                raise ApiError(i18n.t("{path} does not exist; there is nothing to migrate.", path=self.target_path))
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup = self.backup_dir / f"{stamp}-{self.target_path.name}"
            shutil.copy2(self.target_path, backup)
            _atomic_write(backup.with_suffix(backup.suffix + ".sha256"), _sha256(self.target_path) + "  " + str(self.target_path) + "\n", 0o600)
            if self.history_path.exists():
                shutil.copy2(self.history_path, self.backup_dir / f"{stamp}-history.jsonl")

            dropped = {"identical": 0, "untranslatable": 0, "vendor": 0, "unknown": 0, "kind": 0}
            kept = []
            new_target: dict[str, Entry] = {}
            for name, entry in self.target.items():
                source = self.source_by_name.get(name)
                if source is None:
                    dropped["unknown"] += 1
                    continue
                if not source.translatable:
                    dropped["untranslatable"] += 1
                    continue
                if not self.include_vendor and any(name.startswith(prefix) for prefix in self.exclude_prefixes):
                    dropped["vendor"] += 1
                    continue
                if entry.kind != source.kind:
                    dropped["kind"] += 1
                    continue
                if self._display_forms(entry) == self._display_forms(source):
                    dropped["identical"] += 1
                    continue
                kept.append(name)
                new_target[name] = entry

            self.target = new_target
            self.state["status"] = {}
            self.state["cursor"] = 0
            self.history = []
            self._write_target()
            self.file_problems = self._check_pairfree()
            self.state["current"] = 0
            if self.queue:
                self.state["current"] = self._advance(-1)
            self._save_history()
            self._save_state()
            report = {
                "ok": True,
                "backup": str(backup),
                "kept": kept,
                "kept_count": len(kept),
                "dropped": dropped,
                "file_problems": self.file_problems,
                "progress": self.progress(),
                "entry": self.entry_payload(),
            }
            _atomic_write(
                self.state_dir / "migration-report.json",
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                0o600,
            )
            return report

    # ------------------------------------------------------------------ search

    def search(self, query: str, scope: str = "all", limit: int = 80, status: str = "") -> list[dict]:
        needle = _fold(query.strip())
        status = (status or "").strip()
        if not needle and not status:
            return []
        results = []
        for index, source in enumerate(self.queue):
            entry_status = self._status(source.name)
            if status and entry_status != status:
                continue
            target = self.target.get(source.name)
            english = self._display_forms(source)
            spanish = self._display_forms(target)
            english_text = " ".join(english.values())
            spanish_text = " ".join(spanish.values())
            name_fold = _fold(source.name)
            english_fold = _fold(english_text)
            spanish_fold = _fold(spanish_text)
            score = 0
            if needle:
                if scope in ("all", "name"):
                    if name_fold == needle:
                        score = max(score, 1000)
                    elif name_fold.startswith(needle):
                        score = max(score, 900)
                    elif needle in name_fold:
                        score = max(score, 800)
                if scope in ("all", "english"):
                    if english_fold == needle:
                        score = max(score, 700)
                    elif english_fold.startswith(needle):
                        score = max(score, 600)
                    elif needle in english_fold:
                        score = max(score, 500)
                if scope in ("all", "spanish"):
                    if spanish_fold == needle:
                        score = max(score, 400)
                    elif spanish_fold.startswith(needle):
                        score = max(score, 300)
                    elif needle in spanish_fold:
                        score = max(score, 200)
                if not score:
                    continue
            results.append(
                {
                    "name": source.name,
                    "kind": source.kind,
                    "index": index,
                    "status": self._status(source.name),
                    "english": _clip(english_text),
                    "spanish": _clip(spanish_text),
                    "score": score,
                }
            )
        results.sort(key=lambda item: (-item["score"], item["index"]))
        return results[: max(1, min(int(limit), 200))]

    def glossary_matches(self, query: str) -> list[dict]:
        needle = _fold(query.strip())
        terms = self.rules.public()["glossary"]
        if not needle:
            return terms
        return [
            term
            for term in terms
            if needle in _fold(term["english"])
            or needle in _fold(term["spanish"])
            or any(needle in _fold(form) for form in term.get("forms", []))
            or needle in _fold(term.get("note", ""))
        ]

    def upsert_glossary(self, payload: dict) -> dict:
        """Write one translator-approved glossary term into the active rules file.

        The model proposes; nothing is written until this is called from the UI.
        An existing term with the same English text keeps its trigger and has its
        Spanish, forms and note replaced; a new one gets a word-boundary trigger
        derived from its English text. The rules file is backed up first.
        """
        with self.lock:
            english = " ".join(str(payload.get("english", "")).split())
            spanish = " ".join(str(payload.get("spanish", "")).split())
            if not english or not spanish:
                raise ApiError(i18n.t("A glossary term needs an English word and a Spanish word."))
            if len(english) > 120 or len(spanish) > 160:
                raise ApiError(i18n.t("The glossary term is too long."))
            forms = payload.get("forms")
            forms = [" ".join(str(form).split()) for form in forms if str(form).strip()] if isinstance(forms, list) else []
            forms = [form for form in forms if form][:8]
            note = " ".join(str(payload.get("note", "")).split())[:300]
            trigger = f"\\b{re.escape(english)}\\b"
            term = {"english": english, "spanish": spanish, "forms": forms or [spanish], "note": note, "trigger": trigger}
            text = self.rules_path.read_text(encoding="utf-8")
            try:
                new_text, replaced = configedit.upsert_glossary_term(text, term)
            except ValueError as error:
                raise ApiError(i18n.t("The glossary could not be changed: {error}", error=error)) from error
            stamp = time.strftime("%Y%m%d-%H%M%S")
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.rules_path, self.backup_dir / f"{stamp}-{self.rules_path.name}")
            _atomic_write(self.rules_path, new_text, 0o644)
            self.rules = Rules(self.rules_path)
            return {
                "ok": True,
                "replaced": replaced,
                "term": term,
                "rules": self.rules.public(),
                "file": str(self.rules_path),
            }

    # ------------------------------------------------------------------ review

    def _similar(self, source: Entry, limit: int = 4) -> list[dict]:
        words = {word for word in re.findall(r"[\wÀ-ÿ]+", self._display_forms(source).get(None, "").casefold()) if len(word) > 3 and word not in STOPWORDS}
        if not words:
            words = {word for word in re.findall(r"[\wÀ-ÿ]+", " ".join(self._display_forms(source).values()).casefold()) if len(word) > 3 and word not in STOPWORDS}
        scored = []
        for index, candidate in enumerate(self.queue):
            if candidate.name == source.name or candidate.name not in self.target:
                continue
            text = " ".join(self._display_forms(candidate).values()).casefold()
            other = {word for word in re.findall(r"[\wÀ-ÿ]+", text) if len(word) > 3 and word not in STOPWORDS}
            score = len(words & other)
            if score:
                scored.append((score, index, candidate))
        scored.sort(key=lambda item: (-item[0], item[1]))
        out = []
        for score, index, candidate in scored[:limit]:
            english = self._display_forms(candidate)
            spanish = self._display_forms(self.target[candidate.name])
            key = None if candidate.kind == "string" else ("other" if "other" in english else next(iter(english)))
            out.append(
                {
                    "name": candidate.name,
                    "english": _clip(english.get(key, ""), 220),
                    "spanish": _clip(spanish.get(key, ""), 220),
                }
            )
        return out

    def _ai_messages(self, source: Entry, spanish: dict, issues: list[dict]) -> list[dict]:
        english = self._display_forms(source)
        quantities = {("" if quantity is None else quantity): text for quantity, text in spanish.items()}
        english_json = json.dumps({("" if quantity is None else quantity): text for quantity, text in english.items()}, ensure_ascii=False)
        current_json = json.dumps(quantities, ensure_ascii=False)
        examples = self._similar(source)
        example_text = "\n".join(f"- {item['name']}: {item['english']} -> {item['spanish']}" for item in examples) or "(none found)"
        issue_text = "\n".join(f"- {issue['level']}: {issue['message']}" for issue in issues) or "(none)"
        system = (
            f"You are a meticulous {self.rules.language} translator and reviewer for PairFree, an open-source app that controls "
            "earbuds, headphones and speakers. Review exactly one entry at a time. Follow the project's rules and "
            "glossary exactly. Keep every placeholder (%1$s, %2$d, %%, and so on) with its number and letter, and "
            "keep the meaning, tone and brevity of the English. A translation that is already good should be left "
            "alone. Do not invent device behaviour. Write the notes in English. Answer with JSON only, no prose and no code fence, in this shape:\n"
            '{"verdict":"ok"|"revise","suggestions":{"<form>":"<translation>"},"notes":["<short reason>"]}\n'
            'For a singular entry use the key "" in suggestions. For a plural entry use the quantity keys exactly as '
            "shown (one, other, ...). Put only the changed forms in suggestions; leave a form out when it is fine.\n"
            'You may also propose glossary corrections: {"glossary_suggestions":[{"english":"<term>",'
            '"spanish":"<better word>","forms":["<word>","<plural>"],"note":"<why>"}]}. Do this only when the '
            "project glossary's word is clearly wrong for this translator's platform (for example, the word the "
            "phone's own Spanish UI uses) or contradicts how the entry must read. At most three; omit the key or "
            "use [] when nothing is wrong. The translator approves them; they are never applied by themselves.\n\n"
            + self.rules.prompt()
        )
        user = (
            f"Entry: {source.name}\nKind: {source.kind}\n"
            f"English: {english_json}\nCurrent translation: {current_json}\n"
            f"Context: {source.comment or source.section or '(none)'}\n"
            f"Local checks:\n{issue_text}\n"
            f"Similar entries already accepted in this project:\n{example_text}\n"
            "Return the JSON object now."
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _translate_messages(self, source: Entry) -> list[dict]:
        english = self._display_forms(source)
        english_json = json.dumps({("" if quantity is None else quantity): text for quantity, text in english.items()}, ensure_ascii=False)
        examples = self._similar(source)
        example_text = "\n".join(f"- {item['name']}: {item['english']} -> {item['spanish']}" for item in examples) or "(none found)"
        system = (
            f"You are a meticulous {self.rules.language} translator for PairFree, an open-source app that controls "
            "earbuds, headphones and speakers. Translate exactly one entry from English into neutral "
            "Spanish with the tú register. Follow the project's rules and glossary exactly. Keep every "
            "placeholder (%1$s, %2$d, %%, and so on) with its number and letter, keep the meaning, tone "
            "and brevity of the English, and do not invent device behaviour. Answer with JSON only, no "
            'prose and no code fence, in this shape:\n{"translations":{"<form>":"<translation>"}}\n'
            'For a singular entry use the key "" in translations. For a plural entry use the quantity keys '
            "exactly as shown (one, other, ...).\n\n" + self.rules.prompt()
        )
        user = (
            f"Entry: {source.name}\nKind: {source.kind}\n"
            f"English: {english_json}\n"
            f"Context: {source.comment or source.section or '(none)'}\n"
            f"Similar entries already accepted in this project:\n{example_text}\n"
            "Return the JSON object now."
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _chat_target(self) -> tuple[str, str, str]:
        endpoint = str(self.settings.get("endpoint", "")).strip()
        if not endpoint:
            raise ApiError(i18n.t("No endpoint is set. Open Settings and enter the server's address."))
        api_key = str(self.settings.get("api_key", ""))
        model = str(self.settings.get("model", "")).strip()
        if not model:
            try:
                models = openai_compatible.list_models(endpoint, api_key, timeout=15)
            except openai_compatible.ReviewError as error:
                raise ApiError(str(error)) from error
            if not models:
                raise ApiError(i18n.t("The server listed no models. Load or serve a model, then pick it in Settings."))
            model = models[0]
            self.settings["model"] = model
            _atomic_write(self.settings_path, json.dumps(self.settings, ensure_ascii=False, indent=2) + "\n", 0o600)
        return endpoint, model, api_key

    def review_ai(self, name: str, texts: dict | None = None) -> dict:
        with self.lock:
            source = self.source_by_name.get(name)
            if source is None or name not in self.queue_names:
                raise ApiError(i18n.t("{name} is not an entry this project translates.", name=name))
            if texts:
                checked = self.validate(name, texts)
                spanish = checked["forms"]
                issues = checked["issues"]
            else:
                spanish = self._display_forms(self.target.get(name))
                issues = self.rules.check(name, source.kind, self._display_forms(source), spanish)
            if self.settings.get("rules_only"):
                raise ApiError(i18n.t("Rules-only mode is on. Turn it off in Settings to ask a model."))
            endpoint, model, api_key = self._chat_target()
            messages = self._ai_messages(source, spanish, issues)
            try:
                answer = openai_compatible.chat(
                    endpoint,
                    model,
                    messages,
                    api_key=api_key,
                    temperature=float(self.settings.get("temperature", 0.2)),
                    timeout=float(self.settings.get("timeout", 120)),
                    disable_reasoning=bool(self.settings.get("disable_reasoning", True)),
                )
            except openai_compatible.ReviewError as error:
                raise ApiError(str(error)) from error
            parsed = openai_compatible.parse_review(answer)
            suggestions = parsed.get("suggestions")
            if not isinstance(suggestions, dict):
                suggestions = {}
            clean = {str(key): str(value) for key, value in suggestions.items() if isinstance(value, str) and value.strip()}
            notes = parsed.get("notes")
            if isinstance(notes, str):
                notes = [notes]
            if not isinstance(notes, list):
                notes = []
            return {
                "ok": True,
                "model": model,
                "verdict": str(parsed.get("verdict", "unclear")),
                "suggestions": clean,
                "glossary_suggestions": parsed.get("glossary_suggestions") or [],
                "notes": [str(note) for note in notes],
                "raw": answer,
                "issues": issues,
            }

    def translate_entry(self, name: str) -> dict:
        """Draft a Spanish translation for one entry. Nothing is saved or changed."""
        with self.lock:
            source = self.source_by_name.get(name)
            if source is None or name not in self.queue_names:
                raise ApiError(i18n.t("{name} is not an entry this project translates.", name=name))
            if self.settings.get("rules_only"):
                raise ApiError(i18n.t("Rules-only mode is on. Turn it off in Settings to ask a model."))
            endpoint, model, api_key = self._chat_target()
            messages = self._translate_messages(source)
            try:
                answer = openai_compatible.chat(
                    endpoint,
                    model,
                    messages,
                    api_key=api_key,
                    temperature=float(self.settings.get("temperature", 0.2)),
                    timeout=float(self.settings.get("timeout", 120)),
                    disable_reasoning=bool(self.settings.get("disable_reasoning", True)),
                )
            except openai_compatible.ReviewError as error:
                raise ApiError(str(error)) from error
            parsed = openai_compatible.parse_review(answer)
            drafts = {str(key): str(value).strip() for key, value in (parsed.get("suggestions") or {}).items() if isinstance(value, str) and value.strip()}
            return {"ok": True, "model": model, "forms": drafts}

    def ask(self, name: str, question: str, texts: dict | None = None, history: list | None = None) -> dict:
        """Answer the translator's question about one entry, using the same model."""
        with self.lock:
            source = self.source_by_name.get(name)
            if source is None or name not in self.queue_names:
                raise ApiError(i18n.t("{name} is not an entry this project translates.", name=name))
            question = str(question or "").strip()
            if not question:
                raise ApiError(i18n.t("No question was typed."))
            if self.settings.get("rules_only"):
                raise ApiError(i18n.t("Rules-only mode is on. Turn it off in Settings to ask the model."))
            if texts:
                checked = self.validate(name, texts)
                spanish = checked["forms"]
                issues = checked["issues"]
            else:
                spanish = self._display_forms(self.target.get(name))
                issues = self.rules.check(name, source.kind, self._display_forms(source), spanish)
            endpoint, model, api_key = self._chat_target()
            english_json = json.dumps(self._forms_to_json(self._display_forms(source)), ensure_ascii=False)
            current_json = json.dumps(self._forms_to_json(spanish), ensure_ascii=False)
            issue_text = "\n".join(f"- {issue['level']}: {issue['message']}" for issue in issues) or "(none)"
            examples = self._similar(source)
            example_text = "\n".join(f"- {item['name']}: {item['english']} -> {item['spanish']}" for item in examples) or "(none found)"
            system = (
                f"You are a meticulous {self.rules.language} translator helping translate PairFree, an open-source app that "
                "controls earbuds, headphones and speakers. The translator is working on one entry at a time "
                f"in {self.rules.language} with the {self.rules.register} register. Answer their question about the current entry in "
                "English, quoting Spanish forms where that helps. Be short, concrete and practical. Follow "
                "the project's rules and glossary exactly. Do not invent device behaviour or vendor details. "
                "Do not repeat the whole entry back unless it is needed.\n\n"
                + self.rules.prompt()
            )
            user = (
                f"Entry: {source.name}\nKind: {source.kind}\n"
                f"English: {english_json}\nCurrent translation: {current_json}\n"
                f"Context: {source.comment or source.section or '(none)'}\n"
                f"Local checks:\n{issue_text}\n"
                f"Similar entries already accepted in this project:\n{example_text}\n"
                f"Question: {question}"
            )
            messages = [{"role": "system", "content": system}]
            for turn in (history or [])[-6:]:
                if not isinstance(turn, dict):
                    continue
                role = turn.get("role")
                content = turn.get("content")
                if role not in ("user", "assistant") or not isinstance(content, str):
                    continue
                content = content.strip()
                if content:
                    messages.append({"role": role, "content": content[:4000]})
            messages.append({"role": "user", "content": user})
            try:
                reply = openai_compatible.chat_reply(
                    endpoint,
                    model,
                    messages,
                    api_key=api_key,
                    temperature=float(self.settings.get("temperature", 0.2)),
                    timeout=float(self.settings.get("timeout", 120)),
                    max_tokens=2048,
                    disable_reasoning=bool(self.settings.get("disable_reasoning", True)),
                )
            except openai_compatible.ReviewError as error:
                raise ApiError(str(error)) from error
            answer = (reply.get("content") or "").strip()
            reasoning = (reply.get("reasoning") or "").strip()
            if not answer and reasoning:
                answer = reasoning
                reasoning = ""
            if not answer:
                raise ApiError(i18n.t("The model answered with nothing."))
            return {"ok": True, "model": model, "answer": answer, "reasoning": reasoning}

    # ------------------------------------------------------------------ review all

    @staticmethod
    def _review_references(batch_names: set[str], metas: list[dict]) -> list[dict]:
        words: set[str] = set()
        for meta in metas:
            if meta["name"] not in batch_names:
                continue
            text = " ".join(meta["english"].values()).casefold()
            words.update(word for word in re.findall(r"[\wÀ-ÿ]+", text) if len(word) > 3 and word not in STOPWORDS)
        if not words:
            return []
        scored = []
        for meta in metas:
            if meta["name"] in batch_names:
                continue
            text = " ".join(meta["english"].values()).casefold()
            other = {word for word in re.findall(r"[\wÀ-ÿ]+", text) if len(word) > 3 and word not in STOPWORDS}
            score = len(words & other)
            if score:
                scored.append((score, meta["index"], meta))
        scored.sort(key=lambda item: (-item[0], item[1]))
        out = []
        for score, index, meta in scored[:REVIEW_ALL_REFERENCE_LIMIT]:
            out.append({
                "name": meta["name"],
                "english": _clip(" / ".join(meta["english"].values()), 180),
                "spanish": _clip(" / ".join(meta["spanish"].values()), 180),
            })
        return out

    @staticmethod
    def _review_duplicates(metas: list[dict]) -> list[dict]:
        groups: dict[str, list[dict]] = {}
        for meta in metas:
            key = json.dumps(meta["english"], sort_keys=True, ensure_ascii=False)
            groups.setdefault(key, []).append(meta)
        out = []
        for items in groups.values():
            if len(items) < 2:
                continue
            variants = {json.dumps(item["spanish"], sort_keys=True, ensure_ascii=False) for item in items}
            if len(variants) < 2:
                continue
            out.append({
                "english": items[0]["english"],
                "variants": [{"name": item["name"], "spanish": item["spanish"]} for item in items[:5]],
            })
            if len(out) >= 10:
                break
        return out

    def _review_all_messages(
        self,
        batch: list[dict],
        language: str,
        register: str,
        rules_prompt: str,
        references: list[dict],
        duplicates: list[dict],
    ) -> list[dict]:
        system = (
            f"You are a meticulous {language} reviewer for PairFree, an open-source app that controls earbuds, "
            "headphones and speakers. You are reviewing a batch of existing translations for spelling errors, "
            "grammatical errors, punctuation and consistency in wording. Follow the project's rules and glossary "
            "exactly. Do not invent device behaviour or vendor details. Answer with JSON only, no prose and no code "
            "fence, in this shape:\n"
            '{"changes":[{"entry":"<entry name>","form":"<form key>",'
            '"kind":"spelling"|"grammar"|"consistency"|"wording"|"punctuation"|"other",'
            '"find":"<exact substring of the current translation>","replace":"<corrected text for that substring>",'
            '"reason":"<short reason in English>"}]}\n'
            "Rules for changes:\n"
            "- Review every entry and every form in the batch.\n"
            "- Report each independent change separately, even when several occur in the same sentence. A spelling "
            "fix and a wording change in the same sentence must be two separate items with separate, non-overlapping "
            "find/replace spans.\n"
            "- find must be an exact substring of that entry's current translation and occur exactly once in that "
            "form; include enough surrounding words to make it unique when needed. replace is only the corrected "
            "version of find, not a rewrite of the whole sentence unless that is the smallest change.\n"
            "- Do not let changes overlap. Do not repeat a change. Do not propose a change whose find equals replace.\n"
            "- Keep every placeholder (%1$s, %2$d, %%, and so on) with its number and letter, and keep the meaning, "
            "tone and brevity of the English.\n"
            "- For a singular entry use the form key \"\". For a plural entry use the quantity keys exactly as shown "
            "(one, other, ...).\n"
            "- Use kind spelling or grammar for errors, consistency when a term or phrase disagrees with the "
            "glossary, the reference entries or another entry in the batch, wording for a clearer or more natural "
            "phrase, and punctuation for punctuation.\n"
            "- Make reason specific about what is wrong and where. For a typo, name the extra, missing or wrong "
            "letter and the word it is in (for example \"Extra 'n' in 'Dentenlo'\"). For an accent, say which "
            "accent is missing or wrong. For grammar, name the word or agreement that is wrong. For consistency, "
            "name the glossary term, reference entry or other entry that uses the same wording.\n"
            "- Check consistency of wording and terminology across the batch, the reference entries and the "
            "glossary. When two entries use different wording for the same English term or phrase, propose the "
            "smallest change that makes them consistent and mention the matching entry or glossary term in reason.\n"
            "- Report only real problems. Return {\"changes\":[]} when nothing is wrong.\n\n"
            + (f"Register: {register}\n" if register else "")
            + rules_prompt
        )
        payload = []
        for meta in batch:
            item = {
                "entry": meta["name"],
                "kind": meta["kind"],
                "english": meta["english"],
                "spanish": meta["spanish"],
            }
            if meta.get("context"):
                item["context"] = meta["context"]
            if meta.get("local_checks"):
                item["local_checks"] = meta["local_checks"]
            payload.append(item)
        lines = [
            "Translations to review (JSON array):",
            json.dumps(payload, ensure_ascii=False, indent=1),
        ]
        if references:
            lines.append("")
            lines.append("Other translated entries with similar English (reference for consistent wording):")
            for ref in references:
                lines.append(f"- {ref['name']}: {ref['english']} -> {ref['spanish']}")
        if duplicates:
            lines.append("")
            lines.append("Same English text translated differently in other entries (check consistency):")
            for group in duplicates:
                english = _clip(" / ".join(group["english"].values()), 160)
                variants = "; ".join(
                    f"{item['name']}: {_clip(' / '.join(item['spanish'].values()), 160)}"
                    for item in group["variants"]
                )
                lines.append(f"- {english} => {variants}")
        lines.append("")
        lines.append("Return the JSON object now.")
        user = "\n".join(lines)
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    @staticmethod
    def _change_detail(find: str, replace: str) -> str:
        """A short, concrete description of a small character-level typo fix.

        The model's reason can be vague ("spelling error") and a tiny letter
        change such as an extra "n" is easy to miss in a diff.  For small edits
        this names the affected letter and word; for larger rewrites it returns
        an empty string and only the model's reason is shown.
        """
        word_pattern = re.compile(r"[^\W\d_]+", re.UNICODE)

        def word_at(text: str, start: int, end: int) -> str:
            for match in word_pattern.finditer(text):
                if start == end:
                    if match.start() <= start <= match.end():
                        return match.group(0)
                elif match.start() < end and match.end() > start:
                    return match.group(0)
            return ""

        def marks(value: str) -> int:
            return sum(1 for ch in unicodedata.normalize("NFKD", value) if unicodedata.combining(ch))

        def base(value: str) -> str:
            return "".join(
                ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch)
            )

        matcher = difflib.SequenceMatcher(None, find, replace, autojunk=False)
        operations = [op for op in matcher.get_opcodes() if op[0] != "equal"]
        if not operations or len(operations) > 2:
            return ""
        changed = sum(max(i2 - i1, j2 - j1) for _, i1, i2, j1, j2 in operations)
        if changed > 4:
            return ""
        parts: list[str] = []
        for tag, i1, i2, j1, j2 in operations:
            old = find[i1:i2]
            new = replace[j1:j2]
            word = word_at(find, i1, i2) or word_at(replace, j1, j2)
            if tag == "delete":
                if old.isspace():
                    context = replace.strip() or find.strip()
                    if not context:
                        return ""
                    parts.append(f"Remove the extra {'space' if len(old) == 1 else 'spaces'} in '{context}'.")
                    continue
                shown = old.strip()
                if not shown or not word:
                    return ""
                if shown == word:
                    parts.append(f"Remove the extra '{word}'.")
                else:
                    parts.append(f"Extra '{shown}' in '{word}'.")
            elif tag == "insert":
                if new.isspace():
                    context = find.strip()
                    if not context:
                        return ""
                    parts.append(f"Add the missing {'space' if len(new) == 1 else 'spaces'} in '{context}'.")
                    continue
                shown = new.strip()
                if not shown or not word:
                    return ""
                if shown == word:
                    parts.append(f"Add the missing '{word}'.")
                else:
                    parts.append(f"Missing '{shown}' in '{word}'.")
            else:
                if not old or not new or not word:
                    return ""
                if base(old) == base(new) and old != new:
                    old_marks, new_marks = marks(old), marks(new)
                    if new_marks > old_marks:
                        prefix = "Missing accent"
                    elif old_marks > new_marks:
                        prefix = "Extra accent"
                    else:
                        prefix = "Wrong accent"
                    parts.append(f"{prefix}: change '{old}' to '{new}' in '{word}'.")
                elif old.casefold() == new.casefold() and old != new:
                    parts.append(f"Change '{old}' to '{new}' in '{word}'.")
                elif len(old) == 1 and len(new) == 1:
                    parts.append(f"Change '{old}' to '{new}' in '{word}'.")
                else:
                    parts.append(f"Replace '{old}' with '{new}' in '{word}'.")
        return " ".join(parts)

    @staticmethod
    def _clean_review_changes(raw_changes: list[dict], batch_meta: dict[str, dict], batch_index: int) -> tuple[list[dict], list[str]]:
        out: list[dict] = []
        warnings: list[str] = []
        aliases = {"", "_", "text", "string", "null", "0"}
        for item in raw_changes:
            if len(out) >= 100:
                warnings.append(i18n.t("Batch {batch}: more than 100 changes were returned; the rest were ignored.", batch=batch_index))
                break
            name = str(item.get("entry", "")).strip()
            meta = batch_meta.get(name)
            if meta is None:
                if len(warnings) < 8:
                    warnings.append(i18n.t("Batch {batch}: skipped a change for unknown entry {name}.", batch=batch_index, name=name))
                continue
            form = item.get("form", "")
            form = "" if form is None else str(form)
            if meta["kind"] == "string":
                if form in aliases:
                    form = ""
            if form not in meta["spanish"]:
                if len(warnings) < 8:
                    warnings.append(i18n.t("Batch {batch}: skipped a change for unknown form {form} in {name}.", batch=batch_index, form=form or "(singular)", name=name))
                continue
            find = item.get("find")
            replace = item.get("replace")
            if not isinstance(find, str) or not isinstance(replace, str) or not find or find == replace:
                continue
            text = meta["spanish"].get(form, "")
            count = text.count(find)
            if count != 1:
                if len(warnings) < 8:
                    warnings.append(i18n.t(
                        "Batch {batch}: skipped a change for {name} because its old text occurs {count} times in the translation.",
                        batch=batch_index, name=name, count=count,
                    ))
                continue
            if sorted(generic.placeholder_tokens(find)) != sorted(generic.placeholder_tokens(replace)):
                if len(warnings) < 8:
                    warnings.append(i18n.t("Batch {batch}: skipped a change for {name} because it would alter a placeholder.", batch=batch_index, name=name))
                continue
            candidate = text.replace(find, replace, 1)
            if sorted(generic.placeholder_tokens(text)) != sorted(generic.placeholder_tokens(candidate)):
                if len(warnings) < 8:
                    warnings.append(i18n.t("Batch {batch}: skipped a change for {name} because it would alter a placeholder.", batch=batch_index, name=name))
                continue
            kind = str(item.get("kind") or "other").strip().casefold()
            if kind not in ("spelling", "grammar", "consistency", "wording", "punctuation", "other"):
                kind = "other"
            reason = " ".join(str(item.get("reason") or "").split())[:400]
            out.append({
                "id": f"{batch_index}:{len(out)}",
                "name": name,
                "kind": kind,
                "form": form,
                "find": find,
                "replace": replace,
                "detail": Project._change_detail(find, replace),
                "reason": reason,
            })
        return out, warnings

    def _run_review_all(self, job_id: str, context: dict) -> None:
        for index, batch in enumerate(context["batches"]):
            with self.lock:
                job = self.review_all_job
                if not job or job.get("id") != job_id or job.get("status") != "running":
                    return
                job["batch"] = index + 1
            messages = self._review_all_messages(
                batch,
                context["language"],
                context["register"],
                context["rules_prompt"],
                context["references"][index],
                context["duplicates"],
            )
            try:
                answer = openai_compatible.chat(
                    context["endpoint"],
                    context["model"],
                    messages,
                    api_key=context["api_key"],
                    temperature=context["temperature"],
                    timeout=context["timeout"],
                    max_tokens=3000,
                    disable_reasoning=context["disable_reasoning"],
                )
            except Exception as error:
                with self.lock:
                    job = self.review_all_job
                    if job and job.get("id") == job_id and job.get("status") == "running":
                        job["status"] = "error"
                        job["error"] = str(error)
                        job["finished"] = _now()
                return
            with self.lock:
                job = self.review_all_job
                if not job or job.get("id") != job_id or job.get("status") != "running":
                    return
            parsed = openai_compatible.parse_review_changes(answer)
            batch_meta = {meta["name"]: meta for meta in batch}
            warnings: list[str] = []
            if parsed is None:
                changes: list[dict] = []
                warnings.append(i18n.t("Batch {batch}: the model's answer was not valid JSON; no changes were taken from it.", batch=index + 1))
            else:
                changes, warnings = self._clean_review_changes(parsed, batch_meta, index + 1)
            with self.lock:
                job = self.review_all_job
                if not job or job.get("id") != job_id or job.get("status") != "running":
                    return
                job["changes"].extend(changes)
                job["warnings"].extend(warnings)
                del job["warnings"][40:]
                job["processed"] = min(job["total"], job["processed"] + len(batch))
                job["batch"] = index + 1
        with self.lock:
            job = self.review_all_job
            if job and job.get("id") == job_id and job.get("status") == "running":
                job["status"] = "done"
                job["processed"] = job["total"]
                job["finished"] = _now()

    def _review_all_snapshot(self, job: dict | None) -> dict:
        if not job:
            return {
                "ok": True,
                "status": "idle",
                "total": 0,
                "processed": 0,
                "batches": 0,
                "batch": 0,
                "model": "",
                "started": "",
                "finished": "",
                "error": "",
                "warnings": [],
                "change_count": 0,
                "hidden_count": 0,
                "groups": [],
            }
        meta = job.get("entry_meta") or {}
        changes = job.get("changes") or []
        hidden_ids = job.get("hidden") or set()
        groups: dict[str, dict] = {}
        hidden_count = 0
        for change in changes:
            name = str(change.get("name", ""))
            if name not in groups:
                info = meta.get(name) or {}
                source = self.source_by_name.get(name)
                target = self.target.get(name)
                groups[name] = {
                    "name": name,
                    "index": info.get("index", 0),
                    "kind": info.get("kind", ""),
                    "context": info.get("context", ""),
                    "english": self._forms_to_json(self._display_forms(source)) if source else dict(info.get("english") or {}),
                    "spanish": self._forms_to_json(self._display_forms(target)) if target else dict(info.get("spanish") or {}),
                    "changes": [],
                }
            item = dict(change)
            item["hidden"] = str(item.get("id", "")) in hidden_ids
            if item["hidden"]:
                hidden_count += 1
            groups[name]["changes"].append(item)
        ordered = sorted(groups.values(), key=lambda group: (meta.get(group["name"]) or {}).get("index", 0))
        return {
            "ok": True,
            "status": job.get("status", "idle"),
            "total": int(job.get("total", 0)),
            "processed": int(job.get("processed", 0)),
            "batches": int(job.get("batches", 0)),
            "batch": int(job.get("batch", 0)),
            "model": job.get("model", ""),
            "started": job.get("started", ""),
            "finished": job.get("finished", ""),
            "error": job.get("error", ""),
            "warnings": list(job.get("warnings") or []),
            "change_count": len(changes),
            "hidden_count": hidden_count,
            "groups": ordered,
        }

    def review_all_status(self) -> dict:
        with self.lock:
            return self._review_all_snapshot(self.review_all_job)

    def start_review_all(self) -> dict:
        with self.lock:
            current = self.review_all_job
            if current and current.get("status") == "running":
                return self._review_all_snapshot(current)
            if self.settings.get("rules_only"):
                raise ApiError(i18n.t("Rules-only mode is on. Turn it off in Settings to ask a model."))
            metas: list[dict] = []
            for index, source in enumerate(self.queue):
                target = self.target.get(source.name)
                if target is None:
                    continue
                english = self._display_forms(source)
                spanish = self._display_forms(target)
                issues = self.rules.check(source.name, source.kind, english, spanish)
                local_checks = []
                for issue in issues[:6]:
                    message = str(issue.get("message") or "").strip()
                    if message:
                        local_checks.append(_clip(message, 220))
                metas.append({
                    "name": source.name,
                    "index": index,
                    "kind": source.kind,
                    "context": _clip((source.comment or source.section or "").strip(), 300),
                    "english": self._forms_to_json(english),
                    "spanish": self._forms_to_json(spanish),
                    "local_checks": local_checks,
                })
            if not metas:
                raise ApiError(i18n.t("There are no translated entries to review."))
            endpoint, model, api_key = self._chat_target()
            batches: list[list[dict]] = []
            current_batch: list[dict] = []
            size = 0
            for meta in metas:
                item_size = len(json.dumps(meta, ensure_ascii=False))
                if current_batch and (len(current_batch) >= REVIEW_ALL_MAX_ENTRIES or size + item_size > REVIEW_ALL_MAX_CHARS):
                    batches.append(current_batch)
                    current_batch = []
                    size = 0
                current_batch.append(meta)
                size += item_size
            if current_batch:
                batches.append(current_batch)
            references = [
                self._review_references({meta["name"] for meta in batch}, metas)
                for batch in batches
            ]
            duplicates = self._review_duplicates(metas)
            job_id = f"{time.time_ns()}-{threading.get_ident()}"
            job = {
                "id": job_id,
                "status": "running",
                "started": _now(),
                "finished": "",
                "model": model,
                "total": len(metas),
                "processed": 0,
                "batch": 0,
                "batches": len(batches),
                "entry_meta": {meta["name"]: meta for meta in metas},
                "changes": [],
                "hidden": set(),
                "warnings": [],
                "error": "",
                "cancel": False,
            }
            self.review_all_job = job
            context = {
                "endpoint": endpoint,
                "model": model,
                "api_key": api_key,
                "temperature": float(self.settings.get("temperature", 0.2)),
                "timeout": float(self.settings.get("timeout", 120)),
                "disable_reasoning": bool(self.settings.get("disable_reasoning", True)),
                "language": self.rules.language,
                "register": self.rules.register,
                "rules_prompt": self.rules.prompt(),
                "batches": batches,
                "references": references,
                "duplicates": duplicates,
            }
            thread = threading.Thread(target=self._run_review_all, args=(job_id, context), daemon=True, name="translait-review-all")
            self._review_all_thread = thread
            thread.start()
            return self._review_all_snapshot(job)

    def cancel_review_all(self) -> dict:
        with self.lock:
            job = self.review_all_job
            if job and job.get("status") == "running":
                job["cancel"] = True
                job["status"] = "cancelled"
                job["finished"] = _now()
            return self._review_all_snapshot(job)

    def set_review_change_hidden(self, change_id: str, hidden: bool) -> dict:
        with self.lock:
            job = self.review_all_job
            if not isinstance(job, dict):
                raise ApiError(i18n.t("There is no review to change."))
            target_id = str(change_id or "").strip()
            if not target_id or not any(
                str(change.get("id")) == target_id for change in (job.get("changes") or [])
            ):
                raise ApiError(i18n.t("That change is no longer in the review."))
            hidden_ids = job.setdefault("hidden", set())
            if hidden:
                hidden_ids.add(target_id)
            else:
                hidden_ids.discard(target_id)
            return self._review_all_snapshot(job)

    def apply_review_changes(self, changes: list) -> dict:
        with self.lock:
            if not isinstance(changes, list) or not changes:
                raise ApiError(i18n.t("No changes were selected."))
            if len(changes) > 200:
                raise ApiError(i18n.t("Too many changes in one request."))
            self._check_conflict()
            applied: list[dict] = []
            rejected: list[dict] = []
            working: dict[str, dict] = {}
            order: list[str] = []
            before_by_name: dict[str, dict] = {}
            current_job = self.review_all_job
            hidden_ids = current_job.get("hidden") if isinstance(current_job, dict) else None
            for position, item in enumerate(changes):
                change_id = str(item.get("id") if isinstance(item, dict) and item.get("id") not in (None, "") else position)
                if not isinstance(item, dict):
                    rejected.append({"id": change_id, "index": position, "error": i18n.t("That change is not valid.")})
                    continue
                if isinstance(hidden_ids, set) and change_id in hidden_ids:
                    rejected.append({"id": change_id, "index": position, "error": i18n.t("That change is hidden.")})
                    continue
                name = str(item.get("name") or item.get("entry") or "").strip()
                source = self.source_by_name.get(name)
                if source is None or name not in self.queue_names:
                    rejected.append({"id": change_id, "index": position, "error": i18n.t("{name} is not an entry this project translates.", name=name)})
                    continue
                target = self.target.get(name)
                if target is None:
                    rejected.append({"id": change_id, "index": position, "name": name, "error": i18n.t("{name} has no saved translation to change.", name=name)})
                    continue
                if name not in working:
                    display = self._display_forms(target)
                    working[name] = {
                        "display": self._forms_to_json(display),
                        "raw": None,
                    }
                    before_by_name[name] = self._snapshot(name)
                    order.append(name)
                display_map = working[name]["display"]
                form = item.get("form", "")
                form = "" if form is None else str(form)
                if source.kind == "string" and form in ("", "_", "text", "string", "null", "0"):
                    form = ""
                if form not in display_map:
                    rejected.append({"id": change_id, "index": position, "name": name, "error": i18n.t("The form {form} was not found in {name}.", form=form or "(singular)", name=name)})
                    continue
                find = item.get("find")
                replace = item.get("replace")
                if not isinstance(find, str) or not isinstance(replace, str) or not find or find == replace:
                    rejected.append({"id": change_id, "index": position, "name": name, "error": i18n.t("That change has no usable old and new text.")})
                    continue
                text = display_map.get(form, "")
                count = text.count(find)
                if count == 0:
                    rejected.append({"id": change_id, "index": position, "name": name, "error": i18n.t("The old text is no longer in the translation.")})
                    continue
                if count > 1:
                    rejected.append({"id": change_id, "index": position, "name": name, "error": i18n.t("The old text occurs more than once in the translation.")})
                    continue
                candidate = dict(display_map)
                candidate[form] = text.replace(find, replace, 1)
                try:
                    checked = self.validate(name, candidate)
                except ApiError as error:
                    rejected.append({"id": change_id, "index": position, "name": name, "error": str(error)})
                    continue
                if not checked["ok"]:
                    detail = "; ".join(str(issue.get("message") or "") for issue in checked["errors"][:2]).strip()
                    rejected.append({"id": change_id, "index": position, "name": name, "error": detail or i18n.t("The change does not pass the local checks.")})
                    continue
                working[name]["display"] = self._forms_to_json(checked["forms"])
                working[name]["raw"] = checked["_raw_forms"]
                applied.append({"id": change_id, "index": position, "name": name, "form": form})
            changed_names = [name for name in order if working[name].get("raw") is not None]
            if changed_names:
                old_entries = {name: self.target.get(name) for name in changed_names}
                try:
                    for name in changed_names:
                        source = self.source_by_name[name]
                        self.target[name] = Entry(name=name, kind=source.kind, forms=working[name]["raw"], translatable=True)
                        self.state.setdefault("status", {}).pop(name, None)
                    self._write_target()
                except Exception as error:
                    for name in changed_names:
                        old = old_entries[name]
                        if old is None:
                            self.target.pop(name, None)
                        else:
                            self.target[name] = old
                    raise ApiError(i18n.t("Could not write the target file: {error}", error=error)) from error
                self.file_problems = self._check_pairfree()
                current_index = self.current_index()
                for name in changed_names:
                    after = self._snapshot(name)
                    self._commit("review", name, before_by_name[name], after, current_index, current_index)
                self._save_state()
                job = self.review_all_job
                if isinstance(job, dict):
                    meta = job.get("entry_meta") or {}
                    for name in changed_names:
                        if name in meta:
                            meta[name]["spanish"] = self._forms_to_json(self._display_forms(self.target.get(name)))
                    applied_ids = {str(item["id"]) for item in applied if item.get("id") not in (None, "")}
                    if applied_ids and isinstance(job.get("changes"), list):
                        job["changes"] = [change for change in job["changes"] if str(change.get("id")) not in applied_ids]
                        hidden_ids = job.get("hidden")
                        if isinstance(hidden_ids, set):
                            hidden_ids.difference_update(applied_ids)
            result = self._payload_after()
            result.update({"ok": True, "applied": applied, "rejected": rejected})
            return result

    def list_models(self, endpoint: str | None = None, api_key: str | None = None, provider: str | None = None) -> list[str]:
        selected = None
        if provider:
            selected = next((item for item in self.settings.get("providers", []) if item.get("id") == str(provider)), None)
        if endpoint is None:
            endpoint = selected.get("endpoint", "") if selected else str(self.settings.get("endpoint", ""))
        if api_key:
            key = str(api_key)
        elif provider:
            key = str(selected.get("api_key", "")) if selected is not None else ""
        else:
            key = str(self.settings.get("api_key", ""))
        try:
            return openai_compatible.list_models(endpoint, key, timeout=15)
        except openai_compatible.ReviewError as error:
            raise ApiError(str(error)) from error

    # ------------------------------------------------------------------ bootstrap

    def bootstrap(self) -> dict:
        with self.lock:
            coverage = None
            if self.pf:
                try:
                    target = self.pf.read(self.target_path) if self.target_path.exists() else {}
                    own, own_total, vendor, vendor_total = self.pf.coverage(self.pf_english, target)
                    coverage = {"own": own, "own_total": own_total, "vendor": vendor, "vendor_total": vendor_total}
                except Exception:
                    coverage = None
            return {
                "ok": True,
                "project": {
                    "repo": str(self.repo),
                    "name": self.repo.name,
                    "source": str(self.source_path),
                    "target": str(self.target_path),
                    "source_language": self.source_language,
                    "target_language": self.target_language,
                    "format": self.config.get("format", {}).get("adapter", "auto"),
                    "rules": str(self.rules_path),
                    "scope": "own" if not self.include_vendor else "all",
                },
                "rules": self.rules.public(),
                "settings": self.settings_public(),
                "progress": self.progress(),
                "coverage": coverage,
                "entry": self.entry_payload(),
                "history": {"undo": int(self.state.get("cursor", 0)), "redo": len(self.history) - int(self.state.get("cursor", 0))},
                "file_problems": self.file_problems,
                "warnings": list(self.warnings),
                "needs_migration": self.needs_migration(),
                "settings_path": str(self.settings_path),
                "font_size": int(self.config.get("ui", {}).get("font_size", 15)),
                "ui": {"language": i18n.language(), "strings": i18n.catalog()},
            }

    def test_connection(self, payload: dict) -> dict:
        provider = str(payload.get("provider") or "")
        endpoint = payload.get("endpoint")
        if endpoint is None:
            selected = next((item for item in self.settings.get("providers", []) if item.get("id") == provider), None)
            endpoint = selected.get("endpoint", "") if selected else self.settings.get("endpoint", "")
        models = self.list_models(str(endpoint), payload.get("api_key") or None, provider or None)
        return {"ok": True, "models": models, "count": len(models)}

    # ------------------------------------------------------------------ file helpers

    def target_sha(self) -> str:
        return _sha256(self.target_path) if self.target_path.exists() else ""

    def file_summary(self) -> dict:
        return {
            "source_sha256": _sha256(self.source_path) if self.source_path.exists() else "",
            "target_sha256": self.target_sha(),
        }

    # ------------------------------------------------------------------ configuration

    def config_options(self) -> dict:
        """What the settings tabs need to show: current values and the choices."""
        project = self.config.get("project", {})
        stored_target = str(project.get("target", "android/app/src/main/res/values-es/strings.xml"))
        languages = configedit.available_target_languages()
        if self.target_language not in languages:
            languages.append(self.target_language)
        rules_stem = Path(self.rules_path).stem
        localizations = configedit.localization_options()
        if not any(option["code"] == rules_stem for option in localizations):
            localizations.append({
                "language": self.target_language,
                "code": rules_stem,
                "label": configedit.rules_language(self.rules_path) if self.rules_path.exists() else rules_stem,
                "file": str(self.config.get("rules", {}).get("file", f"rules/{rules_stem}.toml")),
            })
        return {
            "ui_language": str(self.config.get("ui", {}).get("language", "en")),
            "ui_languages": configedit.available_ui_languages(),
            "font_size": int(self.config.get("ui", {}).get("font_size", 15)),
            "source_language": self.source_language,
            "target_language": self.target_language,
            "target_languages": sorted(languages),
            "localization": rules_stem,
            "localizations": localizations,
            "help_localization": self.help_code,
            "help_localizations": self.help_localization_options(),
            "rules_file": str(self.config.get("rules", {}).get("file", f"rules/{self.target_language}.toml")),
            "repo": str(project.get("repo", ".")),
            "source": str(project.get("source", "android/app/src/main/res/values/strings.xml")),
            "target": stored_target,
            "header": str(project.get("header", "")),
            "include_vendor": bool(project.get("include_vendor", False)),
            "exclude_prefixes": list(project.get("exclude_prefixes", ["vendor_"])),
            "adapter": str(self.config.get("format", {}).get("adapter", "auto")),
        }


DEFAULT_SOURCE = "android/app/src/main/res/values/strings.xml"
DEFAULT_TARGET = "android/app/src/main/res/values-es/strings.xml"

_SKIP_PARTS = {".git", ".gradle", ".idea", "build", "node_modules", "out", "target"}


def _find_english_files(repo: Path, language: str = "en", limit: int = 50) -> list[str]:
    """Relative paths of English source files under ``repo``.

    Two shapes are recognised: an Android source set (``values/strings.xml``) and a
    JSON catalog (``i18n/<language>.json``, as TranslAIt's own interface uses).
    A ``values-<language>`` folder that already holds a translation is not a
    candidate. Build and hidden folders are pruned before they are entered, so a
    large checkout stays quick.
    """
    if not repo.is_dir():
        return []
    catalogue = f"{(language or 'en').strip() or 'en'}.json"
    found: list[str] = []
    for root, dirs, files in os.walk(repo):
        depth = len(Path(root).relative_to(repo).parts)
        if depth >= 10:
            dirs[:] = []
            continue
        dirs[:] = sorted(
            name for name in dirs
            if name not in _SKIP_PARTS and not name.startswith(".")
        )
        folder = Path(root).name
        if folder == "values" and "strings.xml" in files:
            found.append(str(Path(root).relative_to(repo) / "strings.xml"))
        elif folder == "i18n" and catalogue in files:
            found.append(str(Path(root).relative_to(repo) / catalogue))
        if len(found) >= limit:
            break
    return sorted(found)


def _target_relative(source_relative: str, language: str) -> str:
    """The translation path that matches an English source path, by convention."""
    source = Path(source_relative)
    if source.suffix.lower() == ".json":
        return str(source.parent / f"{language}.json")
    return str(source.parent.with_name(f"values-{language}") / source.name)


def _prefer_known_source(candidates: list[str], source_raw: str) -> list[str]:
    """Narrow several English files to the one the settings already name, if any.

    A checkout can carry more than one source set (``src/main`` and ``src/dev``,
    for example). A candidate that ends with the configured source path wins; then
    a single ``src/main`` candidate wins. Anything else stays a choice for the user.
    """
    wanted = (source_raw or "").strip().replace("\\", "/")
    while wanted.startswith("./"):
        wanted = wanted[2:]
    if wanted:
        matching = [relative for relative in candidates if relative == wanted or relative.endswith("/" + wanted)]
        if len(matching) == 1:
            return matching
    main = [relative for relative in candidates if "/src/main/" in "/" + relative]
    if len(main) == 1:
        return main
    return candidates



def locate_files(config_path: Path | str, repo_raw: str, ui_language: str, target_language: str, source_raw: str, target_raw: str, applied_target_language: str, localization: str = "", source_language: str = "") -> list[dict]:
    """Resolve the files a staged configuration would use, with existence flags.

    A dry run of apply_project_config for the settings dialog: it never raises
    for missing files, so the user can see what Save will find before pressing it.
    The target path follows the same values-<language>/ convention as saving does.
    """
    path = Path(config_path).expanduser().resolve()
    config_dir = path.parent
    try:
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ApiError(i18n.t("The configuration file could not be read: {error}", error=error)) from error

    repo_raw = (repo_raw or "").strip() or "."
    source_raw = (source_raw or "").strip()
    target_language = (target_language or "").strip()
    applied = (applied_target_language or "").strip()
    effective_target = (target_raw or "").strip()
    if applied and target_language and target_language != applied:
        if f"values-{applied}/" in effective_target:
            effective_target = effective_target.replace(f"values-{applied}/", f"values-{target_language}/")
        elif Path(effective_target).name == f"{applied}.json":
            effective_target = str(Path(effective_target).parent / f"{target_language}.json")

    repo_dir = _resolve_from(config_dir, repo_raw)
    source_path = _resolve_from(repo_dir, source_raw)
    target_path = _resolve_from(repo_dir, effective_target)
    source_language = (source_language or "").strip() or str(parsed.get("project", {}).get("source_language", "en"))

    discovered: list[str] = []
    found_source = ""
    found_target = ""
    if not source_path.is_file() and repo_dir.is_dir() and (target_language or applied):
        discovered = _find_english_files(repo_dir, source_language)
        if len(discovered) > 1:
            discovered = _prefer_known_source(discovered, source_raw)
        language = target_language or applied
        if len(discovered) == 1 and language:
            found_source = discovered[0]
            found_target = _target_relative(found_source, language)
            source_path = repo_dir / found_source
            target_path = repo_dir / found_target

    rules_raw = str(parsed.get("rules", {}).get("file", f"rules/{applied}.toml"))
    rules_path = Path(rules_raw)
    if not rules_path.is_absolute():
        rules_path = config_dir / rules_path
    if applied and target_language and target_language != applied and rules_path.name == f"{applied}.toml":
        rules_path = rules_path.parent / f"{target_language}.toml"
    if (localization or "").strip():
        rules_path = configedit.RULES_DIR / f"{localization.strip()}.toml"

    catalog_path = configedit.I18N_DIR / f"{(ui_language or '').strip()}.json"

    files = [
        {"key": "repo", "path": str(repo_dir), "exists": repo_dir.is_dir()},
        {"key": "source", "path": str(source_path), "exists": source_path.is_file()},
        {"key": "target", "path": str(target_path), "exists": target_path.is_file()},
        {"key": "rules", "path": str(rules_path), "exists": rules_path.is_file()},
        {"key": "catalog", "path": str(catalog_path), "exists": catalog_path.is_file()},
    ]
    if found_source:
        files[1]["relative"] = found_source
        files[2]["relative"] = found_target
        files[1]["note"] = i18n.t("Found in this folder automatically.")
    elif not files[1]["exists"]:
        files[1]["note"] = i18n.t(
            "No source file (values/strings.xml or i18n/{language}.json) was found in this folder. Set the project location to the folder that holds the project.",
            language=source_language,
        )
        for relative in discovered[:20]:
            files.append({"key": "candidate", "path": str(repo_dir / relative), "relative": relative, "exists": True})
    if not files[2]["exists"]:
        files[2]["note"] = i18n.t("It will be created when you save your first translation.")
    return files


def apply_project_config(config_path: Path | str, changes: dict, previous: "Project | None" = None) -> tuple["Project", bool]:
    """Edit config.toml with [changes] and return (the new Project, history_archived).

    Only the keys the settings tabs offer are accepted.  The file is edited line by
    line so its comments survive.  When the set of entry names changes, the undo
    history and the kept/skipped decisions no longer describe this file: they are
    copied to state/backup and cleared before the new Project reads them.
    """
    path = Path(config_path).expanduser().resolve()
    text = configedit.read_config(path)
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ApiError(i18n.t("The configuration file could not be read: {error}", error=error)) from error

    project_section = parsed.get("project", {})
    config_dir = path.parent
    old_repo = _resolve_from(config_dir, str(project_section.get("repo", ".")))
    stored_source = str(project_section.get("source", DEFAULT_SOURCE))
    stored_target = str(project_section.get("target", DEFAULT_TARGET))

    ui_language = changes.get("ui_language")
    if ui_language is not None:
        ui_language = str(ui_language).strip()
        if ui_language not in configedit.available_ui_languages():
            raise ApiError(i18n.t("There is no interface catalog for “{code}”.", code=ui_language))

    target_language = changes.get("target_language")
    new_target_stored = stored_target
    old_code = str(project_section.get("target_language", ""))
    new_code = old_code
    if target_language is not None:
        target_language = str(target_language).strip()
        new_code = target_language
    localization = changes.get("localization")
    if localization is not None:
        localization = str(localization).strip()
    help_localization = changes.get("help_localization")
    if help_localization is not None:
        help_localization = str(help_localization).strip()
        help_localization = _canonical_locale(help_localization) if help_localization else ""
    current_rules_raw = str(parsed.get("rules", {}).get("file", f"rules/{old_code}.toml"))
    current_rules_path = Path(current_rules_raw)
    if not current_rules_path.is_absolute():
        current_rules_path = config_dir / current_rules_path
    follows_convention = (
        current_rules_path.name == f"{old_code}.toml"
        or configedit.rules_base_language(current_rules_path) == old_code
    )
    if target_language is not None and target_language != old_code:
        if target_language not in configedit.available_target_languages():
            raise ApiError(i18n.t("There are no rules for “{code}”: expected rules/{code}.toml.", code=target_language))
        if follows_convention:
            candidate = current_rules_path.parent / f"{target_language}.toml"
            if not candidate.exists():
                raise ApiError(i18n.t("There are no rules for “{code}”: expected {path}.", code=target_language, path=candidate))
        if "target" not in changes and old_code:
            if f"values-{old_code}/" in stored_target:
                new_target_stored = stored_target.replace(f"values-{old_code}/", f"values-{target_language}/")
            elif Path(stored_target).name == f"{old_code}.json":
                new_target_stored = str(Path(stored_target).parent / f"{target_language}.json")
    if localization is not None:
        options = configedit.localization_options()
        if not any(option["code"] == localization and option["language"] == new_code for option in options):
            raise ApiError(
                i18n.t(
                    "There is no localization “{code}” for the {language} target language.",
                    code=localization,
                    language=new_code,
                )
            )

    source_language = changes.get("source_language")
    if source_language is not None:
        source_language = str(source_language).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", source_language):
            raise ApiError(i18n.t("Enter a source language code such as en."))

    header = changes.get("header")
    if header is not None:
        header = str(header).replace("\r\n", "\n").replace("\r", "\n")

    adapter_raw = changes.get("adapter")
    if adapter_raw is not None:
        adapter_raw = str(adapter_raw).strip() or "auto"

    include_vendor = changes.get("include_vendor")
    if include_vendor is not None:
        include_vendor = bool(include_vendor)

    exclude_prefixes = changes.get("exclude_prefixes")
    if exclude_prefixes is not None:
        if not isinstance(exclude_prefixes, list) or not all(isinstance(item, str) for item in exclude_prefixes):
            raise ApiError(i18n.t("Excluded prefixes must be a list of text values."))
        exclude_prefixes = [item.strip() for item in exclude_prefixes if item.strip()]

    font_size = changes.get("font_size")
    if font_size is not None:
        if isinstance(font_size, bool):
            raise ApiError(i18n.t("Text size must be a number between 11 and 24."))
        try:
            font_size = int(font_size)
        except (TypeError, ValueError):
            raise ApiError(i18n.t("Text size must be a number between 11 and 24.")) from None
        if not 11 <= font_size <= 24:
            raise ApiError(i18n.t("Text size must be a number between 11 and 24."))

    repo_raw = str(changes.get("repo") if changes.get("repo") is not None else project_section.get("repo", ".")).strip()
    source_raw = str(changes.get("source") if changes.get("source") is not None else stored_source).strip()
    target_raw = str(changes.get("target") if changes.get("target") is not None else new_target_stored).strip()
    for label, value in (("repo", repo_raw), ("source", source_raw), ("target", target_raw)):
        if not value:
            raise ApiError(i18n.t("The {label} path cannot be empty.", label=label))

    repo_dir = _resolve_from(config_dir, repo_raw)
    if not repo_dir.is_dir():
        raise ApiError(i18n.t("The repository folder does not exist: {path}", path=repo_dir))
    source_path = _resolve_from(repo_dir, source_raw)
    target_path = _resolve_from(repo_dir, target_raw)

    adapter_name = adapter_raw if adapter_raw is not None else str(parsed.get("format", {}).get("adapter", "auto"))
    try:
        adapter = load_format(select_adapter(adapter_name, source_path))
    except Exception as error:
        raise ApiError(i18n.t("Unknown format adapter “{name}”: {error}", name=adapter_name, error=error)) from error
    if not source_path.is_file():
        raise ApiError(i18n.t("The source file does not exist: {path}", path=source_path))
    try:
        new_names = {entry.name for entry in adapter.read_source(source_path)}
    except Exception as error:
        raise ApiError(i18n.t("The source file could not be read: {error}", error=error)) from error
    if target_path.exists():
        try:
            adapter.read_target(target_path)
        except Exception as error:
            raise ApiError(i18n.t("The target file could not be read: {error}", error=error)) from error

    stored_help_raw = str(project_section.get("help_localization", "") or "").strip()
    stored_help = _canonical_locale(stored_help_raw) if stored_help_raw else ""
    effective_help = help_localization if help_localization is not None else stored_help
    if effective_help:
        if effective_help.split("-", 1)[0] != new_code:
            raise ApiError(
                i18n.t(
                    "The translation help localization must be for {language}.",
                    language=new_code,
                )
            )
        help_files = {
            code: path
            for code, path in _locale_translation_files(source_path)
            if path.resolve() != target_path.resolve()
        }
        if effective_help not in help_files:
            raise ApiError(
                i18n.t(
                    "There is no translation file for “{code}” beside the source file.",
                    code=effective_help,
                )
            )

    recognized = {
        "ui_language", "target_language", "source_language", "localization", "repo", "source", "target",
        "header", "include_vendor", "exclude_prefixes", "adapter", "font_size", "help_localization",
    }
    if not (recognized & set(changes)):
        raise ApiError(i18n.t("Nothing to change in the configuration."))

    # ------------------------------------------------------------------ write config.toml
    if ui_language is not None and ui_language != str(parsed.get("ui", {}).get("language", "en")):
        text = configedit.set_toml_value(text, "ui", "language", ui_language)
    if target_language is not None and target_language != old_code:
        text = configedit.set_toml_value(text, "project", "target_language", target_language)
    if localization is not None:
        if Path(current_rules_raw).is_absolute():
            value = str(configedit.RULES_DIR / f"{localization}.toml")
        else:
            value = f"rules/{localization}.toml"
        text = configedit.set_toml_value(text, "rules", "file", value)
    elif target_language is not None and target_language != old_code and follows_convention:
        new_rules = current_rules_path.parent / f"{target_language}.toml"
        value = str(new_rules) if Path(current_rules_raw).is_absolute() else f"rules/{target_language}.toml"
        text = configedit.set_toml_value(text, "rules", "file", value)
    if repo_raw != str(project_section.get("repo", ".")):
        text = configedit.set_toml_value(text, "project", "repo", repo_raw)
    if source_raw != stored_source:
        text = configedit.set_toml_value(text, "project", "source", source_raw)
    if target_raw != stored_target:
        text = configedit.set_toml_value(text, "project", "target", target_raw)
    if help_localization is not None and effective_help != stored_help:
        text = configedit.set_toml_value(text, "project", "help_localization", effective_help)
    if source_language is not None and source_language != str(project_section.get("source_language", "en")):
        text = configedit.set_toml_value(text, "project", "source_language", source_language)
    if header is not None and header != str(project_section.get("header", "")):
        text = configedit.set_toml_value(text, "project", "header", header)
    if include_vendor is not None and include_vendor != bool(project_section.get("include_vendor", False)):
        text = configedit.set_toml_value(text, "project", "include_vendor", include_vendor)
    if exclude_prefixes is not None and exclude_prefixes != list(project_section.get("exclude_prefixes", ["vendor_"])):
        text = configedit.set_toml_value(text, "project", "exclude_prefixes", exclude_prefixes)
    if adapter_raw is not None and adapter_raw != str(parsed.get("format", {}).get("adapter", "auto")):
        text = configedit.set_toml_value(text, "format", "adapter", adapter_raw)
    if font_size is not None and font_size != int(parsed.get("ui", {}).get("font_size", 15)):
        text = configedit.set_toml_value(text, "ui", "font_size", font_size)

    # ------------------------------------------------------------------ decisions that no longer fit
    paths_changed = repo_raw != str(project_section.get("repo", ".")) or source_raw != stored_source or target_raw != stored_target
    archived = False
    if previous is not None:
        old_key = previous.state_key
        new_key = _project_key(source_path, target_path)
        names_differ = new_names != {entry.name for entry in previous.source_entries}
        has_decisions = bool(previous.history) or bool(previous.state.get("status"))
        if names_differ and not paths_changed and has_decisions:
            # Same pair of files, but the source now holds other entries: the
            # decisions cannot describe it any more. Keep a copy and start clean.
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup_dir = previous.backup_dir
            backup_dir.mkdir(parents=True, exist_ok=True)
            if previous.history_path.exists():
                shutil.copy2(previous.history_path, backup_dir / f"{stamp}-history.jsonl")
            previous.state["status"] = {}
            previous.state["cursor"] = 0
            previous.state["current"] = 0
            previous.state["target_sha"] = ""
            _atomic_write(previous.state_path, json.dumps(previous.state, ensure_ascii=False, indent=2) + "\n", 0o600)
            _atomic_write(previous.history_path, "", 0o600)
            previous.history = []
            snapshot_state, snapshot_history = previous._snapshot_paths(new_key)
            snapshot_state.unlink(missing_ok=True)
            snapshot_history.unlink(missing_ok=True)
            archived = True
        if paths_changed:
            # The project that is being left keeps its own decisions; the new one
            # restores its snapshot (or starts clean) when it loads.
            previous.state["project"] = old_key
            _atomic_write(previous.state_path, json.dumps(previous.state, ensure_ascii=False, indent=2) + "\n", 0o600)
            _atomic_write(
                previous.history_path,
                "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in previous.history),
                0o600,
            )

    old_current_name = None
    if previous is not None and not paths_changed and previous.queue:
        old_current_name = previous.queue[previous.current_index()].name

    configedit.write_config(path, text)
    project = Project(path)
    if old_current_name is not None:
        try:
            index = project._index_of(old_current_name)
        except ApiError:
            index = 0
        if index != int(project.state.get("current", 0)):
            project.state["current"] = index
            project._save_state()
    return project, archived


def _resolve_from(base: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path).resolve()
