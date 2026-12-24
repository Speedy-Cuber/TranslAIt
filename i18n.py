"""The translator's own interface strings.

The English text is the key.  A translation is a JSON object in
``static/i18n/<language>.json`` that maps that key to the translated text; a
missing key falls back to the English key, so a partial translation works.
Placeholders are written ``{name}`` and filled by :func:`t`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIRECTORY = ROOT / "static" / "i18n"
DEFAULT_LANGUAGE = "en"
_PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

_language = DEFAULT_LANGUAGE
_strings: dict[str, str] = {}


def load(language: str = DEFAULT_LANGUAGE) -> str:
    """Load one interface language, falling back to English when it is missing."""
    global _language, _strings
    requested = (language or DEFAULT_LANGUAGE).strip() or DEFAULT_LANGUAGE
    path = DIRECTORY / f"{requested}.json"
    if not path.is_file():
        requested = DEFAULT_LANGUAGE
        path = DIRECTORY / f"{DEFAULT_LANGUAGE}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    _strings = {str(key): str(value) for key, value in data.items()}
    _language = requested
    return _language


def t(key: str, **values) -> str:
    """The text for [key], with ``{name}`` placeholders filled from [values]."""
    text = _strings.get(key, key)
    if not values:
        return text
    return _PLACEHOLDER.sub(lambda match: str(values.get(match.group(1), match.group(0))), text)


def language() -> str:
    return _language


def catalog() -> dict[str, str]:
    """A copy of the loaded strings, for the browser."""
    return dict(_strings)


load()
