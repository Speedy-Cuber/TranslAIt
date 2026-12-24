"""Translation-file formats.

An adapter turns one repository file format into plain entries and back.  The rest of
the tool never parses XML, JSON, PO or ARB itself: it only asks an adapter for the
source entries, the target entries, and a rendered target file.

Adding a format means adding a module with the same four functions this package
exposes: read_source, read_target, render and same_text.  Set `[format] adapter` in
config.toml to the module name (without .py).
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Entry:
    """One translatable entry as the adapter found it.

    `forms` maps a plural quantity to its text; a singular string uses None.
    Text is the file's own text (entities and \\' already decoded only when the
    adapter says so).  Adapters keep the raw file text so a render can round-trip it.
    """

    name: str
    kind: str  # "string" or "plurals"
    forms: dict[Any, str]
    translatable: bool = True
    comment: str = ""
    section: str = ""
    gap: bool = False
    order: int = 0


def select(name: str, source_path) -> str:
    """The adapter to use, inferring ``auto`` from the source file's extension."""
    choice = (name or "").strip()
    if choice and choice != "auto":
        return choice
    from pathlib import Path

    return "json_catalog" if Path(source_path).suffix.lower() == ".json" else "android_xml"


def load(name: str):
    """The adapter module named `name` (e.g. "android_xml")."""
    if name in ("android", "android_xml"):
        name = "formats.android_xml"
    elif name in ("json", "json_catalog"):
        name = "formats.json_catalog"
    elif "." not in name:
        name = f"formats.{name}"
    module = importlib.import_module(name)
    for function in ("read_source", "read_target", "render", "same_text", "display", "raw"):
        if not hasattr(module, function):
            raise ValueError(f"format adapter {name!r} has no {function}()")
    return module
