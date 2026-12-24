# TranslAIt

A local web page for translating an app's text files, with a dictionary/search
panel, per-entry review and an optional AI model served by any OpenAI-compatible
API (LM Studio, Ollama, vLLM, llama.cpp, …). It writes Android
`values-<language>/strings.xml` files or JSON catalogs directly, one entry at a
time, and keeps a backup and an undo history outside the repository.

## Screenshots

![TranslAIt workspace](docs/screenshots/workspace.jpg)

![Settings — General](docs/screenshots/settings-general.jpg)

![Settings — Model](docs/screenshots/settings-model.jpg)

## Why a web page

The terminal's font size belongs to the terminal emulator, not to a TUI. A browser
page can be zoomed and has its own A−/A+ controls. The page is plain HTML, CSS and
JavaScript with no CDN, no fonts and no telemetry: the server binds to
`127.0.0.1` and serves everything itself.

## Requirements

- Python 3.11 or newer (the standard library only; no packages to install).
- A PairFree checkout with `tools/translations.py`, so the tool can run the same
  checker the repository uses.
- Optional: an AI server listening on an OpenAI-compatible `/v1` endpoint, such
  as LM Studio, Ollama, vLLM or llama.cpp.

## Start

```sh
cd /home/user/Projects/translait
python3 app.py
```

It prints the address (normally <http://127.0.0.1:8765/>) and opens it. Use
`--no-browser` to stop it opening a window, `--port 9000` for another port, or
`--config other.toml` for another project.

The first time, check **Settings**: enter the endpoint of your OpenAI-compatible
server, for example `http://localhost:1234/v1` (LM Studio) or
`http://localhost:11434/v1` (Ollama). Press **Refresh** to list the available
models and pick one. **Test connection** checks it. The model is only called when
you press **Review with AI**, send a question in the chat, or open an entry while
**AI pre-fill** (General tab) is on.

Settings has three tabs, and nothing is applied until you press **Save settings**
next to **Cancel**: change fields in different tabs and one press commits them
all at once. The language, repository, source and target changes edit
`config.toml` in place, keeping its comments; the rest goes to
`state/settings.json`. **General** picks the interface language — options are
shown by name, e.g. English — the target language, and the localization (the
regional variant: its rules file supplies the glossary and checks, and the target
file stays where it is), holds the repository folder with a **Browse…** button that opens
your file manager's folder picker, and **Locate files**, which scans that folder only
for an English `values/strings.xml` or `i18n/en.json`, lists every one it finds, and fills the source and
target paths when there is a single match or when one matches the source already set.
Two switches sit beside these: **AI pre-fill** — when it is
on, opening an empty entry asks the agent for a draft you can approve; text you
have typed is never replaced — and **Rules only**, which never sends an entry to
the endpoint. **File** switches which source and target files you work from;
each source/target pair keeps its own decisions and undo history, so switching
back restores them (a changed entry set in the same files is copied to
`state/backup` first). **Model** keeps a list of saved endpoints: pick one from
the drop-down at the top to switch providers quickly, and the fields below show
that endpoint's name, address, model, key, temperature and timeout. **Add** creates
another saved endpoint and **Delete** removes the chosen one; edits to all of them
are kept when you press **Save settings**. The endpoint chosen there is the one
used for reviews, chat and AI pre-fill, and the first one starts from the
`[review]` section of `config.toml`.

## What it edits

`config.toml` names the source file, the target file and the language rules:

```toml
[project]
repo = "/home/user/Projects/pairfree-es/PairFree"
source = "android/app/src/main/res/values/strings.xml"
target = "android/app/src/main/res/values-es/strings.xml"
source_language = "en"
target_language = "es"
include_vendor = false          # vendor_* preset wording is left out
exclude_prefixes = ["vendor_"]
```

`[format] adapter = "auto"` picks the adapter from the source extension: `.xml` is
Android resources, `.json` is a catalog of English text to translated text (the
shape TranslAIt's own `static/i18n/en.json` uses). Name a module to force one.

PairFree's own text is the queue (3,331 entries in 0.32.0: include the generated
`preset_name_*` names, leave out `translatable="false"` and `vendor_*`). To
translate vendor wording too, set `include_vendor = true`.

### The target file is sparse

A translation file may hold only the entries that are translated. An entry left
out shows in English at run time (`docs/TRANSLATING.md`). The tool relies on that:

- **Save** writes the entry.
- **Keep English** removes the entry and records it in the sidecar, so it is not
  asked again and is not counted as translated.
- **Skip** writes nothing and moves on.

A sparse file is what `tools/translation_status.py` expects: it counts an entry as
translated by its presence, so a full copy of the English file would falsely
report 100%.

The first time the tool sees a full copy it offers a migration in **Settings**
(or run `python3 app.py --migrate`). Migration copies the old file to
`state/backup/`, keeps only entries whose text differs from English, and rewrites
the file in source order. It also writes `state/migration-report.json`.

## The screen

- **Left half — Chat**: ask the model about the current entry at any time. Each
  question carries the source text, the current translation, the local checks, the
  glossary and the last few turns, so follow-ups work. **Review with AI** adds the
  model's verdict, notes and suggestions here. Suggestions are recognised even
  when the model writes them as JSON text or puts them in a note, and each one
  gets its own **Apply this** button. If the model also proposes a glossary word
  (say, the term the phone's own UI uses), the proposal appears under
  the suggestion with an editable translated word and a **Use in glossary** button.
  Nothing is written to the rules file until you press that button. A small divider marks each entry
  change; **Clear** empties the conversation. Saving shows a short typing
  indicator here while the entry is written.
- **Top right**: search. Search the source text, the translated text or entry names,
  or switch to **Glossary** for the project's terms. Click a result to open it.
- **Bottom right**: the English entry (with its context comment and placeholders)
  and the translation editor. **Review with AI** sits under the editor with the save
  buttons. Errors block saving; warnings and notes do not.
- **Top of the window**: notifications. Errors and warnings stay until dismissed;
  saved/kept/undone confirmations fade after a few seconds. At most three are
  shown, newest first. The editor also lists every local problem in place.

Buttons show their keys. Every shortcut calls `preventDefault`, so the browser
does not act on it.

| Action | Key |
|---|---|
| Save and go to the next undecided entry | `Ctrl`+`Enter` |
| Save and stay | `Ctrl`+`Shift`+`Enter` |
| Review (rules and model) | `Enter` in the translation box, or `Alt`+`R` |
| Insert the missing English placeholders | `Tab` in the translation box |
| Ask about this entry | type in the chat box, then `Enter` |
| Apply the last model suggestion | `Alt`+`A` |
| Skip | `Alt`+`S` |
| Keep English | `Alt`+`K` |
| Undo the last saved action | `Alt`+`Z` |
| Redo | `Alt`+`Shift`+`Z` or `Alt`+`Y` |
| Previous / next entry | `Alt`+`P` / `Alt`+`N` |
| Search | `Alt`+`F` or `/` |
| Show the English again | `Alt`+`E` |
| Shortcut list | `?` |

`Ctrl`+`Z` inside a text box stays the browser's own typing undo. The app's undo
(`Alt`+`Z`) is different: every save, keep and skip is journalled with the entry
before and after it, and undo/redo survive a restart.

`Tab` in a translation box inserts the missing English placeholders and does not
move focus. Use `Shift`+`Tab` to leave the box.

## Checks

Two layers run on every entry:

1. **Language-neutral rules** (`rules/generic.py`): placeholders and their
   positions, `%%`, empty text, still-identical text, plural `other`, edge and
   double spaces, line breaks, a length warning, Spanish `¿`/`¡` when the language
   asks for it.
2. **Language rules** (`rules/es.toml`, or a localization variant such as
   `rules/es-419.toml`): the glossary, words to avoid, formal
   address, punctuation, and safe spelling repairs. A repair is offered as a
   button; nothing is changed without a click.

Saving also runs PairFree's own `tools/translations.py` on the entry, so the tool
cannot write something the repository checker would reject. The whole file is
checked after every write and the result is shown as a notification and in the
entry. Run the
repository's checker independently before a pull request:

```sh
cd /home/user/Projects/pairfree-es/PairFree
python3 tools/translation_status.py
python3 -m unittest tools/test_translations.py
```

## Rules for another language

Copy `rules/es.toml` to `rules/<code>.toml`, change the words, and point
`target_language` / `[rules] file` at it. The tool loads `rules/<target_language>.toml`
by default.

A regional variant is another rules file for the same target language, marked
with `variant_of = "<code>"` — `rules/es-419.toml` is Latin American Spanish,
`rules/es.toml` is the neutral Spanish it is a variant of. A file with
`variant_of` is not offered as a target language of its own; it appears in the
**Localization** select under its target language, and choosing it changes
`[rules] file` only, so the target file stays in `values-<code>/`.

The file is data, not code:

- `[[glossary]]`: `english`, `spanish`, `forms` (inflections that count as the
  term), `trigger` (a regular expression for the English), `note`.

The glossary can also be changed from the screen. The model may add
`glossary_suggestions` to a review, and each one becomes a card with an editable
translated word. **Use in glossary** writes it into the active rules file: an
existing term with the same English text keeps its `trigger` and gets the new
`spanish`, `forms` and `note`; a new one gains a word-boundary `trigger` built
from its English text. The previous rules file is copied to `state/backup/`
first, comments and every other section are left as they are, and the edit is
refused if the file would no longer parse or lose the term. The model cannot
write the file by itself, and a chat answer never changes it.
- `[[avoid]]`: `find`, `replace`, `note`; a warning with an optional one-click
  replacement.
- `[[formal]]`: forms that do not fit the chosen register; a warning only.
- `[[fixes]]`: safe spelling or set-phrase repairs with a button.

`rules/generic.py` is the part every language shares. A language that needs real
logic (not a table) can add a small Python module; keep the generic checks first.

## The tool's own interface language

The page, its notifications and the server-side messages are translatable too.
English is the key: `static/i18n/en.json` maps every string to itself. To translate
the interface, copy that file to `static/i18n/<code>.json`, change the values (keep
the `{name}` placeholders), and set `[ui] language = "<code>"` in `config.toml`. A
missing key falls back to English, so a partial translation works. After changing
any string in the code, run:

```sh
python3 tools/extract_ui_strings.py          # rebuild en.json from the code
python3 tools/extract_ui_strings.py --check  # fail if the catalog drifted
```

The tool can translate this catalog with itself. Make a second config file (say
`config-self.toml`) whose `[project]` points `repo` at the TranslAIt checkout, with
`source = "static/i18n/en.json"` and `target = "static/i18n/es.json"`, give it its own
`[paths] state` folder, and leave `[format] adapter = "auto"`, then run
`python3 app.py --config config-self.toml`. Saved entries are written as a sparse
`es.json` beside the English catalog; select it with `[ui] language = "es"` when it is
ready.

## Another file format

`formats/android_xml.py` and `formats/json_catalog.py` are adapters. The tool only
needs four operations: read the source entries, read the target entries, render the
target in source order, and compare two texts. `[format] adapter = "auto"` picks one
from the source file: `.xml` is Android resources, `.json` is a catalog of English
text to translated text (TranslAIt's own `static/i18n/en.json` is one, and its
translation beside it, e.g. `static/i18n/es.json`, holds only the translated keys in
source order). Name a module in `config.toml` to force it. To add a format, copy an
adapter's shape (PO, ARB, `.strings`, `.resx`, Qt `.ts` are the obvious next ones) and
set `[format] adapter`. The rest of the tool does not change. The adapter owns "what
text to pull out"; the language rules own "what good text is".

## State and safety

Everything outside the repository is under `state/` (change it with
`[paths] state`):

- `state.json`: current entry, kept/skipped entries, undo cursor, target hash.
- `history.jsonl`: one line per committed action, with the entry before and after.
- `projects/<key>/`: each source/target pair's own `state.json` and `history.jsonl`,
  written when you switch away; restored when you switch back.
- `settings.json`: saved endpoints (each with its name, endpoint, model, temperature, timeout and optional key), the chosen endpoint, and the rules-only and AI pre-fill switches (mode 0600).
- `backup/`: the pre-migration file with its SHA-256; history before migration;
  the history of a file whose entry set changed; and the rules file before each
  glossary edit.

Writes are atomic (a temporary file in the same folder, then `os.replace`). The
tool compares the file's hash before saving; if something else changed it on disk,
it refuses to write and asks you to **Reload file**.

There is no telemetry and no request to a vendor's server. The only network calls
are to the endpoint you type in Settings, and only when you press Review, send a
question, Refresh or Test connection, or open an entry while AI pre-fill is on. The API key, if any, stays in `state/settings.json`; it is not
sent anywhere else and is not shown again after saving.

## Troubleshooting

- **"Could not reach … Is the server running?"** Start your OpenAI-compatible
  server and load or serve a model. Typical endpoints are
  `http://localhost:1234/v1` (LM Studio, Developer → Local Server) and
  `http://localhost:11434/v1` (Ollama).
- **"The server listed no models."** Load or serve a model on your server, then
  press Refresh.
- **The model answers slowly.** Raise the timeout in Settings (default 120 s).
- **The repository checker reports problems.** They are shown as a notification and
  in the entry. Fix them in the target file (or use Reload after editing it by hand)
  before translating further.
- **I want the old full file back.** `state/backup/` has the file from before the
  migration, with a `.sha256` beside it.
- **The page looks too small/large.** A−/A+ changes the page's own scale; the
  browser's zoom still works too.
