#!/usr/bin/env python3
"""Self-tests for TranslAIt.  Run: python3 selftest.py

They use the real English file from config.toml and work on copies of the target in
a temporary folder, so the translation file is never touched.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from core import ApiError, Project
from formats import android_xml as ax
from review import openai_compatible
from rules import Rules
from rules import generic

TOOL = Path(__file__).resolve().parent
CONFIG = TOOL / "config.toml"


def _copy_project(root: Path, full_target: bool = False) -> Path:
    pairfree = TOOL.parent / "pairfree-es" / "PairFree"
    source = pairfree / "android/app/src/main/res/values/strings.xml"
    settings = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    configured_target = pairfree / settings.get("project", {}).get(
        "target", "android/app/src/main/res/values-es/strings.xml"
    )
    if not source.exists():
        raise unittest.SkipTest("PairFree's English file is not at the expected path")
    repo = root / "repo"
    (repo / "android/app/src/main/res/values").mkdir(parents=True)
    (repo / "android/app/src/main/res/values-es").mkdir(parents=True)
    (repo / "tools").mkdir()
    shutil.copy2(source, repo / "android/app/src/main/res/values/strings.xml")
    if configured_target.exists():
        if full_target:
            backup = TOOL / "state" / "backup"
            candidates = sorted(backup.glob("*-strings.xml"))
            if not candidates:
                raise unittest.SkipTest("no pre-migration backup to test migration with")
            shutil.copy2(candidates[-1], repo / "android/app/src/main/res/values-es/strings.xml")
        else:
            shutil.copy2(configured_target, repo / "android/app/src/main/res/values-es/strings.xml")
    shutil.copy2(pairfree / "tools/translations.py", repo / "tools/translations.py")
    config = root / "config.toml"
    config.write_text(
        "[project]\n"
        f'repo = "{repo}"\n'
        'target_language = "es"\n'
        "[format]\n"
        'adapter = "android_xml"\n'
        "[paths]\n"
        f'state = "{root / "state"}"\n'
        "[rules]\n"
        f'file = "{TOOL / "rules/es.toml"}"\n'
        "[review]\n"
        "rules_only = true\n",
        encoding="utf-8",
    )
    return config


class AdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.project = Project(_copy_project(Path(cls.tmp.name)))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_source_shape(self):
        self.assertEqual(len(self.project.source_entries), 4668)
        self.assertEqual(len(self.project.queue), 4457)
        self.assertEqual(sum(1 for entry in self.project.source_entries if entry.kind == "plurals"), 7)
        self.assertFalse(self.project.needs_migration())

    def test_round_trip(self):
        entries = self.project.source_entries
        text = ax.render(entries, entries, "<r/>")
        temporary = Path(self.tmp.name) / "roundtrip.xml"
        temporary.write_text(text, encoding="utf-8")
        back = ax.read_source(temporary)
        self.assertEqual([entry.name for entry in entries], [entry.name for entry in back])
        for left, right in zip(entries, back):
            self.assertEqual(left.kind, right.kind)
            self.assertEqual(
                {quantity: ax.display(value) for quantity, value in left.forms.items()},
                {quantity: ax.display(value) for quantity, value in right.forms.items()},
                left.name,
            )

    def test_escapes(self):
        cases = ["It's", 'a "quote"', "line\nnext", "A & B", "100%", "back\\slash"]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(text, ax.display(ax.raw(text)))

    def test_placeholder_tokens_keep_the_file_spelling(self):
        self.assertEqual(["%d", "%1$s"], generic.placeholder_tokens("Found %d, %1$s"))


class RuleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules(TOOL / "rules/es.toml")

    def test_a_good_entry_has_no_errors(self):
        issues = self.rules.check(
            "x", "string",
            {None: "Connect %1$s"},
            {None: "Conecta %1$s"},
        )
        self.assertFalse([issue for issue in issues if issue["level"] == "error"], issues)

    def test_a_lost_placeholder_is_an_error(self):
        issues = self.rules.check("x", "string", {None: "Connect %1$s"}, {None: "Conecta"})
        self.assertTrue([issue for issue in issues if issue["code"] == "placeholders"])

    def test_glossary_prefers_its_word(self):
        issues = self.rules.check("x", "string", {None: "Connect your earbuds"}, {None: "Conecta tus audífonos"})
        self.assertTrue([issue for issue in issues if issue["code"] == "avoid"])

    def test_a_known_misspelling_comes_with_a_fix(self):
        issues = self.rules.check("x", "string", {None: "Bluetooth settings"}, {None: "configuraciónes de Bluetooth"})
        fixes = [fix for issue in issues for fix in issue.get("fixes", [])]
        self.assertTrue(any(fix["replace"] == "configuraciones" for fix in fixes))

    def test_glossary_exposes_plural_forms_and_uses_them_in_prompts(self):
        rules = Rules(TOOL / "rules/es-CL.toml")
        term = next(term for term in rules.public()["glossary"] if term["english"] == "settings")
        self.assertIn("configuración", term["forms"])
        self.assertIn("configuraciones", term["forms"])
        self.assertIn("configuraciones", rules.prompt())
        issues = rules.check("x", "string", {None: "Bluetooth settings"}, {None: "Configuraciones de Bluetooth"})
        self.assertFalse([issue for issue in issues if issue["code"] == "glossary"])

    def test_chilean_technology_terms_are_in_the_glossary(self):
        rules = Rules(TOOL / "rules/es-CL.toml")
        terms = {term["english"]: term for term in rules.public()["glossary"]}
        expected = {
            "speaker": "parlante",
            "screen": "pantalla",
            "file": "archivo",
            "charger": "cargador",
            "laptop": "computador portátil",
            "tablet": "tablet",
            "mouse": "mouse",
            "download": "descargar",
            "upload": "subir",
            "app": "app",
            "Wi-Fi": "wifi",
            "connect": "vincular",
        }
        for english, spanish in expected.items():
            self.assertIn(english, terms)
            self.assertEqual(spanish, terms[english]["spanish"])
        self.assertIn("parlante", rules.prompt())
        self.assertIn("configuraciones", rules.prompt())
        issues = rules.check("x", "string", {None: "Speaker"}, {None: "Parlante"})
        self.assertFalse([issue for issue in issues if issue["code"] == "glossary"])
        issues = rules.check("x", "string", {None: "Speaker"}, {None: "Altavoz"})
        self.assertTrue(any(issue["code"] == "avoid" and any(
            fix["replace"] == "parlante" for fix in issue.get("fixes", [])
        ) for issue in issues))
        issues = rules.check("x", "string", {None: "Export file"}, {None: "Exportar fichero"})
        self.assertTrue(any(issue["code"] == "avoid" for issue in issues))
        connect = terms["connect"]
        self.assertIn("vincula", connect["forms"])
        self.assertIn("vinculación", connect["forms"])
        issues = rules.check("x", "string", {None: "Connect your earbuds"}, {None: "Vincular tus audífonos"})
        self.assertFalse([issue for issue in issues if issue["code"] == "glossary"])
        issues = rules.check("x", "string", {None: "Connect your earbuds"}, {None: "Conectar tus audífonos"})
        self.assertTrue([issue for issue in issues if issue["code"] == "glossary"])

    def test_formal_imperative_is_flagged(self):
        issues = self.rules.check("x", "string", {None: "Choose them"}, {None: "Escoja ellos"})
        self.assertTrue([issue for issue in issues if issue["code"] == "formal"])

    def test_question_mark(self):
        issues = self.rules.check("x", "string", {None: "Delete it?"}, {None: "¿Borrar?"})
        self.assertFalse([issue for issue in issues if issue["code"] == "question-mark"])
        issues = self.rules.check("x", "string", {None: "Delete it?"}, {None: "Borrar?"})
        self.assertTrue([issue for issue in issues if issue["code"] == "question-mark"])


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Project(_copy_project(Path(self.tmp.name)))

    def tearDown(self):
        self.tmp.cleanup()

    def _pending(self):
        for index, entry in enumerate(self.project.queue):
            if self.project._status(entry.name) == "pending":
                return index, entry.name
        raise AssertionError("no pending entry")

    def test_save_undo_redo_keep_skip(self):
        baseline = self.project.progress()["translated"]
        index, name = self._pending()
        self.project.goto(index=index)
        result = self.project.save(name, {"": self.project._display_forms(self.project.source_by_name[name])[None]}, stay=True)
        self.assertTrue(result["ok"], result)
        self.assertIn(name, self.project.target)
        self.assertEqual(self.project.progress()["translated"], baseline + 1)
        result = self.project.undo()
        self.assertTrue(result["ok"])
        self.assertNotIn(name, self.project.target)
        result = self.project.redo()
        self.assertTrue(result["ok"])
        self.assertIn(name, self.project.target)
        # keep removes it from the file and records the decision
        result = self.project.keep(name)
        self.assertTrue(result["ok"])
        self.assertNotIn(name, self.project.target)
        self.assertEqual(self.project._status(name), "kept")
        self.project.undo()
        self.assertIn(name, self.project.target)
        # skip writes nothing; use a different pending entry
        other_index, other_name = self._pending()
        self.assertNotEqual(other_name, name)
        self.project.goto(index=other_index)
        result = self.project.skip(other_name)
        self.assertTrue(result["ok"])
        self.assertEqual(self.project._status(other_name), "skipped")
        self.project.undo()
        self.assertEqual(self.project._status(other_name), "pending")

    def test_reload_picks_up_a_rules_change(self):
        root = Path(self.tmp.name) / "rules-reload"
        rules = root / "es.toml"
        root.mkdir()
        shutil.copy2(TOOL / "rules/es-419.toml", rules)
        config = _copy_project(root / "repo").read_text(encoding="utf-8").replace(
            str(TOOL / "rules/es.toml"), str(rules)
        )
        (root / "config.toml").write_text(config, encoding="utf-8")
        project = Project(root / "config.toml")
        self.assertEqual(project.rules.glossary[0]["spanish"], "audífonos")
        rules.write_text(
            rules.read_text(encoding="utf-8").replace('spanish = "audífonos"', 'spanish = "auriculares"', 1),
            encoding="utf-8",
        )
        project.reload()
        self.assertEqual(project.rules.glossary[0]["spanish"], "auriculares")

    def test_ask_sends_the_entry_and_returns_the_answer(self):
        index, name = self._pending()
        self.project.goto(index=index)
        self.project.settings.update(rules_only=False, endpoint="http://127.0.0.1:9/v1", model="test-model")
        reply = {"content": "Use cambiar here.", "reasoning": "cambiar fits this context."}
        with mock.patch("core.openai_compatible.chat_reply", return_value=reply) as chat:
            result = self.project.ask(name, "Which word?", {"": "prueba"})
        self.assertEqual(result["answer"], "Use cambiar here.")
        self.assertEqual(result["reasoning"], "cambiar fits this context.")
        messages = chat.call_args.args[2]
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[-1]["role"], "user")
        self.assertIn(name, messages[-1]["content"])
        self.assertIn("prueba", messages[-1]["content"])
        self.assertIn("Which word?", messages[-1]["content"])
        self.assertIn("tú", messages[0]["content"])
        self.assertEqual(2048, chat.call_args.kwargs.get("max_tokens"))
        self.assertTrue(chat.call_args.kwargs.get("disable_reasoning"))

    def test_ask_requires_a_model_and_a_question(self):
        _, name = self._pending()
        with self.assertRaises(ApiError):
            self.project.ask(name, "Why this word?")
        self.project.settings["rules_only"] = False
        with self.assertRaises(ApiError):
            self.project.ask(name, "   ")
        with self.assertRaises(ApiError):
            self.project.ask("no_such_entry", "Why?")

    def test_a_bad_placeholder_is_not_written(self):
        _, name = self._pending()
        result = self.project.save(name, {"": "%1$s"})
        self.assertFalse(result["ok"])
        self.assertNotIn(name, self.project.target)
        self.assertTrue(any(issue["code"] == "placeholders" for issue in result["issues"]))

    def test_search_finds_both_languages(self):
        english = self.project.search("earbuds")
        self.assertTrue(english)
        self.assertTrue(any("earbuds" in result["english"].lower() for result in english))
        spanish = self.project.search("audífonos", scope="spanish")
        self.assertTrue(spanish)

    def test_search_status_lists_skipped_in_file_order(self):
        pendings = [source.name for source in self.project.queue if self.project._status(source.name) == "pending"][:2]
        first, second = pendings  # file order by construction
        self.project.skip(second)  # decide the later one first…
        self.project.skip(first)   # …to prove list mode sorts by file position
        results = self.project.search("", status="skipped")
        self.assertEqual([result["name"] for result in results], [first, second])
        self.assertTrue(all(result["status"] == "skipped" for result in results))

    def test_search_status_filters_text_matches(self):
        match = self.project.search("earbuds")[0]
        name = match["name"]
        self.assertEqual(match["status"], "pending")
        self.assertEqual(self.project.search("earbuds", status="skipped"), [])
        self.project.skip(name)
        skipped = self.project.search("earbuds", status="skipped")
        self.assertEqual([result["name"] for result in skipped], [name])
        remaining = self.project.search("earbuds", status="pending")
        self.assertNotIn(name, [result["name"] for result in remaining])

    def test_history_survives_a_restart(self):
        index, name = self._pending()
        self.project.goto(index=index)
        self.project.save(name, {"": "Prueba"}, stay=True)
        again = Project(self.project.config_path)
        self.assertIn(name, again.target)
        self.assertTrue(again.undo()["ok"])
        self.assertNotIn(name, again.target)


class LocateFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Project(_copy_project(Path(self.tmp.name)))

    def tearDown(self):
        self.tmp.cleanup()

    def _locate(self, **overrides):
        from core import locate_files
        args = dict(
            repo_raw=str(self.project.repo),
            ui_language="en",
            target_language="es",
            source_raw=str(self.project.source_path.relative_to(self.project.repo)),
            target_raw=str(self.project.target_path.relative_to(self.project.repo)),
            applied_target_language="es",
        )
        args.update(overrides)
        return locate_files(self.project.config_path, **args)

    def test_locate_reports_every_row_with_status(self):
        files = self._locate()
        self.assertEqual([file["key"] for file in files], ["repo", "source", "target", "rules", "catalog"])
        self.assertTrue(all(file["exists"] for file in files))
        self.assertFalse(any("note" in file for file in files))

    def test_locate_never_raises_for_missing_paths(self):
        files = self._locate(repo_raw="/definitely/not/a/repo")
        by_key = {file["key"]: file for file in files}
        self.assertFalse(by_key["repo"]["exists"])
        self.assertFalse(by_key["source"]["exists"])
        self.assertFalse(by_key["target"]["exists"])
        self.assertIn("note", by_key["target"])  # a missing target is normal, so it gets a note
        self.assertTrue(by_key["rules"]["exists"])  # neither lives under the repo
        self.assertTrue(by_key["catalog"]["exists"])

    def test_locate_finds_the_english_file_inside_the_folder(self):
        files = self._locate(source_raw="wrong/values/strings.xml", target_raw="wrong/values-es/strings.xml")
        by_key = {file["key"]: file for file in files}
        self.assertEqual([file["key"] for file in files], ["repo", "source", "target", "rules", "catalog"])
        self.assertTrue(by_key["source"]["exists"])
        self.assertEqual(by_key["source"]["relative"], "android/app/src/main/res/values/strings.xml")
        self.assertEqual(by_key["target"]["relative"], "android/app/src/main/res/values-es/strings.xml")
        self.assertIn("note", by_key["source"])

    def test_locate_lists_several_english_files(self):
        folder = Path(self.tmp.name) / "several"
        for name in ("a", "b"):
            (folder / name / "values").mkdir(parents=True)
            shutil.copy2(self.project.source_path, folder / name / "values" / "strings.xml")
        files = self._locate(repo_raw=str(folder))
        candidates = [file for file in files if file["key"] == "candidate"]
        self.assertEqual(2, len(candidates))
        self.assertTrue(all("relative" in file and file["exists"] for file in candidates))

    def test_locate_prefers_the_known_source_in_a_parent_folder(self):
        parent = Path(self.tmp.name) / "parent"
        nested = parent / "PairFree"
        for variant in ("dev", "main"):
            (nested / f"android/app/src/{variant}/res/values").mkdir(parents=True)
            shutil.copy2(self.project.source_path, nested / f"android/app/src/{variant}/res/values/strings.xml")
        files = self._locate(
            repo_raw=str(parent),
            source_raw="android/app/src/main/res/values/strings.xml",
            target_raw="android/app/src/main/res/values-es/strings.xml",
        )
        by_key = {file["key"]: file for file in files}
        self.assertEqual(by_key["source"]["relative"], "PairFree/android/app/src/main/res/values/strings.xml")
        self.assertEqual(by_key["target"]["relative"], "PairFree/android/app/src/main/res/values-es/strings.xml")

    def test_locate_says_when_the_folder_has_no_english_file(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        files = self._locate(repo_raw=str(empty))
        by_key = {file["key"]: file for file in files}
        self.assertFalse(by_key["source"]["exists"])
        self.assertIn("note", by_key["source"])
        self.assertFalse(any(file["key"] == "candidate" for file in files))

    def test_locate_finds_a_json_catalog_and_its_target(self):
        folder = Path(self.tmp.name) / "tool"
        (folder / "static/i18n").mkdir(parents=True)
        (folder / "static/i18n/en.json").write_text('{"Save": "Save"}\n', encoding="utf-8")
        files = self._locate(
            repo_raw=str(folder),
            source_raw="android/app/src/main/res/values/strings.xml",
            target_raw="android/app/src/main/res/values-es/strings.xml",
        )
        by_key = {file["key"]: file for file in files}
        self.assertEqual(by_key["source"]["relative"], "static/i18n/en.json")
        self.assertEqual(by_key["target"]["relative"], "static/i18n/es.json")
        self.assertTrue(by_key["source"]["exists"])

    def test_locate_follows_the_target_language_convention(self):
        files = self._locate(target_language="de")
        by_key = {file["key"]: file for file in files}
        self.assertIn("values-de/", by_key["target"]["path"])
        self.assertFalse(by_key["target"]["exists"])
        self.assertFalse(by_key["rules"]["exists"])  # rules/de.toml does not exist


class GlossaryEditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.rules = self.root / "rules/es.toml"
        self.rules.parent.mkdir(parents=True)
        shutil.copy2(TOOL / "rules/es.toml", self.rules)
        repo = self.root / "repo"
        (repo / "static/i18n").mkdir(parents=True)
        (repo / "static/i18n/en.json").write_text('{"Settings": "Settings"}\n', encoding="utf-8")
        self.config = self.root / "config.toml"
        self.config.write_text(
            "[project]\n"
            f'repo = "{repo}"\n'
            'source = "static/i18n/en.json"\n'
            'target = "static/i18n/es.json"\n'
            'target_language = "es"\n'
            "[format]\n"
            'adapter = "auto"\n'
            "[paths]\n"
            f'state = "{self.root / "state"}"\n'
            "[rules]\n"
            f'file = "{self.rules}"\n'
            "[review]\n"
            "rules_only = true\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_upsert_replaces_a_term_and_keeps_the_trigger(self):
        project = Project(self.config)
        before = tomllib.loads(self.rules.read_text(encoding="utf-8"))
        trigger = next(term["trigger"] for term in before["glossary"] if term["english"] == "settings")
        result = project.upsert_glossary(
            {"english": "settings", "spanish": "configuraciones", "forms": ["configuración", "configuraciones"], "note": "What the phone calls it."}
        )
        self.assertTrue(result["replaced"])
        edited = tomllib.loads(self.rules.read_text(encoding="utf-8"))
        term = next(term for term in edited["glossary"] if term["english"] == "settings")
        self.assertEqual("configuraciones", term["spanish"])
        self.assertEqual(trigger, term["trigger"])
        self.assertEqual(before["glossary"].__len__(), edited["glossary"].__len__())
        self.assertEqual(before["avoid"], edited["avoid"])
        self.assertTrue(list((self.root / "state/backup").glob("*-es.toml")))
        self.assertEqual("configuraciones", next(t["spanish"] for t in project.rules.public()["glossary"] if t["english"] == "settings"))
        self.assertFalse((self.root / "repo/static/i18n/es.json").exists())

    def test_upsert_adds_a_new_term(self):
        project = Project(self.config)
        result = project.upsert_glossary({"english": "soundbar", "spanish": "barra de sonido"})
        self.assertFalse(result["replaced"])
        edited = tomllib.loads(self.rules.read_text(encoding="utf-8"))
        term = next(term for term in edited["glossary"] if term["english"] == "soundbar")
        self.assertEqual("barra de sonido", term["spanish"])
        self.assertIn("soundbar", term["trigger"])
        self.assertTrue(any(term["english"] == "soundbar" for term in project.rules.public()["glossary"]))

    def test_upsert_rejects_empty_words(self):
        project = Project(self.config)
        with self.assertRaises(ApiError):
            project.upsert_glossary({"english": "", "spanish": "x"})
        with self.assertRaises(ApiError):
            project.upsert_glossary({"english": "x", "spanish": ""})


class ReviewParseTest(unittest.TestCase):
    def test_glossary_suggestions_are_cleaned_and_capped(self):
        parsed = openai_compatible.parse_review(json.dumps({
            "verdict": "ok",
            "suggestions": {},
            "glossary_suggestions": [
                {"english": " settings ", "spanish": "  configuraciones ", "forms": ["configuración"], "note": "Phone wording."},
                {"english": "", "spanish": "nope"},
                {"english": "firmware", "spanish": "firmware"},
            ],
        }))
        self.assertEqual([
            {"english": "settings", "spanish": "configuraciones", "forms": ["configuración"], "note": "Phone wording."},
            {"english": "firmware", "spanish": "firmware", "forms": [], "note": ""},
        ], parsed["glossary_suggestions"])

    def test_a_glossary_map_is_accepted(self):
        parsed = openai_compatible.parse_review('{"glossary": {"settings": "configuraciones"}}')
        self.assertEqual([{"english": "settings", "spanish": "configuraciones", "forms": [], "note": ""}],
                         parsed["glossary_suggestions"])

    def test_suggestions_as_a_json_string(self):
        parsed = openai_compatible.parse_review(
            '{"verdict":"revise","suggestions":"{\\"\\": \\"Salir\\"}","notes":["Short."]}'
        )
        self.assertEqual(parsed["suggestions"], {"": "Salir"})
        self.assertEqual(parsed["notes"], ["Short."])

    def test_a_bare_suggestion_map(self):
        parsed = openai_compatible.parse_review('{"": "Salir"}')
        self.assertEqual(parsed["suggestions"], {"": "Salir"})

    def test_a_single_suggestion_field(self):
        parsed = openai_compatible.parse_review('{"verdict":"revise","suggestion":"Salir"}')
        self.assertEqual(parsed["suggestions"], {"": "Salir"})

    def test_a_nested_json_value(self):
        parsed = openai_compatible.parse_review(
            '{"verdict":"revise","suggestions":{"":"{\\"\\": \\"Salir\\"}"},"notes":[]}'
        )
        self.assertEqual(parsed["suggestions"], {"": "Salir"})

    def test_a_json_note_becomes_a_suggestion(self):
        parsed = openai_compatible.parse_review(
            '{"verdict":"revise","suggestions":{},"notes":["Use this: {\\"\\": \\"Salir\\"}"]}'
        )
        self.assertEqual(parsed["suggestions"], {"": "Salir"})
        self.assertEqual(parsed["notes"], ["Use this:"])

    def test_a_fenced_answer(self):
        parsed = openai_compatible.parse_review(
            '```json\n{"verdict":"ok","suggestions":{},"notes":["Fine."]}\n```'
        )
        self.assertEqual(parsed["verdict"], "ok")
        self.assertEqual(parsed["notes"], ["Fine."])

    def test_ok_with_no_notes_parses_as_all_good(self):
        parsed = openai_compatible.parse_review('{"verdict":"ok","notes":[]}')
        self.assertEqual(parsed["verdict"], "ok")
        self.assertEqual(parsed["notes"], [])
        self.assertEqual(parsed["suggestions"], {})

    def test_prose_is_kept_unchanged(self):
        parsed = openai_compatible.parse_review("The translation looks fine.")
        self.assertEqual(parsed["suggestions"], {})
        self.assertEqual(parsed["notes"], ["The translation looks fine."])

    def test_normalize_review_accepts_a_translations_key(self):
        value = openai_compatible.normalize_review({"translations": {"one": "Uno", "other": "Otros"}})
        self.assertEqual(value["suggestions"], {"one": "Uno", "other": "Otros"})


    def test_review_all_changes_parse_aliases_and_fences(self):
        parsed = openai_compatible.parse_review_changes(
            '```json\n{"changes":[{"entry":"home_title","form":null,"type":"spelling","old":"Configuacion",'
            '"new":"Configuración","note":"Missing accent."}]}\n```'
        )
        self.assertEqual([
            {
                "entry": "home_title",
                "form": "",
                "find": "Configuacion",
                "replace": "Configuración",
                "kind": "spelling",
                "reason": "Missing accent.",
            }
        ], parsed)

    def test_review_all_accepts_a_bare_list_and_empty_changes(self):
        self.assertEqual(
            [{"entry": "a", "form": "", "find": "x", "replace": "y", "kind": "other", "reason": ""}],
            openai_compatible.parse_review_changes('[{"entry":"a","find":"x","replace":"y"}]'),
        )
        self.assertEqual([], openai_compatible.parse_review_changes('{"changes":[]}'))
        self.assertIsNone(openai_compatible.parse_review_changes("No JSON here."))


class ChatClientTest(unittest.TestCase):
    def test_chat_passes_max_tokens_and_returns_content(self):
        payload = {"choices": [{"message": {"role": "assistant", "content": "Claro."}}]}
        with mock.patch("review.openai_compatible._request", return_value=payload) as request:
            answer = openai_compatible.chat(
                "http://127.0.0.1:1234", "m", [{"role": "user", "content": "hi"}], max_tokens=2048
            )
        self.assertEqual("Claro.", answer)
        self.assertEqual(2048, request.call_args.kwargs["body"]["max_tokens"])
        self.assertNotIn("reasoning_effort", request.call_args.kwargs["body"])

    def test_chat_reply_can_disable_reasoning(self):
        payload = {"choices": [{"message": {"role": "assistant", "content": "Claro."}}]}
        with mock.patch("review.openai_compatible._request", return_value=payload) as request:
            reply = openai_compatible.chat_reply(
                "http://127.0.0.1:1234", "m", [{"role": "user", "content": "hi"}], disable_reasoning=True
            )
        self.assertEqual({"content": "Claro.", "reasoning": ""}, reply)
        self.assertEqual("none", request.call_args.kwargs["body"]["reasoning_effort"])

    def test_chat_reply_keeps_reasoning_separate(self):
        payload = {"choices": [{"message": {"role": "assistant", "content": "Claro.", "reasoning_content": "First, think."}}]}
        with mock.patch("review.openai_compatible._request", return_value=payload):
            reply = openai_compatible.chat_reply("http://127.0.0.1:1234", "m", [{"role": "user", "content": "hi"}])
        self.assertEqual({"content": "Claro.", "reasoning": "First, think."}, reply)

    def test_chat_reply_splits_inline_think_blocks(self):
        payload = {"choices": [{"message": {"role": "assistant", "content": "<think>Because A.</think>Claro."}}]}
        with mock.patch("review.openai_compatible._request", return_value=payload):
            reply = openai_compatible.chat_reply("http://127.0.0.1:1234", "m", [{"role": "user", "content": "hi"}])
        self.assertEqual({"content": "Claro.", "reasoning": "Because A."}, reply)

    def test_chat_falls_back_to_reasoning_when_content_is_empty(self):
        payload = {"choices": [{"message": {"role": "assistant", "content": "", "reasoning_content": "Shorter: …"}}]}
        with mock.patch("review.openai_compatible._request", return_value=payload):
            answer = openai_compatible.chat("http://127.0.0.1:1234", "m", [{"role": "user", "content": "hi"}])
        self.assertEqual("Shorter: …", answer)


class ReviewAITest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Project(_copy_project(Path(self.tmp.name)))

    def tearDown(self):
        self.tmp.cleanup()

    def test_review_ai_normalizes_a_string_suggestions_field(self):
        for index, entry in enumerate(self.project.queue):
            if self.project._status(entry.name) == "pending":
                name = entry.name
                break
        else:
            raise AssertionError("no pending entry")
        self.project.goto(index=index)
        self.project.settings.update(rules_only=False, endpoint="http://127.0.0.1:9/v1", model="test-model")
        with mock.patch(
            "core.openai_compatible.chat",
            return_value='{"verdict":"revise","suggestions":"{\\"\\": \\"Salir\\"}","notes":[]}',
        ):
            result = self.project.review_ai(name)
        self.assertEqual(result["suggestions"], {"": "Salir"})
        self.assertTrue(result["raw"].startswith("{"))

    def _pending_of_kind(self, kind: str):
        for index, entry in enumerate(self.project.queue):
            if entry.kind == kind and self.project._status(entry.name) == "pending":
                return index, entry.name
        raise AssertionError(f"no pending {kind} entry")

    def test_translate_entry_drafts_a_singular_translation(self):
        index, name = self._pending_of_kind("string")
        self.project.goto(index=index)
        self.project.settings.update(rules_only=False, endpoint="http://127.0.0.1:9/v1", model="test-model")
        with mock.patch(
            "core.openai_compatible.chat",
            return_value='{"translations":{"":"Salir"}}',
        ):
            result = self.project.translate_entry(name)
        self.assertEqual(result["forms"], {"": "Salir"})

    def test_translate_entry_drafts_plural_forms(self):
        index, name = self._pending_of_kind("plurals")
        self.project.goto(index=index)
        self.project.settings.update(rules_only=False, endpoint="http://127.0.0.1:9/v1", model="test-model")
        with mock.patch(
            "core.openai_compatible.chat",
            return_value='{"translations":{"one":"Un elemento","other":"Otros elementos"}}',
        ):
            result = self.project.translate_entry(name)
        quantities = {form["quantity"] for form in self.project.entry_payload()["forms"]}
        self.assertTrue(quantities <= set(result["forms"]), f"missing drafts for {quantities - set(result['forms'])}")

    def test_translate_entry_changes_nothing(self):
        index, name = self._pending_of_kind("string")
        self.project.goto(index=index)
        self.project.settings.update(rules_only=False, endpoint="http://127.0.0.1:9/v1", model="test-model")
        history_before = len(self.project.history)
        target_before = dict(self.project.target)
        with mock.patch(
            "core.openai_compatible.chat",
            return_value='{"translations":{"":"Salir"}}',
        ):
            self.project.translate_entry(name)
        self.assertEqual(len(self.project.history), history_before)
        self.assertEqual(dict(self.project.target), target_before)

    def test_translate_entry_is_blocked_by_rules_only(self):
        _, name = self._pending_of_kind("string")
        with self.assertRaises(ApiError):
            self.project.translate_entry(name)

    def test_ai_prefill_defaults_to_off_and_round_trips(self):
        self.assertFalse(self.project.settings_public()["ai_prefill"])
        updated = self.project.update_settings({"ai_prefill": True})
        self.assertTrue(updated["ai_prefill"])
        reloaded = Project(self.project.config_path)
        self.assertTrue(reloaded.settings_public()["ai_prefill"])

    def test_reasoning_is_off_by_default_and_round_trips(self):
        self.assertTrue(self.project.settings_public()["disable_reasoning"])
        updated = self.project.update_settings({"disable_reasoning": False})
        self.assertFalse(updated["disable_reasoning"])
        reloaded = Project(self.project.config_path)
        self.assertFalse(reloaded.settings_public()["disable_reasoning"])

    def test_saved_endpoints_keep_their_own_settings_and_keys(self):
        initial = self.project.settings_public()
        self.assertEqual(1, len(initial["providers"]))
        first = initial["providers"][0]
        saved = self.project.update_settings({
            "providers": [
                {
                    "id": first["id"],
                    "name": "Local A",
                    "endpoint": "http://localhost:1234/v1",
                    "model": "model-a",
                    "temperature": 0.3,
                    "timeout": 90,
                    "api_key": "secret-a",
                },
                {
                    "id": "second",
                    "name": "Local B",
                    "endpoint": "http://localhost:11434/v1",
                    "model": "model-b",
                    "temperature": 0.7,
                    "timeout": 240,
                    "api_key": "secret-b",
                },
            ],
            "provider": "second",
        })
        self.assertEqual("second", saved["provider"])
        self.assertEqual("http://localhost:11434/v1", saved["endpoint"])
        self.assertEqual("model-b", saved["model"])
        self.assertEqual(0.7, saved["temperature"])
        self.assertEqual(240, saved["timeout"])
        self.assertTrue(saved["has_api_key"])
        self.assertEqual(2, len(saved["providers"]))
        self.assertNotIn("secret-a", json.dumps(saved))
        self.assertNotIn("secret-b", json.dumps(saved))
        self.assertNotIn('"api_key":', json.dumps(saved["providers"]))

        switched = self.project.update_settings({"provider": first["id"]})
        self.assertEqual("http://localhost:1234/v1", switched["endpoint"])
        self.assertEqual("model-a", switched["model"])
        self.assertEqual(0.3, switched["temperature"])
        self.assertEqual(90, switched["timeout"])
        self.assertEqual("secret-a", self.project.settings["api_key"])

        # Editing one provider without sending its key keeps the stored key.
        renamed = self.project.update_settings({"providers": [
            {
                "id": first["id"],
                "name": "Renamed",
                "endpoint": "http://localhost:1234/v1",
                "model": "model-a2",
                "temperature": 0.3,
                "timeout": 90,
            },
            {
                "id": "second",
                "name": "Local B",
                "endpoint": "http://localhost:11434/v1",
                "model": "model-b",
                "temperature": 0.7,
                "timeout": 240,
                "clear_api_key": True,
            },
        ]})
        self.assertEqual("model-a2", renamed["model"])
        providers = {provider["id"]: provider for provider in renamed["providers"]}
        self.assertTrue(providers[first["id"]]["has_api_key"])
        self.assertEqual("Renamed", providers[first["id"]]["name"])
        self.assertFalse(providers["second"]["has_api_key"])
        self.assertEqual("secret-a", self.project.settings["api_key"])

        reloaded = Project(self.project.config_path)
        self.assertEqual("Renamed", reloaded.settings_public()["providers"][0]["name"])
        self.assertEqual("model-a2", reloaded.settings_public()["model"])
        self.assertEqual("secret-a", reloaded.settings["api_key"])
        self.assertEqual("", next(p["api_key"] for p in reloaded.settings["providers"] if p["id"] == "second"))

    def test_model_list_uses_the_selected_saved_endpoint_key(self):
        self.project.update_settings({"providers": [
            {
                "id": "a",
                "name": "A",
                "endpoint": "http://localhost:1111/v1",
                "model": "a",
                "api_key": "key-a",
            },
            {
                "id": "b",
                "name": "B",
                "endpoint": "http://localhost:2222/v1",
                "model": "b",
                "api_key": "key-b",
            },
        ], "provider": "a"})
        with mock.patch("core.openai_compatible.list_models", return_value=["m1"]) as listing:
            self.project.list_models("http://localhost:2222/v1", None, "b")
            self.assertEqual("http://localhost:2222/v1", listing.call_args.args[0])
            self.assertEqual("key-b", listing.call_args.args[1])
            self.project.test_connection({"endpoint": "http://localhost:3333/v1", "provider": "new-unsaved"})
            self.assertEqual("http://localhost:3333/v1", listing.call_args.args[0])
            self.assertEqual("", listing.call_args.args[1])


class ReviewAllTest(unittest.TestCase):
    ENTRY = "sound_link_title"
    ORIGINAL = "Este celular no reproduce el sonido por estos audífonos"
    FIRST = {
        "entry": ENTRY,
        "form": "",
        "kind": "wording",
        "find": "no reproduce el sonido",
        "replace": "no emite el sonido",
        "reason": "More natural wording.",
    }
    SECOND = {
        "entry": ENTRY,
        "form": "",
        "kind": "consistency",
        "find": "estos audífonos",
        "replace": "estos auriculares",
        "reason": "Use the glossary term.",
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Project(_copy_project(Path(self.tmp.name)))
        self.project.settings.update(rules_only=False, endpoint="http://127.0.0.1:9/v1", model="test-model")
        target = self.project.target.get(self.ENTRY)
        if target is None:
            raise unittest.SkipTest("the target file does not include the test entry")
        saved = self.project.save(self.ENTRY, {"": self.ORIGINAL}, stay=True)
        self.assertTrue(saved["ok"], saved)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, answer_for):
        with mock.patch("core.openai_compatible.chat", side_effect=answer_for):
            self.project.start_review_all()
            thread = self.project._review_all_thread
            if thread is not None:
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())
        snapshot = self.project.review_all_status()
        return snapshot, snapshot

    def _answer(self, changes):
        def answer(endpoint, model, messages, **kwargs):
            user = messages[-1]["content"]
            if f'"entry": "{self.ENTRY}"' in user:
                return json.dumps({"changes": changes}, ensure_ascii=False)
            return '{"changes":[]}'
        return answer

    def _two_changes(self):
        _, snapshot = self._run(self._answer([self.FIRST, self.SECOND]))
        self.assertEqual("done", snapshot["status"], snapshot)
        self.assertEqual(2, snapshot["change_count"])
        self.assertEqual(1, len(snapshot["groups"]))
        group = snapshot["groups"][0]
        self.assertEqual(self.ENTRY, group["name"])
        self.assertEqual(self.ORIGINAL, group["spanish"][""])
        self.assertEqual({"wording", "consistency"}, {change["kind"] for change in group["changes"]})
        return group["changes"]

    def test_each_change_in_a_sentence_can_be_accepted_separately(self):
        changes = self._two_changes()
        first = next(change for change in changes if change["kind"] == "wording")
        second = next(change for change in changes if change["kind"] == "consistency")
        result = self.project.apply_review_changes([first])
        self.assertTrue(result["ok"])
        self.assertEqual(1, len(result["applied"]))
        self.assertEqual([], result["rejected"])
        self.assertEqual(
            "Este celular no emite el sonido por estos audífonos",
            self.project._display_forms(self.project.target[self.ENTRY])[None],
        )
        remaining = self.project.review_all_status()
        self.assertEqual(1, remaining["change_count"])
        self.assertEqual(second["id"], remaining["groups"][0]["changes"][0]["id"])

        result = self.project.apply_review_changes([second])
        self.assertEqual(1, len(result["applied"]))
        self.assertEqual(
            "Este celular no emite el sonido por estos auriculares",
            self.project._display_forms(self.project.target[self.ENTRY])[None],
        )
        self.assertEqual(0, self.project.review_all_status()["change_count"])
        self.project.undo()
        self.assertEqual(
            "Este celular no emite el sonido por estos audífonos",
            self.project._display_forms(self.project.target[self.ENTRY])[None],
        )

    def test_two_changes_can_be_accepted_together(self):
        changes = self._two_changes()
        result = self.project.apply_review_changes(changes)
        self.assertEqual(2, len(result["applied"]))
        self.assertEqual([], result["rejected"])
        self.assertEqual(
            "Este celular no emite el sonido por estos auriculares",
            self.project._display_forms(self.project.target[self.ENTRY])[None],
        )
        self.assertEqual(1, len([item for item in self.project.history if item.get("kind") == "review"]))

    def test_stale_or_ambiguous_changes_are_rejected_with_a_reason(self):
        changes = self._two_changes()
        first = next(change for change in changes if change["kind"] == "wording")
        self.project.apply_review_changes([first])
        result = self.project.apply_review_changes([first])
        self.assertEqual([], result["applied"])
        self.assertEqual(1, len(result["rejected"]))
        self.assertIn("no longer", result["rejected"][0]["error"].casefold())

        result = self.project.apply_review_changes([
            {
                "id": "dup",
                "name": self.ENTRY,
                "form": "",
                "find": "el",
                "replace": "la",
            }
        ])
        self.assertEqual([], result["applied"])
        self.assertEqual(1, len(result["rejected"]))

    def test_changes_can_be_hidden_and_unhidden(self):
        changes = self._two_changes()
        first = next(change for change in changes if change["kind"] == "wording")
        second = next(change for change in changes if change["kind"] == "consistency")
        snapshot = self.project.set_review_change_hidden(first["id"], True)
        self.assertEqual(1, snapshot["hidden_count"])
        by_id = {
            change["id"]: change
            for group in snapshot["groups"]
            for change in group["changes"]
        }
        self.assertTrue(by_id[first["id"]]["hidden"])
        self.assertFalse(by_id[second["id"]]["hidden"])
        # A hidden change is refused if a client tries to apply it anyway.
        result = self.project.apply_review_changes([first])
        self.assertEqual([], result["applied"])
        self.assertEqual(1, len(result["rejected"]))
        self.assertIn("hidden", result["rejected"][0]["error"].casefold())
        # The visible change still applies and the hidden one stays hidden.
        result = self.project.apply_review_changes([second])
        self.assertEqual([], result["rejected"])
        self.assertEqual(1, len(result["applied"]))
        snapshot = self.project.review_all_status()
        self.assertEqual(1, snapshot["change_count"])
        self.assertEqual(1, snapshot["hidden_count"])
        self.project.undo()
        snapshot = self.project.review_all_status()
        self.assertEqual(1, snapshot["change_count"])
        self.assertEqual(1, snapshot["hidden_count"])

    def test_unhiding_restores_a_change_and_unknown_ids_fail(self):
        changes = self._two_changes()
        change = changes[0]
        self.project.set_review_change_hidden(change["id"], True)
        snapshot = self.project.set_review_change_hidden(change["id"], False)
        self.assertEqual(0, snapshot["hidden_count"])
        self.assertFalse(snapshot["groups"][0]["changes"][0]["hidden"])
        with self.assertRaises(ApiError):
            self.project.set_review_change_hidden("missing-id", True)

    def test_unsafe_changes_are_filtered_before_review_results(self):
        _, snapshot = self._run(self._answer([
            {
                "entry": self.ENTRY,
                "form": "",
                "kind": "spelling",
                "find": "celular",
                "replace": "celular %1$s",
                "reason": "Bad placeholder.",
            },
            {
                "entry": self.ENTRY,
                "form": "",
                "kind": "spelling",
                "find": "missing text",
                "replace": "other",
                "reason": "Not in sentence.",
            },
            {
                "entry": "no_such_entry",
                "form": "",
                "kind": "spelling",
                "find": "a",
                "replace": "b",
                "reason": "Unknown.",
            },
            self.FIRST,
        ]))
        self.assertEqual("done", snapshot["status"])
        self.assertEqual(1, snapshot["change_count"])
        self.assertTrue(snapshot["warnings"])
        self.assertIn("placeholder", " ".join(snapshot["warnings"]).casefold())

    def test_typo_detail_names_the_extra_missing_or_changed_letter(self):
        detail = self.project._change_detail
        self.assertEqual("Extra 'n' in 'Dentenlo'.", detail("Dentenlo", "Detenlo"))
        self.assertEqual("Missing 'n' in 'Detenlo'.", detail("Detenlo", "Dentenlo"))
        self.assertEqual("Extra 'c' in 'configuracción'.", detail("configuracción", "configuración"))
        self.assertEqual(
            "Missing accent: change 'o' to 'ó' in 'Configuracion'.",
            detail("Configuracion", "Configuración"),
        )
        self.assertEqual(
            "Extra 'n' in 'Dentenlo'.",
            detail(
                "Esta computador está reproduciendo sonido. Dentenlo antes de empezar la prueba.",
                "Esta computador está reproduciendo sonido. Detenlo antes de empezar la prueba.",
            ),
        )
        self.assertEqual("Remove the extra 'el'.", detail("el el", "el"))
        self.assertEqual("Remove the extra space in 'no se'.", detail("no  se", "no se"))
        self.assertEqual("", detail("no reproduce el sonido", "no emite el sonido"))

    def test_review_results_include_the_typo_detail(self):
        _, snapshot = self._run(self._answer([
            {
                "entry": self.ENTRY,
                "form": "",
                "kind": "spelling",
                "find": "reproduce",
                "replace": "reproduse",
                "reason": "Spelling error; 'reproduce' is correct.",
            }
        ]))
        change = snapshot["groups"][0]["changes"][0]
        self.assertEqual("Change 'c' to 's' in 'reproduce'.", change["detail"])
        self.assertEqual("Spelling error; 'reproduce' is correct.", change["reason"])

    def test_malformed_batch_answer_warns_and_continues(self):
        _, snapshot = self._run(lambda *args, **kwargs: "not json at all")
        self.assertEqual("done", snapshot["status"])
        self.assertEqual(0, snapshot["change_count"])
        self.assertTrue(snapshot["warnings"])

    def test_rules_only_blocks_the_bulk_review(self):
        self.project.settings.update(rules_only=True)
        with self.assertRaises(ApiError):
            self.project.start_review_all()

    def test_stopping_a_running_review_keeps_finished_batches(self):
        started = __import__("threading").Event()
        original_chat = openai_compatible.chat

        def slow_chat(*args, **kwargs):
            started.set()
            __import__("time").sleep(0.3)
            return '{"changes":[]}'

        with mock.patch("core.openai_compatible.chat", side_effect=slow_chat):
            self.project.start_review_all()
            self.assertTrue(started.wait(3))
            cancelled = self.project.cancel_review_all()
            self.assertEqual("cancelled", cancelled["status"])
            self.project._review_all_thread.join(timeout=5)
            self.assertFalse(self.project._review_all_thread.is_alive())
        self.assertEqual("cancelled", self.project.review_all_status()["status"])
        self.assertIsNotNone(original_chat)


class PickFolderTest(unittest.TestCase):
    def test_pick_folder_uses_the_first_available_helper(self):
        from app import pick_folder

        with mock.patch("app.shutil.which", return_value="/usr/bin/zenity"), \
             mock.patch("app.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="/some/repo\n", stderr="")
            result = pick_folder()
        self.assertEqual(result, {"ok": True, "path": "/some/repo"})

    def test_pick_folder_cancel_is_silent(self):
        from app import pick_folder

        with mock.patch("app.shutil.which", return_value="/usr/bin/zenity"), \
             mock.patch("app.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=1, stdout="", stderr="cancelled")
            result = pick_folder()
        self.assertFalse(result["ok"])
        self.assertIsNone(result["path"])
        self.assertNotIn("error", result)

    def test_pick_folder_reports_when_no_picker_exists(self):
        from app import pick_folder

        with mock.patch("app.shutil.which", return_value=None), \
             mock.patch("app.subprocess.run", side_effect=OSError("no")):
            result = pick_folder()
        self.assertFalse(result["ok"])
        self.assertIsNone(result["path"])
        self.assertTrue(result.get("error"))


class I18nTest(unittest.TestCase):
    def test_catalog_is_in_sync_with_the_code(self):
        sys.path.insert(0, str(TOOL / "tools"))
        import extract_ui_strings

        self.assertEqual(extract_ui_strings.used_keys(), set(json.loads((TOOL / "static/i18n/en.json").read_text(encoding="utf-8"))))

    def test_placeholders_are_filled_and_missing_keys_fall_back(self):
        import i18n

        saved = dict(i18n._strings)
        try:
            i18n.load("en")
            self.assertEqual(i18n.t("Saved {name}.", name="app_name"), "Saved app_name.")
            self.assertEqual(i18n.t("A string that is not in the catalog."), "A string that is not in the catalog.")
        finally:
            i18n._strings = saved


class MigrationTest(unittest.TestCase):
    def test_full_copy_becomes_sparse_with_a_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Project(_copy_project(Path(folder)))
            source_text = project.source_path.read_text(encoding="utf-8")
            translated = source_text.replace(
                '<string name="app_language">Language: %1$s</string>',
                '<string name="app_language">Idioma: %1$s</string>',
                1,
            )
            self.assertNotEqual(source_text, translated)
            project.target_path.write_text(translated, encoding="utf-8")
            project.reload()
            self.assertTrue(project.needs_migration())
            report = project.migrate()
            self.assertEqual(report["kept_count"], 1)
            self.assertEqual(len(project.target), 1)
            self.assertEqual(project.progress()["translated"], 1)
            self.assertEqual([], project.file_problems)
            self.assertTrue(Path(report["backup"]).exists())
            self.assertTrue(Path(report["backup"]).with_suffix(Path(report["backup"]).suffix + ".sha256").exists())


class ConfigEditTest(unittest.TestCase):
    def test_set_toml_value_keeps_comments_and_order(self):
        import configedit

        text = "[project]\n# a comment\nrepo = \"/old\"\nother = 1\n\n[ui]\nlanguage = \"en\"\n"
        updated = configedit.set_toml_value(text, "project", "repo", "/new")
        self.assertIn("# a comment", updated)
        self.assertIn('repo = "/new"', updated)
        self.assertNotIn("/old", updated)
        self.assertEqual(updated.count("[ui]"), 1)

    def test_set_toml_value_adds_missing_key_and_section(self):
        import configedit

        text = "[project]\nrepo = \"/x\"\n"
        updated = configedit.set_toml_value(text, "project", "source", "a/b.xml")
        self.assertIn('source = "a/b.xml"', updated)
        updated = configedit.set_toml_value(updated, "extra", "key", 2)
        self.assertIn("[extra]", updated)
        self.assertIn("key = 2", updated)
        updated = configedit.set_toml_value(updated, "project", "exclude_prefixes", ["vendor_", "debug_"])
        self.assertEqual(["vendor_", "debug_"], tomllib.loads(updated)["project"]["exclude_prefixes"])

    def test_gui_config_edits_for_entries_format_header_language_and_font(self):
        from core import apply_project_config

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            repo = root / "repo"
            (repo / "static/i18n").mkdir(parents=True)
            en = repo / "static/i18n/en.json"
            en.write_text(json.dumps({
                "Save": "Save",
                "vendor_boost": "Boost",
                "other_note": "Note",
            }, indent=2) + "\n", encoding="utf-8")
            config_path = root / "config.toml"
            config_path.write_text(
                "[project]\n"
                f'repo = "{repo}"\n'
                'source = "static/i18n/en.json"\n'
                'target = "static/i18n/es.json"\n'
                'target_language = "es"\n'
                "[format]\n"
                'adapter = "auto"\n'
                "[paths]\n"
                f'state = "{root / "state"}"\n'
                "[rules]\n"
                f'file = "{TOOL / "rules/es.toml"}"\n',
                encoding="utf-8",
            )
            project = Project(config_path)
            self.assertEqual(["Save", "other_note"], [entry.name for entry in project.queue])

            project.state["status"]["Save"] = "kept"
            project.state["current"] = project._index_of("other_note")
            project.history.append({"name": "Save", "action": "keep"})
            project._save_state()
            project._save_history()

            included, archived = apply_project_config(config_path, {"include_vendor": True}, project)
            self.assertFalse(archived)
            self.assertEqual(["Save", "vendor_boost", "other_note"], [entry.name for entry in included.queue])
            self.assertEqual("kept", included.state["status"].get("Save"))
            self.assertEqual("other_note", included.queue[included.current_index()].name)

            filtered, archived = apply_project_config(
                config_path,
                {"include_vendor": False, "exclude_prefixes": ["other_"]},
                included,
            )
            self.assertFalse(archived)
            self.assertEqual(["Save", "vendor_boost"], [entry.name for entry in filtered.queue])
            self.assertEqual(["other_"], filtered.config["project"]["exclude_prefixes"])
            self.assertEqual("kept", filtered.state["status"].get("Save"))

            header = "<!-- custom\n  header -->"
            changed, archived = apply_project_config(
                config_path,
                {
                    "header": header,
                    "adapter": "json_catalog",
                    "source_language": "fr",
                    "font_size": 18,
                },
                filtered,
            )
            self.assertFalse(archived)
            self.assertEqual(header, changed.header)
            self.assertEqual("json_catalog", changed.config["format"]["adapter"])
            self.assertEqual("fr", changed.source_language)
            self.assertEqual("fr", changed.config["project"]["source_language"])
            self.assertEqual(18, changed.config["ui"]["font_size"])
            self.assertEqual("kept", changed.state["status"].get("Save"))
            options = changed.config_options()
            self.assertEqual(header, options["header"])
            self.assertEqual("json_catalog", options["adapter"])
            self.assertEqual("fr", options["source_language"])
            self.assertEqual(18, options["font_size"])
            self.assertEqual(["other_"], options["exclude_prefixes"])
            self.assertFalse(options["include_vendor"])

            with self.assertRaises(ApiError):
                apply_project_config(config_path, {"adapter": "does_not_exist"}, changed)
            with self.assertRaises(ApiError):
                apply_project_config(config_path, {"font_size": 30}, changed)
            with self.assertRaises(ApiError):
                apply_project_config(config_path, {"source_language": ""}, changed)
            self.assertEqual("json_catalog", Project(config_path).config["format"]["adapter"])

    def test_locate_files_uses_the_staged_source_language(self):
        from core import locate_files

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            repo = root / "repo"
            (repo / "static/i18n").mkdir(parents=True)
            (repo / "static/i18n/en.json").write_text('{"Save": "Save"}\n', encoding="utf-8")
            (repo / "static/i18n/fr.json").write_text('{"Save": "Enregistrer"}\n', encoding="utf-8")
            config_path = root / "config.toml"
            config_path.write_text("[project]\nrepo = \".\"\n", encoding="utf-8")
            files = locate_files(
                config_path,
                str(repo),
                "en",
                "es",
                "static/i18n/missing.json",
                "static/i18n/es.json",
                "es",
                source_language="fr",
            )
            by_key = {item["key"]: item for item in files}
            self.assertEqual("static/i18n/fr.json", by_key["source"]["relative"])
            self.assertEqual("static/i18n/es.json", by_key["target"]["relative"])

    def test_switching_projects_keeps_each_ones_decisions(self):
        from core import apply_project_config

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config_path = _copy_project(root)
            project = Project(config_path)
            # A decision that only makes sense for the first file.
            name = next(entry.name for entry in project.queue if entry.name not in project.target)
            project.state["status"][name] = "kept"
            project.history.append({"name": name, "action": "keep"})
            project._save_history()

            other = root / "other-repo"
            (other / "android/app/src/main/res/values").mkdir(parents=True)
            (other / "tools").mkdir()
            shutil.copy2(project.source_path, other / "android/app/src/main/res/values/strings.xml")
            shutil.copy2(TOOL.parent / "pairfree-es" / "PairFree" / "tools/translations.py", other / "tools" / "translations.py")

            new_project, archived = apply_project_config(
                config_path,
                {"repo": str(other), "source": "android/app/src/main/res/values/strings.xml",
                 "target": "android/app/src/main/res/values-es/strings.xml"},
                project,
            )
            self.assertFalse(archived)
            self.assertEqual(str(new_project.repo), str(other))
            self.assertEqual([], new_project.history)
            self.assertEqual({}, new_project.state.get("status"))
            snapshots = list((root / "state" / "projects").glob("*/state.json"))
            self.assertEqual(1, len(snapshots))
            text = config_path.read_text(encoding="utf-8")
            self.assertIn(str(other), text)

            back, archived_back = apply_project_config(
                config_path,
                {"repo": str(project.repo), "source": "android/app/src/main/res/values/strings.xml",
                 "target": "android/app/src/main/res/values-es/strings.xml"},
                new_project,
            )
            self.assertFalse(archived_back)
            self.assertEqual("kept", back.state["status"].get(name))
            self.assertEqual([{"name": name, "action": "keep"}], back.history)
            self.assertNotIn(name, back.target)

    def test_localization_switches_the_rules_file(self):
        from core import apply_project_config
        import configedit

        self.assertIn("es", configedit.available_target_languages())
        self.assertNotIn("es-419", configedit.available_target_languages())
        labels = {option["code"]: option["label"] for option in configedit.localization_options()}
        self.assertEqual(labels["es"], "Spanish")
        self.assertEqual(labels["es-419"], "Latin American Spanish")
        self.assertEqual(labels["es-CL"], "Chilean Spanish")

        with tempfile.TemporaryDirectory() as folder:
            config_path = _copy_project(Path(folder))
            project = Project(config_path)
            self.assertEqual(project.rules.locale, "es")
            switched, _ = apply_project_config(config_path, {"localization": "es-419"}, project)
            self.assertEqual(switched.rules.locale, "es-419")
            self.assertEqual(switched.rules.glossary[0]["spanish"], "audífonos")
            self.assertEqual(switched.target_path, project.target_path)
            self.assertEqual(switched.target_language, "es")
            options = switched.config_options()
            self.assertEqual(options["localization"], "es-419")
            self.assertIn("es-419", {option["code"] for option in options["localizations"]})
            with self.assertRaises(ApiError):
                apply_project_config(config_path, {"localization": "nope"}, switched)

    def test_translation_help_localization_shows_another_file(self):
        from core import apply_project_config

        with tempfile.TemporaryDirectory() as folder:
            config_path = _copy_project(Path(folder))
            project = Project(config_path)
            help_dir = project.repo / "android/app/src/main/res/values-es-rCO"
            help_dir.mkdir(parents=True)
            (help_dir / "strings.xml").write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<resources>\n'
                '    <string name="app_language">Idioma: %1$s</string>\n'
                '</resources>\n',
                encoding="utf-8",
            )
            project = Project(config_path)
            options = project.config_options()
            self.assertEqual("", options["help_localization"])
            help_codes = [option["code"] for option in options["help_localizations"]]
            self.assertIn("es-CO", help_codes)
            self.assertNotIn("es", help_codes)

            selected, archived = apply_project_config(config_path, {"help_localization": "es-CO"}, project)
            self.assertFalse(archived)
            self.assertEqual("es-CO", selected.config["project"]["help_localization"])
            self.assertEqual("es-CO", selected.help_code)
            self.assertEqual("es-CO", selected.config_options()["help_localization"])
            self.assertIn("values-es-rCO", str(selected.help_path))

            selected.goto(name="app_language")
            payload = selected.entry_payload()
            self.assertEqual(
                {"code": "es-CO", "label": "", "found": True, "forms": {"": "Idioma: %1$s"}},
                payload["help"],
            )
            selected.goto(name="app_language_title")
            missing = selected.entry_payload()["help"]
            self.assertFalse(missing["found"])
            self.assertEqual({}, missing["forms"])

            with self.assertRaises(ApiError):
                apply_project_config(config_path, {"help_localization": "es-XX"}, selected)
            with self.assertRaises(ApiError):
                apply_project_config(config_path, {"help_localization": "fr"}, selected)

            cleared, _ = apply_project_config(config_path, {"help_localization": ""}, selected)
            self.assertEqual("", cleared.config["project"]["help_localization"])
            self.assertEqual("", cleared.help_code)
            self.assertIsNone(cleared.entry_payload()["help"])

    def test_apply_config_rejects_bad_values(self):
        from core import ApiError, apply_project_config

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config_path = _copy_project(root)
            project = Project(config_path)
            with self.assertRaises(ApiError):
                apply_project_config(config_path, {"ui_language": "zz"}, project)
            with self.assertRaises(ApiError):
                apply_project_config(config_path, {"source": "missing.xml"}, project)
            with self.assertRaises(ApiError):
                apply_project_config(config_path, {"target": ""}, project)


class JsonCatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.en = self.root / "i18n/en.json"
        self.en.parent.mkdir(parents=True)
        self.en.write_text(
            json.dumps({"Connect": "Connect", "Battery": "Battery", "Save": "Save"}, indent=2) + "\n",
            encoding="utf-8",
        )
        self.es = self.en.with_name("es.json")
        self.es.write_text(json.dumps({"Save": "Guardar"}, indent=2) + "\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_a_catalog_in_file_order(self):
        from formats import json_catalog as jc

        entries = jc.read_source(self.en)
        self.assertEqual(["Connect", "Battery", "Save"], [entry.name for entry in entries])
        self.assertEqual("Battery", entries[1].forms[None])
        self.assertEqual("string", entries[1].kind)

    def test_render_is_sparse_and_follows_the_source(self):
        from formats import json_catalog as jc

        source = jc.read_source(self.en)
        text = jc.render(jc.read_target(self.es), source, "")
        self.assertEqual({"Save": "Guardar"}, json.loads(text))
        self.assertTrue(text.endswith("\n"))

    def test_render_keeps_non_ascii_readable(self):
        from formats import json_catalog as jc

        entry = jc.read_source(self.en)[:1]
        entry[0].forms[None] = "Guardar y cerrar"
        target = jc.Entry(name="Connect", kind="string", forms={None: "Conéctate ahora"})
        self.assertIn("Conéctate ahora", jc.render([target], entry, ""))

    def test_select_infers_the_adapter_from_the_extension(self):
        from formats import select

        self.assertEqual("json_catalog", select("auto", "static/i18n/en.json"))
        self.assertEqual("android_xml", select("", "values/strings.xml"))
        self.assertEqual("android_xml", select("android_xml", "static/i18n/en.json"))

    def test_a_project_translates_its_own_catalog(self):
        repo = self.root / "repo"
        (repo / "static/i18n").mkdir(parents=True)
        shutil.copy2(self.en, repo / "static/i18n/en.json")
        config = self.root / "catalog.toml"
        config.write_text(
            "[project]\n"
            f'repo = "{repo}"\n'
            'source = "static/i18n/en.json"\n'
            'target = "static/i18n/es.json"\n'
            'target_language = "es"\n'
            "[format]\n"
            'adapter = "auto"\n'
            "[paths]\n"
            f'state = "{self.root / "state"}"\n'
            "[rules]\n"
            f'file = "{TOOL / "rules/es.toml"}"\n'
            "[review]\n"
            "rules_only = true\n",
            encoding="utf-8",
        )
        project = Project(config)
        self.assertEqual(3, len(project.queue))
        self.assertEqual("", project.header)
        project.save("Save", {"": "Guardar"})
        self.assertEqual({"Save": "Guardar"}, json.loads((repo / "static/i18n/es.json").read_text(encoding="utf-8")))
        again = Project(config)
        self.assertEqual("translated", again._status("Save"))
        self.assertEqual("pending", again._status("Battery"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
