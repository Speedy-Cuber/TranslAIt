"""Android string resources (`res/values*/strings.xml`).

The file is read by a small tokeniser rather than ElementTree so comments, blank
lines and the original order survive, and so a target file can be rendered in the
source file's order.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import Entry

# A comment, or one complete <string>/<plurals> element.  Resource names never
# contain '>' and the files have no CDATA or self-closing strings (checked when the
# adapter was written), so this is enough and keeps the raw text.
TOKEN = re.compile(
    r"<!--(?P<comment>.*?)-->"
    r"|<(?P<tag>string|plurals)\b(?P<attrs>[^>]*)>(?P<body>.*?)</(?P=tag)>",
    re.S,
)
ITEM = re.compile(r"<item\b(?P<attrs>[^>]*)>(?P<body>.*?)</item>", re.S)
NAME = re.compile(r'\bname\s*=\s*"([^"]*)"')
TRANSLATABLE = re.compile(r'\btranslatable\s*=\s*"([^"]*)"')
QUANTITY = re.compile(r'\bquantity\s*=\s*"([^"]*)"')
XML_ENTITY = re.compile(r"&(#[xX][0-9a-fA-F]+|#\d+|amp|lt|gt|quot|apos);")

_NAMED = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}


def _unescape_xml(text: str) -> str:
    def one(match: re.Match[str]) -> str:
        body = match.group(1)
        if body in _NAMED:
            return _NAMED[body]
        if body[:2].lower() == "#x":
            return chr(int(body[2:], 16))
        if body.startswith("#"):
            return chr(int(body[1:]))
        return match.group(0)

    return XML_ENTITY.sub(one, text)


def _unescape_android(text: str) -> str:
    """File text as the app shows it: \\n, \\', \\", \\t, \\\\ and \\uXXXX."""
    out: list[str] = []
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "t":
                out.append("\t")
                i += 2
                continue
            if nxt in ("'", '"', "\\"):
                out.append(nxt)
                i += 2
                continue
            if nxt == "u" and i + 6 <= len(text) and re.fullmatch(r"[0-9a-fA-F]{4}", text[i + 2 : i + 6]):
                out.append(chr(int(text[i + 2 : i + 6], 16)))
                i += 6
                continue
            out.append(char)
            out.append(nxt)
            i += 2
            continue
        out.append(char)
        i += 1
    return "".join(out)


def display(text: str) -> str:
    """Raw file text -> what the editor shows (entities and Android escapes decoded)."""
    return _unescape_android(_unescape_xml(text))


def raw(text: str) -> str:
    """Editor text -> Android file text (entities and the escapes Android needs)."""
    text = (
        text.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace('"', '\\"')
        .replace("\t", "\\t")
        .replace("\n", "\\n")
    )
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def same_text(left: str, right: str) -> bool:
    return display(left) == display(right)


def _parse_entry(tag: str, attrs: str, body: str, *, order: int, section: str, comment: str, gap: bool) -> Entry:
    name_match = NAME.search(attrs)
    if not name_match:
        raise ValueError(f"an Android resource has no name: <{tag}{attrs}>")
    name = name_match.group(1)
    translatable = TRANSLATABLE.search(attrs)
    translatable = not (translatable and translatable.group(1) == "false")
    if tag == "string":
        forms = {None: body}
    else:
        forms = {}
        for item in ITEM.finditer(body):
            quantity = QUANTITY.search(item.group("attrs"))
            if quantity:
                forms[quantity.group(1)] = item.group("body")
    return Entry(
        name=name,
        kind=tag,
        forms=forms,
        translatable=translatable,
        comment=comment,
        section=section,
        gap=gap,
        order=order,
    )


def _clean_comment(text: str) -> str:
    lines = [line.strip() for line in text.strip().splitlines()]
    return "\n".join(line for line in lines if line)


def _read(path: Path) -> list[Entry]:
    text = Path(path).read_text(encoding="utf-8")
    entries: list[Entry] = []
    last_end = 0
    section = ""
    pending = ""
    saw_comment = False
    header_seen = False
    for token in TOKEN.finditer(text):
        if token.group("comment") is not None:
            comment = _clean_comment(token.group("comment"))
            if not header_seen:
                # The first comment is the file's own header, not an entry's context.
                header_seen = True
            elif comment:
                section = comment
                pending = comment
                saw_comment = True
            last_end = token.end()
            continue
        between = text[last_end : token.start()]
        gap = saw_comment or "\n\n" in between
        entry = _parse_entry(
            token.group("tag"),
            token.group("attrs"),
            token.group("body"),
            order=len(entries),
            section=section,
            comment=pending,
            gap=gap,
        )
        entries.append(entry)
        pending = ""
        saw_comment = False
        last_end = token.end()
    return entries


def read_source(path: Path) -> list[Entry]:
    return _read(Path(path))


def read_target(path: Path) -> list[Entry]:
    return _read(Path(path))


def _attr(text: str) -> str:
    return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _render_entry(entry: Entry, source_forms: list) -> list[str]:
    if entry.kind == "string":
        forms = entry.forms
        if None in forms:
            body = forms[None]
        elif "" in forms:
            body = forms[""]
        else:
            body = ""
        return [f'    <string name="{_attr(entry.name)}">{body}</string>']
    quantities = [q for q in source_forms if q in entry.forms]
    quantities += [q for q in entry.forms if q not in quantities]
    lines = [f'    <plurals name="{_attr(entry.name)}">']
    for quantity in quantities:
        lines.append(f'        <item quantity="{_attr(quantity)}">{entry.forms[quantity]}</item>')
    lines.append("    </plurals>")
    return lines


def render(entries: list[Entry], source_entries: list[Entry], header: str) -> str:
    """The target file: only entries present in `entries`, in source order."""
    by_name = {entry.name: entry for entry in entries}
    source_by_name = {entry.name: entry for entry in source_entries}
    lines = [header.rstrip("\n"), "<resources>"]
    emitted = 0
    for source in source_entries:
        entry = by_name.get(source.name)
        if entry is None:
            continue
        if emitted and (source.gap or source.comment):
            lines.append("")
        lines.extend(_render_entry(entry, list(source.forms)))
        emitted += 1
    for entry in entries:
        if entry.name in source_by_name:
            continue
        if emitted:
            lines.append("")
        lines.append("    <!-- not in the English file; the checker will flag it -->")
        lines.extend(_render_entry(entry, list(entry.forms)))
        emitted += 1
    lines.append("</resources>")
    return "\n".join(lines) + "\n"
