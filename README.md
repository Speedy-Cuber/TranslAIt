# TranslAIt

A local web page for translating an app's text files, with a dictionary/search
panel, per-entry review and an optional AI model served by any OpenAI-compatible
API (LM Studio, Ollama, vLLM, llama.cpp, …). It writes Android
`values-<language>/strings.xml` files or JSON catalogs directly, one entry at a
time, and keeps a backup and an undo history outside the repository.

## Requirements

- Python 3.11 or newer (the standard library only; no packages to install).
- A project folder containing the source text files to translate.
- Optional: the project's own translation checker at `tools/translations.py`, if
  it has one.
- Optional: an AI server listening on an OpenAI-compatible `/v1` endpoint, such
  as LM Studio, Ollama, vLLM or llama.cpp.

## Start

```sh
cd /path/to/translait
python3 app.py
```

It prints the address (normally <http://127.0.0.1:8765/>) and opens it. Use
`--no-browser` to stop it opening a window, `--port 9000` for another port, or
`--config other.toml` for another project.

Settings has three tabs — **General**, **File** and **Model** — and nothing is
applied until you press **Save settings** next to **Cancel**. You can change
fields in different tabs and commit them together.

### Set up the endpoint

Open **Settings → Model**. Any OpenAI-compatible server works; enter its endpoint,
for example `http://localhost:1234/v1` (LM Studio) or
`http://localhost:11434/v1` (Ollama). Press **Refresh** to list the available
models and pick one from the Model drop-down. **Test connection** checks
the server. The endpoint is only called when you press **Review with AI** or
**Review all**, send a question in the chat, **Refresh** or **Test connection**,
or open an entry while **AI pre-fill** is on.

![Settings — Model](docs/screenshots/settings-model.jpg)

The drop-down at the top keeps saved endpoints. Pick one to switch providers;
the fields below show its name, address, model, key, temperature, timeout and
**Turn off model reasoning**.
**Add** creates another saved endpoint and **Delete** removes the chosen one.
Edits to all of them are kept when you press **Save settings**. The chosen
endpoint is used for reviews, chat and AI pre-fill, and the first one starts
from the `[review]` section of `config.toml`.

**Turn off model reasoning** is on by default and asks the endpoint to skip
thinking (`reasoning_effort` = `none`), so thinking models answer faster and
shorter. Turn it off to keep the reasoning; it appears in a collapsible
**Reasoning** block under each chat answer, like **Raw answer** under a review.

### Set up the files

Open **Settings → General** to choose what the tool reads and writes:

- **Interface language** changes this tool's own buttons and messages, and
  **Text size (px)** sets the default page text size.
- **Source language** is the code of the source text (for example `en`);
  **Locate files** uses it to find `i18n/<code>.json` in JSON catalogs.
- **Target language** sets what the entries are translated into. **Localization**
  selects a regional variant; its rules file supplies the glossary and checks,
  while the target file stays in its folder.
- **Repository folder** is the project checkout that holds your text files. Use
  **Browse…** to pick it, then **Locate files** to scan that folder for
  `values/strings.xml` or `i18n/<source-language>.json` and fill the source and
  target paths.
- **AI pre-fill** drafts translations for empty entries when you open them; text
  you have typed is never replaced.
- **Rules only** keeps local checks working but never sends an entry to the
  endpoint.

**File** switches which source and target files you work from, chooses the
**Format adapter** and optional **Target file header**, and controls which
entries enter the queue through **Include filtered-out entries** and
**Excluded prefixes**. Each pair keeps its own decisions and undo history, so
switching back restores them; before a changed entry set replaces the old one,
it is copied to `state/backup/`. These settings edit `config.toml` in place,
keeping its comments; AI endpoints and the toggles go to `state/settings.json`.

![Settings — General](docs/screenshots/settings-general.jpg)

## What it edits

`config.toml` names the source file, the target file and the language rules:

```toml
[project]
repo = "/path/to/your/project"
source = "android/app/src/main/res/values/strings.xml"
target = "android/app/src/main/res/values-es/strings.xml"
source_language = "en"
target_language = "es"
include_vendor = false          # vendor_* preset wording is left out
exclude_prefixes = ["vendor_"]
```

`[format] adapter = "auto"` picks the adapter from the source extension: `.xml` is
Android resources, `.json` is a catalog of English text to translated text (the
shape TranslAIt's own `static/i18n/en.json` uses). Pick a built-in adapter in
**Settings → File** or name a module in `formats/` without `.py` to force one.

The queue is the source file's translatable entries: generated names such as
`preset_name_*` are included, while entries marked `translatable="false"` and
prefixes listed in `exclude_prefixes` (for example `vendor_*`) are left out. To
translate those too, set `include_vendor = true`.

### The target file is sparse

A translation file may hold only the entries that are translated. An entry left
out shows in the source language at run time. The tool relies on that:

- **Save** writes the entry.
- **Keep English** removes the entry and records it in the sidecar, so it is not
  asked again and is not counted as translated.
- **Skip** writes nothing and moves on.

A sparse file is what language coverage checkers expect: they count an entry as
translated by its presence, so a full copy of the English file would falsely
report 100%.

The first time the tool sees a full copy it offers a migration in **Settings**
(or run `python3 app.py --migrate`). Migration copies the old file to
`state/backup/`, keeps only entries whose text differs from English, and rewrites
the file in source order. It also writes `state/migration-report.json`.

## The screen

![TranslAIt workspace](docs/screenshots/workspace.jpg)

- **Left half — Chat**: ask the model about the current entry at any time. Each
  question carries the source text, the current translation, the local checks, the
  glossary and the last few turns, so follow-ups work. **Review with AI** adds the
  model's verdict, notes and suggestions here. Suggestions are recognised even
  when the model writes them as JSON text or puts them in a note, and each one
  gets its own **Apply this** button. If the model finds no changes to make, the
  entry is saved and the next one opens. If the model also proposes a glossary word
  (say, the term the phone's own UI uses), the proposal appears under
  the suggestion with an editable translated word and a **Use in glossary** button.
  Nothing is written to the rules file until you press that button. A small divider marks each entry
  change; **Clear** empties the conversation. Saving shows a short typing
  indicator here while the entry is written.
- **Top right**: search. Search the source text, the translated text or entry names,
  or switch to **Glossary** for the project's terms. Click a result to open it.
- **Review all** in the top bar checks every translated entry in batches for
  spelling and grammar errors and for consistent wording, using the glossary and
  similar accepted entries as references. Each proposed change is a separate,
  selectable item with its own before/after preview and reason, so several
  changes in the same sentence can be accepted one at a time or together. Small
  typo fixes also get a concrete note such as “Extra 'n' in 'Dentenlo'.”
  **Accept selected** writes the chosen changes in one go; each entry keeps an
  undo step. **Stop** ends a run early, and **Open entry** jumps to an item.
  Press **Hide** on a change you want to set aside; hidden changes are skipped
  when selecting or applying and can be brought back with **Show hidden**.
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

If the project has its own translation checker at `tools/translations.py`, saving
also runs it on the entry, so the tool cannot write something that checker would
reject. The whole file is checked after every write and the result is shown as a
notification and in the entry. Run the project's checker independently before a
pull request.

## Rules for another language

Copy `rules/es.toml` to `rules/<code>.toml`, change the words, and point
`target_language` / `[rules] file` at it. The tool loads `rules/<target_language>.toml`
by default.

A regional variant is another rules file for the same target language, marked
with `variant_of = "<code>"` — `rules/es-419.toml` is Latin American Spanish,
`rules/es-CL.toml` is Chilean Spanish, and `rules/es.toml` is the neutral Spanish
they are variants of. A file with
`variant_of` is not offered as a target language of its own; it appears in the
**Localization** select under its target language, and choosing it changes
`[rules] file` only. Set `[project] target` explicitly to use a regional folder
such as `values-es-rCL/`.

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

## Another file format

Two adapters are built in: `formats/android_xml.py` and `formats/json_catalog.py`.
`[format] adapter = "auto"` chooses by source extension: `.xml` for Android
`strings.xml`, `.json` for a flat catalog of English text to translations (such as
`static/i18n/en.json`; the target file holds only translated keys, in source order).
Set `adapter` to a module name to force one.

An adapter reads the source and target, renders the target in source order, and
compares two texts. To add a format, copy an existing adapter and select it with
`[format] adapter`. The adapter extracts the text; the language rules judge it.

## State and safety

Everything outside the repository is under `state/` (change it with
`[paths] state`):

- `state.json`: current entry, kept/skipped entries, undo cursor, target hash.
- `history.jsonl`: one line per committed action, with the entry before and after.
- `projects/<key>/`: each source/target pair's own `state.json` and `history.jsonl`,
  written when you switch away; restored when you switch back.
- `settings.json`: saved endpoints (each with its name, endpoint, model, temperature, timeout and optional key), the chosen endpoint, and the rules-only, AI pre-fill and turn-off-reasoning switches (mode 0600).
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

## Contributing

Issues are welcome: bug reports, feature suggestions, and translation problems.
Please open an issue on GitHub.

Pull requests are not accepted. If you have a code change in mind, describe it
in an issue first.

## Troubleshooting

- **"Could not reach … Is the server running?"** Start your OpenAI-compatible
  server and load or serve a model. Typical endpoints are
  `http://localhost:1234/v1` (LM Studio, Developer → Local Server) and
  `http://localhost:11434/v1` (Ollama).
- **"The server listed no models."** Load or serve a model on your server, then
  press Refresh.
- **The model answers slowly.** Raise the timeout in Settings (default 120 s).
- **The project's translation checker reports problems.** They are shown as a notification and
  in the entry. Fix them in the target file (or use Reload after editing it by hand)
  before translating further.
- **I want the old full file back.** `state/backup/` has the file from before the
  migration, with a `.sha256` beside it.
- **The page looks too small/large.** A−/A+ changes the page's own scale; the
  browser's zoom still works too.
