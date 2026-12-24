#!/usr/bin/env python3
"""Build or check static/i18n/en.json from the strings the code uses.

English is the key.  The extractor reads ``t("...")`` and ``i18n.t("...")``
calls in the Python and JavaScript, and ``data-i18n*="..."`` attributes in the
page, so the catalog cannot silently drift from the interface.

    python3 tools/extract_ui_strings.py
    python3 tools/extract_ui_strings.py --check
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "static/i18n/en.json"
JS = ROOT / "static/app.js"
PAGE = ROOT / "static/index.html"
PYTHON_DIRS = [ROOT, ROOT / "rules", ROOT / "review", ROOT / "formats"]

JS_CALL = re.compile(r'(?<![\w$])t\(\s*"((?:[^"\\]|\\.)*)"')
PY_CALL = re.compile(r"""\bi18n\.t\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')""")
ATTRIBUTE = re.compile(r'data-i18n(?:-[a-z-]+)?="([^"]*)"')
# Keys reached through a variable (STATUS_KEYS) are marked with "// i18n: <key>".
JS_COMMENT_KEY = re.compile(r"//\s*i18n:\s*(.+?)\s*$", re.M)


def _decode(raw: str) -> str:
    # JS matches capture the inside of the quotes; Python matches include them.
    if raw.startswith("'"):
        inner = raw[1:-1].replace("\\'", "'")
        return json.loads('"' + inner.replace('"', '\\"') + '"')
    if raw.startswith('"'):
        return json.loads(raw)
    return json.loads(f'"{raw}"')


def _python_files() -> list[Path]:
    seen = set()
    for folder in PYTHON_DIRS:
        for path in sorted(folder.glob("*.py")):
            if path.name in {"i18n.py", "selftest.py"} or path.parent == ROOT / "tools":
                continue
            if path not in seen:
                seen.add(path)
    return sorted(seen)


def used_keys() -> set[str]:
    keys: set[str] = set()
    js = JS.read_text(encoding="utf-8")
    keys.update(_decode(match.group(1)) for match in JS_CALL.finditer(js))
    keys.update(match.group(1).strip() for match in JS_COMMENT_KEY.finditer(js))
    page = PAGE.read_text(encoding="utf-8")
    keys.update(html.unescape(match.group(1)) for match in ATTRIBUTE.finditer(page))
    for path in _python_files():
        text = path.read_text(encoding="utf-8")
        keys.update(_decode(match.group(1)) for match in PY_CALL.finditer(text))
    return keys


def existing() -> dict[str, str]:
    if not CATALOG.exists():
        return {}
    data = json.loads(CATALOG.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report a catalog that is not in sync")
    args = parser.parse_args()
    keys = used_keys()
    if args.check:
        current = existing()
        missing = sorted(keys - set(current))
        extra = sorted(set(current) - keys)
        if missing or extra:
            for key in missing:
                print(f"missing from en.json: {key!r}")
            for key in extra:
                print(f"not used any more: {key!r}")
            return 1
        print(f"{len(keys)} interface strings in sync.")
        return 0
    current = existing()
    catalog = {key: current.get(key, key) for key in sorted(keys)}
    CATALOG.parent.mkdir(parents=True, exist_ok=True)
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(catalog)} strings to {CATALOG.relative_to(ROOT)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
