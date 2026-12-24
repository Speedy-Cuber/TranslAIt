"""Language-neutral checks for one entry.

These are the rules that apply to every translation, not to Spanish only: the
placeholders, the escapes, empty text, text left in English, the shape of a plural.
Language-specific advice lives in rules/<locale>.toml and is applied by engine.py.
"""
from __future__ import annotations

import re

import i18n

PLACEHOLDER = re.compile(r"%(?:(\d+)\$)?[-#+ 0,(]*\d*(?:\.\d+)?([a-zA-Z])")


def placeholders(text: str) -> list[tuple[int, str]]:
    """The placeholders of [text] as (position, letter), ignoring %% (a percent sign)."""
    found = PLACEHOLDER.findall(text.replace("%%", ""))
    return sorted((int(pos) if pos else i + 1, kind) for i, (pos, kind) in enumerate(found))


def placeholder_tokens(text: str) -> list[str]:
    """The placeholders as the file writes them, for display beside the English."""
    return [match.group(0) for match in PLACEHOLDER.finditer(text.replace("%%", ""))]


def issue(level: str, code: str, message: str, form=None, fixes=None) -> dict:
    out = {"level": level, "code": code, "message": message}
    if form is not None:
        out["form"] = form
    if fixes:
        out["fixes"] = fixes
    return out


def check(
    name: str,
    kind: str,
    english: dict,
    spanish: dict,
    *,
    length_factor: float = 1.6,
    inverted_punctuation: bool = False,
) -> list[dict]:
    """What is wrong with one translated entry, in words. Inputs are display text."""
    issues: list[dict] = []
    wanted = {tuple(placeholders(text)) for text in english.values()}

    if kind == "plurals":
        if "other" not in spanish or not spanish.get("other", "").strip():
            issues.append(issue("error", "plural-other", i18n.t('A plural needs its "other" form.')))
        for quantity in english:
            if quantity not in spanish:
                issues.append(issue("warning", "plural-missing", i18n.t('The English plural has a "{quantity}" form that this one leaves out.', quantity=quantity), quantity))

    for quantity, text in spanish.items():
        label = quantity if quantity is not None else None
        where = f' ({quantity})' if quantity is not None else ""
        if not text.strip():
            issues.append(issue("error", "empty", i18n.t("{name}{where}: the text is empty.", name=name, where=where), label))
            continue

        got = tuple(placeholders(text))
        english_text = english.get(quantity)
        if english_text is None and len(english) == 1:
            english_text = next(iter(english.values()))
        if got not in wanted and not (kind == "plurals" and not got):
            got_text = ", ".join(placeholder_tokens(text)) or "none"
            if english_text is not None:
                want_text = ", ".join(placeholder_tokens(english_text)) or "none"
            else:
                want_text = ", ".join(sorted({token for value in english.values() for token in placeholder_tokens(value)})) or "none"
            issues.append(
                issue(
                    "error",
                    "placeholders",
                    i18n.t(
                        "{name}{where}: placeholders ({got}) differ from the English ({want}).",
                        name=name,
                        where=where,
                        got=got_text,
                        want=want_text,
                    ),
                    label,
                )
            )

        if english_text is not None:
            if text == english_text and text.strip():
                issues.append(issue("warning", "identical", i18n.t("{name}{where}: still identical to the English text.", name=name, where=where), label))
            if text.strip() == text and english_text.strip() != english_text:
                issues.append(issue("info", "spacing", i18n.t("{name}{where}: the English text has a space at its edge that this one does not.", name=name, where=where), label))
            if "%%" in english_text and "%%" not in text:
                issues.append(issue("warning", "percent", i18n.t("{name}{where}: the English text has %% (a percent sign); keep it.", name=name, where=where), label))
            if "%%" in text and "%%" not in english_text:
                issues.append(issue("warning", "percent", i18n.t("{name}{where}: %% has no match in the English text.", name=name, where=where), label))
            if "  " in text and "  " not in english_text:
                issues.append(issue("warning", "double-space", i18n.t("{name}{where}: two spaces in a row.", name=name, where=where), label))
            if text != text.strip():
                issues.append(issue("info", "edge-space", i18n.t("{name}{where}: a space at the start or end.", name=name, where=where), label))
            if "\n" in english_text and "\n" not in text:
                issues.append(issue("info", "line-break", i18n.t("{name}{where}: the English text has a line break; this one does not.", name=name, where=where), label))
            factor = 1.35 if len(english_text.strip()) < 24 else length_factor
            if len(english_text.strip()) >= 8 and len(text) > max(12, len(english_text) * factor):
                issues.append(
                    issue(
                        "warning",
                        "length",
                        i18n.t(
                            "{name}{where}: {length} characters to the English {english_length}; it may not fit.",
                            name=name,
                            where=where,
                            length=len(text),
                            english_length=len(english_text),
                        ),
                        label,
                    )
                )

        if inverted_punctuation:
            if "?" in text and "¿" not in text:
                issues.append(issue("warning", "question-mark", i18n.t("{name}{where}: a Spanish question starts with ¿.", name=name, where=where), label))
            if "!" in text and "¡" not in text:
                issues.append(issue("warning", "exclamation-mark", i18n.t("{name}{where}: a Spanish exclamation starts with ¡.", name=name, where=where), label))
            if english_text and "..." in text and "…" in english_text:
                issues.append(issue("info", "ellipsis", i18n.t("{name}{where}: the app uses … (one character) rather than ...", name=name, where=where), label))

    return issues
