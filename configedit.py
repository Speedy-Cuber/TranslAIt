"""Small helpers for reading and editing the tool's own config.toml from the GUI.

config.toml is hand-written and carries comments, so it is edited by replacing one
``key = value`` line inside a named section rather than being rewritten from parsed
data (tomllib cannot round-trip comments).  Everything else in the file survives.
"""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
I18N_DIR = ROOT / "static" / "i18n"
RULES_DIR = ROOT / "rules"

_SECTION = re.compile(r"^\[(?P<name>[^\]]+)\]\s*$")
_KEY = re.compile(r"^(?P<prefix>\s*(?:export\s+)?)(?P<key>[\w.-]+)\s*=\s*(?P<value>.*)$")
_TABLE_LINE = re.compile(r"^\s*\[\[?[^\]]+\]\]?\s*$")


def _toml_string(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _toml_array(values: list[str]) -> str:
    return "[" + ", ".join(_toml_string(value) for value in values) + "]"


def _glossary_block(term: dict) -> list[str]:
    lines = [
        "[[glossary]]",
        f"english = {_toml_string(term['english'])}",
        f"spanish = {_toml_string(term['spanish'])}",
    ]
    forms = [str(form) for form in term.get("forms") or [] if str(form).strip()]
    if forms:
        lines.append(f"forms = {_toml_array(forms)}")
    if term.get("note"):
        lines.append(f"note = {_toml_string(term['note'])}")
    trigger = str(term.get("trigger") or "")
    if trigger:
        if "'" not in trigger:
            lines.append(f"trigger = '{trigger}'")
        else:
            lines.append(f"trigger = {_toml_string(trigger)}")
    return lines


def upsert_glossary_term(text: str, term: dict) -> tuple[str, bool]:
    """Add a glossary term, or replace the one with the same English text.

    The rest of the rules file is kept byte for byte: only the matching
    ``[[glossary]]`` block is rewritten, or a new block is inserted before the
    first ``[[avoid]]`` section (or at the end). Returns (new text, replaced).
    """
    english = str(term["english"]).strip()
    lines = text.split("\n")
    starts = [index for index, line in enumerate(lines) if line.strip() == "[[glossary]]"]
    for start in starts:
        end = len(lines)
        for index in range(start + 1, len(lines)):
            if lines[index].lstrip().startswith("[["):
                end = index
                break
        block = "\n".join(lines[start:end])
        try:
            parsed = tomllib.loads(block)
        except tomllib.TOMLDecodeError:
            continue
        entries = parsed.get("glossary") or []
        if not entries:
            continue
        existing = entries[0]
        if str(existing.get("english", "")).strip().casefold() != english.casefold():
            continue
        kept = {
            "english": str(existing.get("english") or english),
            "spanish": str(term["spanish"]),
            "forms": term.get("forms") or [],
            "note": term.get("note", ""),
            "trigger": existing.get("trigger", ""),
        }
        lines[start:end] = _glossary_block(kept) + [""]
        candidate = "\n".join(lines)
        candidate = candidate if candidate.endswith("\n") else candidate + "\n"
        _check_glossary(candidate, english)
        return candidate, True

    block = _glossary_block(term)
    avoid = next((index for index, line in enumerate(lines) if line.strip() == "[[avoid]]"), None)
    if avoid is not None:
        lines[avoid:avoid] = block + [""]
    else:
        while lines and not lines[-1].strip():
            lines.pop()
        lines.extend([""] + block + [""])
    candidate = "\n".join(lines)
    candidate = candidate if candidate.endswith("\n") else candidate + "\n"
    _check_glossary(candidate, english)
    return candidate, False


def _check_glossary(text: str, english: str) -> None:
    """Refuse an edit that no longer parses or lost the term it meant to write."""
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"the edited rules file is not valid TOML: {error}") from error
    entries = parsed.get("glossary") or []
    if not any(str(entry.get("english", "")).strip().casefold() == english.casefold() for entry in entries):
        raise ValueError("the edited rules file lost the glossary term")


def set_toml_value(text: str, section: str, key: str, value) -> str:
    """Return [text] with ``section.key`` set to [value], comments and order kept.

    The first assignment of the key inside the section is replaced; when the key is
    missing it is added right after the section header; a missing section is appended
    at the end of the file.  Strings are written as TOML basic strings and lists as
    inline arrays.
    """
    if isinstance(value, list):
        rendered = "[" + ", ".join(json.dumps(str(item), ensure_ascii=False) for item in value) + "]"
    else:
        rendered = json.dumps(value, ensure_ascii=False)
    lines = text.split("\n")
    start = None
    for index, line in enumerate(lines):
        match = _SECTION.match(line.strip())
        if match and match.group("name") == section:
            start = index
            break
    if start is None:
        block = [f"[{section}]", f"{key} = {rendered}", ""]
        return text.rstrip("\n") + "\n\n" + "\n".join(block)

    end = len(lines)
    for index in range(start + 1, len(lines)):
        if _SECTION.match(lines[index].strip()):
            end = index
            break
    for index in range(start + 1, end):
        match = _KEY.match(lines[index])
        if match and match.group("key") == key:
            lines[index] = f"{match.group('prefix')}{key} = {rendered}"
            return "\n".join(lines)
    lines.insert(start + 1, f"{key} = {rendered}")
    return "\n".join(lines)


def available_ui_languages() -> list[str]:
    """The interface languages that have a catalog file."""
    codes = sorted(path.stem for path in I18N_DIR.glob("*.json"))
    if "en" not in codes:
        codes.insert(0, "en")
    return codes


def _rules_data(path: Path) -> dict:
    """The parsed rules file, or {} when it cannot be read."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return {}


def rules_language(path: Path) -> str:
    """The language name a rules file gives itself."""
    return str(_rules_data(path).get("language") or path.stem)


def rules_base_language(path: Path) -> str:
    """The target language a rules file belongs to (a variant names its base)."""
    return str(_rules_data(path).get("variant_of") or path.stem)


def available_target_languages() -> list[str]:
    """The target languages that have a base rules file.

    A rules file with ``variant_of`` is a localization of another language, not a
    language of its own, so it is offered in the Localization select instead.
    """
    return sorted(
        path.stem
        for path in RULES_DIR.glob("*.toml")
        if not _rules_data(path).get("variant_of")
    )


def localization_options() -> list[dict]:
    """Every rules file, labelled by its own language, grouped by target language."""
    return [
        {
            "language": rules_base_language(path),
            "code": path.stem,
            "label": rules_language(path),
            "file": f"rules/{path.name}",
        }
        for path in sorted(RULES_DIR.glob("*.toml"))
    ]


def read_config(path: Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def write_config(path: Path, text: str) -> None:
    temporary = Path(str(path) + ".tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(path)
