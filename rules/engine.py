"""Language rules loaded from rules/<locale>.toml, applied to one entry."""
from __future__ import annotations

import re
import tomllib
import unicodedata
from pathlib import Path

from . import generic

import i18n

WORD = re.compile(r"^[\wÀ-ÿ ]+$", re.UNICODE)


def fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if unicodedata.category(c) != "Mn")


def _word_regex(find: str, ignore_case: bool = True) -> re.Pattern:
    pattern = re.escape(find)
    if WORD.fullmatch(find):
        pattern = rf"(?<!\w){pattern}(?!\w)"
    return re.compile(pattern, re.IGNORECASE if ignore_case else 0)


class Rules:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = tomllib.loads(self.path.read_text(encoding="utf-8"))

    @property
    def locale(self) -> str:
        return self.data.get("locale", "es")

    @property
    def language(self) -> str:
        return self.data.get("language", self.locale)

    @property
    def register(self) -> str:
        return self.data.get("register", "")

    @property
    def length_factor(self) -> float:
        return float(self.data.get("length_factor", 1.6))

    @property
    def inverted_punctuation(self) -> bool:
        return bool(self.data.get("inverted_punctuation", False))

    @property
    def glossary(self) -> list[dict]:
        return list(self.data.get("glossary", []))

    @property
    def notes(self) -> dict[str, str]:
        return dict(self.data.get("notes", {}))

    def check(self, name: str, kind: str, english: dict, spanish: dict) -> list[dict]:
        issues = generic.check(
            name,
            kind,
            english,
            spanish,
            length_factor=self.length_factor,
            inverted_punctuation=self.inverted_punctuation,
        )
        for quantity, text in spanish.items():
            if not text:
                continue
            form = quantity
            for fix in self.data.get("fixes", []):
                match = _word_regex(fix["find"]).search(text)
                if match:
                    issues.append(
                        generic.issue(
                            "warning",
                            "fix",
                            i18n.t(
                                "{name}: {detail}",
                                name=name,
                                detail=fix.get("note") or ("“" + fix["find"] + "” → “" + fix["replace"] + "”"),
                            ),
                            form,
                            [{"find": match.group(0), "replace": fix["replace"], "ignore_case": True}],
                        )
                    )
            for avoid in self.data.get("avoid", []):
                match = _word_regex(avoid["find"]).search(text)
                if match:
                    fixes = []
                    if avoid.get("replace"):
                        fixes.append({"find": match.group(0), "replace": avoid["replace"], "ignore_case": True})
                    issues.append(
                        generic.issue(
                            "warning",
                            "avoid",
                            i18n.t(
                                "{name}: {detail}",
                                name=name,
                                detail=avoid.get("note") or ("Prefer “" + avoid["replace"] + "” to “" + avoid["find"] + "”."),
                            ),
                            form,
                            fixes,
                        )
                    )
            for formal in self.data.get("formal", []):
                if _word_regex(formal["find"]).search(text):
                    issues.append(
                        generic.issue(
                            "warning",
                            "formal",
                            i18n.t(
                                "{name}: {detail}",
                                name=name,
                                detail=formal.get("note") or ("The register is tú, not " + formal["find"] + "."),
                            ),
                            form,
                        )
                    )
            for term in self.glossary:
                trigger = term.get("trigger")
                if not trigger:
                    continue
                english_text = english.get(quantity)
                if english_text is None and len(english) == 1:
                    english_text = next(iter(english.values()))
                if not english_text or not re.search(trigger, english_text, re.IGNORECASE):
                    continue
                forms = term.get("forms") or [term.get("spanish", "")]
                if not any(fold(form) in fold(text) for form in forms if form):
                    issues.append(
                        generic.issue(
                            "warning",
                            "glossary",
                            i18n.t(
                                "{name}: the glossary uses “{spanish}” for “{english}”.",
                                name=name,
                                spanish=term["spanish"],
                                english=term["english"],
                            ),
                            form,
                        )
                    )
        return _dedupe(issues)

    def public(self) -> dict:
        return {
            "locale": self.locale,
            "language": self.language,
            "register": self.register,
            "notes": self.notes,
            "glossary": [
                {
                    "english": term.get("english", ""),
                    "spanish": term.get("spanish", ""),
                    "forms": list(term.get("forms") or [term.get("spanish", "")]),
                    "note": term.get("note", ""),
                }
                for term in self.glossary
            ],
            "avoid": [
                {"find": term.get("find", ""), "replace": term.get("replace", ""), "note": term.get("note", "")}
                for term in self.data.get("avoid", [])
            ],
            "formal": [
                {"find": term.get("find", ""), "replace": term.get("replace", ""), "note": term.get("note", "")}
                for term in self.data.get("formal", [])
            ],
            "fixes": [
                {"find": term.get("find", ""), "replace": term.get("replace", ""), "note": term.get("note", "")}
                for term in self.data.get("fixes", [])
            ],
        }

    def prompt(self) -> str:
        lines = [
            f"Language: {self.language} ({self.locale}).",
            f"Register: {self.register}." if self.register else "",
        ]
        if self.notes:
            lines.append("Rules:")
            lines.extend(f"- {value}" for value in self.notes.values())
        if self.glossary:
            lines.append("Glossary (use these words):")
            for term in self.glossary:
                extra = [form for form in term.get("forms") or [] if form and form != term.get("spanish", "")]
                also = f" (also: {', '.join(extra)})" if extra else ""
                note = f" ({term['note']})" if term.get("note") else ""
                lines.append(f"- {term.get('english', '')} -> {term.get('spanish', '')}{also}{note}")
        avoid = self.data.get("avoid", [])
        if avoid:
            lines.append("Avoid:")
            for term in avoid:
                replacement = f" -> {term['replace']}" if term.get("replace") else ""
                lines.append(f"- {term.get('find', '')}{replacement}")
        return "\n".join(line for line in lines if line)


def _dedupe(issues: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for item in issues:
        key = (item.get("code"), item.get("form"), item.get("message"))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out
