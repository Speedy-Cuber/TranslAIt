#!/usr/bin/env python3
"""TranslAIt: a local web GUI for translating PairFree's text.

    python3 app.py                 open the GUI on http://127.0.0.1:8765
    python3 app.py --no-browser    do not open a browser
    python3 app.py --port 9000     another port
    python3 app.py --check         print progress and the repository checker's result
    python3 app.py --migrate       back up a full target file and make it sparse

The server listens on 127.0.0.1 only and has no external assets.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import shutil
import subprocess
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

TOOL_DIR = Path(__file__).resolve().parent
STATIC_DIR = TOOL_DIR / "static"

sys.path.insert(0, str(TOOL_DIR))

from core import ApiError, ConflictError, Project, apply_project_config, locate_files  # noqa: E402
import i18n  # noqa: E402

_CONFIG_LOCK = threading.Lock()

_PICK_TIMEOUT = 300


def pick_folder() -> dict:
    """Open the OS folder picker; returns {"ok", "path"} or an error reason.

    Tries the platform's dialog helper first, then tkinter in a separate process.
    A cancelled dialog gives path=None without an error.
    """
    if sys.platform == "darwin":
        commands = [
            ["osascript", "-e", 'POSIX path of (choose folder with prompt "Choose the repository folder")'],
        ]
    else:
        commands = [
            ["zenity", "--file-selection", "--directory", "--title=Choose the repository folder"],
            ["kdialog", "--getexistingdirectory", "--caption", "Choose the repository folder"],
        ]
    for command in commands:
        executable = shutil.which(command[0])
        if not executable:
            continue
        try:
            result = subprocess.run([executable] + command[1:], capture_output=True, text=True, timeout=_PICK_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            continue
        path = result.stdout.strip() if result.returncode == 0 else ""
        return {"ok": bool(path), "path": path or None}

    snippet = (
        "import sys\n"
        "try:\n"
        "    import tkinter as tk\n"
        "    from tkinter import filedialog\n"
        "except Exception:\n"
        "    sys.exit(1)\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "path = filedialog.askdirectory(parent=root, title='Choose the repository folder')\n"
        "root.destroy()\n"
        "sys.stdout.write(path or '')\n"
    )
    try:
        result = subprocess.run([sys.executable, "-c", snippet], capture_output=True, text=True, timeout=_PICK_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        result = None
    if result is not None and result.returncode == 0 and result.stdout.strip():
        return {"ok": True, "path": result.stdout.strip()}
    return {"ok": False, "path": None, "error": i18n.t("No folder picker is available on this system; type the path instead.")}


class Handler(BaseHTTPRequestHandler):
    project: Project
    server_version = "TranslAIt/1.0"

    # ------------------------------------------------------------------ replies

    def log_message(self, fmt: str, *args) -> None:
        # Keep the terminal quiet: one line per failed request is enough.
        code = args[1] if len(args) > 1 else ""
        if str(code).startswith(("4", "5")):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _headers(self, status: int, content_type: str, length: int, *, cache: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; object-src 'none'; base-uri 'none'",
        )
        self.send_header("Cache-Control", "no-store" if not cache else "max-age=60")
        self.end_headers()

    def _json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _error(self, message: str, status: int = 400, **extra) -> None:
        self._json({"ok": False, "error": message, **extra}, status)

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length > 4 * 1024 * 1024:
            raise ApiError(i18n.t("The request is too large."))
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ApiError(i18n.t("Malformed JSON: {error}", error=error)) from error
        if not isinstance(value, dict):
            raise ApiError(i18n.t("The request must be a JSON object."))
        return value

    # ------------------------------------------------------------------ static

    def _static(self, path: str) -> None:
        relative = path.lstrip("/") or "index.html"
        if relative == "favicon.ico":
            self._headers(204, "text/plain", 0)
            return
        candidate = (STATIC_DIR / relative).resolve()
        try:
            candidate.relative_to(STATIC_DIR.resolve())
        except ValueError:
            self._error(i18n.t("Not found."), 404)
            return
        if not candidate.is_file():
            self._error(i18n.t("Not found."), 404)
            return
        body = candidate.read_bytes()
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        self._headers(200, content_type, len(body))
        self.wfile.write(body)

    # ------------------------------------------------------------------ routing

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        try:
            if parts.path == "/api/bootstrap":
                self._json(self.project.bootstrap())
            elif parts.path == "/api/entry":
                if "name" in query:
                    result = self.project.goto(name=query["name"][0])
                else:
                    try:
                        index = int(query.get("index", [self.project.current_index()])[0])
                    except ValueError:
                        raise ApiError(i18n.t("index must be a number."))
                    result = self.project.goto(index=index)
                self._json(result)
            elif parts.path == "/api/search":
                self._json(
                    {
                        "ok": True,
                        "results": self.project.search(
                            query.get("q", [""])[0],
                            query.get("scope", ["all"])[0],
                            int(query.get("limit", ["80"])[0]),
                            query.get("status", [""])[0],
                        ),
                    }
                )
            elif parts.path == "/api/glossary":
                self._json({"ok": True, "terms": self.project.glossary_matches(query.get("q", [""])[0])})
            elif parts.path == "/api/settings":
                self._json({"ok": True, "settings": self.project.settings_public()})
            elif parts.path == "/api/files":
                self._json({"ok": True, **self.project.file_summary()})
            elif parts.path == "/api/config":
                self._json({"ok": True, **self.project.config_options()})
            elif parts.path == "/api/health":
                self._json({"ok": True})
            elif parts.path == "/api/review-all/status":
                self._json(self.project.review_all_status())
            elif parts.path.startswith("/api/"):
                self._error(i18n.t("Unknown API route."), 404)
            else:
                self._static(parts.path)
        except ApiError as error:
            self._error(str(error), 409 if isinstance(error, ConflictError) else 400)
        except Exception:
            traceback.print_exc()
            self._error(i18n.t("The server hit an unexpected error; see its terminal."), 500)

    def do_POST(self) -> None:
        parts = urlsplit(self.path)
        try:
            body = self._body()
            path = parts.path
            if path == "/api/save":
                name = body.get("name")
                if not name:
                    raise ApiError(i18n.t("No entry name."))
                self._json(self.project.save(str(name), body.get("texts") or {}, stay=bool(body.get("stay"))))
            elif path == "/api/keep":
                self._json(self.project.keep(str(body.get("name", ""))))
            elif path == "/api/skip":
                self._json(self.project.skip(str(body.get("name", ""))))
            elif path == "/api/undo":
                self._json(self.project.undo())
            elif path == "/api/redo":
                self._json(self.project.redo())
            elif path == "/api/goto":
                self._json(self.project.goto(body.get("index"), body.get("name")))
            elif path == "/api/settings":
                self._json({"ok": True, "settings": self.project.update_settings(body)})
            elif path == "/api/locate-files":
                self._json({
                    "ok": True,
                    "files": locate_files(
                        self.project.config_path,
                        str(body.get("repo", "")),
                        str(body.get("ui_language", "")),
                        str(body.get("target_language", "")),
                        str(body.get("source", "")),
                        str(body.get("target", "")),
                        str(body.get("applied_target_language", "")),
                        str(body.get("localization", "")),
                        str(body.get("source_language", "")),
                    ),
                })
            elif path == "/api/models":
                models = self.project.list_models(body.get("endpoint"), body.get("api_key"), body.get("provider"))
                self._json({"ok": True, "models": models})
            elif path == "/api/test":
                self._json(self.project.test_connection(body))
            elif path == "/api/glossary":
                self._json(self.project.upsert_glossary(body))
            elif path == "/api/review":
                name = str(body.get("name", ""))
                texts = body.get("texts")
                if texts is None:
                    target = self.project.target.get(name)
                    texts = self.project._forms_to_json(target.forms) if target else {}
                checked = self.project.validate(name, texts)
                public = {key: checked[key] for key in ("ok", "issues", "errors", "forms")}
                answer = {"ok": True, "local": public, "ai": None, "ai_error": None}
                if body.get("use_ai") and not self.project.settings.get("rules_only"):
                    try:
                        answer["ai"] = self.project.review_ai(name, texts)
                    except ApiError as error:
                        answer["ai_error"] = str(error)
                self._json(answer)
            elif path == "/api/review-all/start":
                self._json(self.project.start_review_all())
            elif path == "/api/review-all/cancel":
                self._json(self.project.cancel_review_all())
            elif path == "/api/review-all/apply":
                self._json(self.project.apply_review_changes(body.get("changes") or []))
            elif path == "/api/review-all/hide":
                self._json(
                    self.project.set_review_change_hidden(
                        str(body.get("id", "")),
                        bool(body.get("hidden", True)),
                    )
                )
            elif path == "/api/translate":
                self._json(self.project.translate_entry(str(body.get("name", ""))))
            elif path == "/api/ask":
                history = body.get("history")
                texts = body.get("texts")
                self._json(
                    self.project.ask(
                        str(body.get("name", "")),
                        str(body.get("question", "")),
                        texts if isinstance(texts, dict) else None,
                        history if isinstance(history, list) else [],
                    )
                )
            elif path == "/api/reload":
                self._json(self.project.reload())
            elif path == "/api/pick-folder":
                self._json(pick_folder())
            elif path == "/api/config":
                with _CONFIG_LOCK:
                    project, archived = apply_project_config(self.project.config_path, body, self.project)
                    Handler.project = project
                    payload = project.bootstrap()
                    payload["history_archived"] = archived
                    self._json(payload)
            elif path == "/api/migrate":
                if not body.get("confirm"):
                    self._json({"ok": False, "error": i18n.t("Migration needs confirm=true.")}, 400)
                else:
                    self._json(self.project.migrate())
            elif path.startswith("/api/"):
                self._error(i18n.t("Unknown API route."), 404)
            else:
                self._error(i18n.t("Not found."), 404)
        except ApiError as error:
            self._error(str(error), 409 if isinstance(error, ConflictError) else 400)
        except Exception:
            traceback.print_exc()
            self._error(i18n.t("The server hit an unexpected error; see its terminal."), 500)


def main() -> int:
    parser = argparse.ArgumentParser(description="Translate PairFree's text in a local web page.")
    parser.add_argument("--config", default=str(TOOL_DIR / "config.toml"), help="config file")
    parser.add_argument("--port", type=int, default=None, help="port (default from config)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    parser.add_argument("--check", action="store_true", help="print progress and checks, then exit")
    parser.add_argument("--migrate", action="store_true", help="back up a full target file and make it sparse")
    args = parser.parse_args()

    try:
        project = Project(args.config)
    except Exception as error:
        print(f"TranslAIt: could not load the project: {error}", file=sys.stderr)
        return 2

    if args.check:
        payload = {
            "project": project.bootstrap()["project"],
            "progress": project.progress(),
            "coverage": project.bootstrap()["coverage"],
            "file_problems": project.file_problems,
            "warnings": project.warnings,
            "needs_migration": project.needs_migration(),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1 if project.file_problems else 0

    if args.migrate:
        try:
            report = project.migrate()
        except ApiError as error:
            print(f"TranslAIt: {error}", file=sys.stderr)
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    port = args.port or int(project.config.get("ui", {}).get("port", 8765))
    Handler.project = project
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as error:
        print(f"TranslAIt: cannot listen on 127.0.0.1:{port}: {error}", file=sys.stderr)
        return 2
    server.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"TranslAIt is at {url}")
    print(f"  target: {project.target_path}")
    print(f"  rules:  {project.rules_path}")
    print("Press Ctrl+C to stop.")
    if not args.no_browser and project.config.get("ui", {}).get("open_browser", True):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
