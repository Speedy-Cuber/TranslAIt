"""A JSON catalog: an object of English text to translated text.

TranslAIt's own interface uses this shape (``static/i18n/en.json`` and the
translations beside it), and so do many small tools. The English sentence is the
key, so the source file holds the same text on both sides; a translation file
holds only the entries that were translated, in source order.

The file has no comments, so there is no header and no per-entry context: the
header argument to ``render`` is ignored.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import Entry


def _read(path: Path) -> list[Entry]:
    text = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"the JSON catalog is not valid: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("a JSON catalog must be an object of text to text")
    entries: list[Entry] = []
    for order, (name, value) in enumerate(data.items()):
        if not isinstance(value, str):
            raise ValueError(f"the catalog entry {name!r} is not text")
        entries.append(Entry(name=name, kind="string", forms={None: value}, order=order))
    return entries


def read_source(path: Path) -> list[Entry]:
    return _read(path)


def read_target(path: Path) -> list[Entry]:
    return _read(path)


def display(text: str) -> str:
    """The editor shows the file's text unchanged: JSON escapes are already decoded."""
    return text


def raw(text: str) -> str:
    """The editor's text is written back unchanged; json.dumps does the escaping."""
    return text


def same_text(left: str, right: str) -> bool:
    return left == right


def render(entries: list[Entry], source_entries: list[Entry], header: str) -> str:
    """The target file: only the entries present in `entries`, in source order."""
    by_name = {entry.name: entry for entry in entries}
    source_names = {entry.name for entry in source_entries}
    ordered: dict[str, str] = {}
    for source in source_entries:
        entry = by_name.get(source.name)
        if entry is None:
            continue
        ordered[entry.name] = entry.forms.get(None, entry.forms.get("", ""))
    for entry in entries:
        if entry.name in source_names:
            continue
        ordered[entry.name] = entry.forms.get(None, entry.forms.get("", ""))
    return json.dumps(ordered, ensure_ascii=False, indent=2) + "\n"
