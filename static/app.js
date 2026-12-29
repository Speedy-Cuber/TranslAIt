"use strict";

/* ------------------------------------------------------------------ state */

const S = {
  boot: null,
  entry: null,
  entryValues: {},
  lastEntryName: null,
  settings: null,
  providerDrafts: [],
  activeProviderId: null,
  providerBaseline: [],
  providerBaselineActive: "",
  rules: null,
  lastSuggestion: null,
  busy: false,
  searchTimer: null,
  tab: "results",
  glossary: [],
  turns: [],
  lastIssueSignature: "",
  reviewing: false,
  lastArea: null,
  reviewAll: null,
  reviewAllTimer: null,
  reviewAllUnselected: new Set(),
  reviewAllRejected: {},
  reviewAllListKey: "",
  reviewAllBusy: false,
  reviewAllShowHidden: false,
};

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

const STATUS_KEYS = {
  pending: "pending", // i18n: pending
  translated: "translated", // i18n: translated
  kept: "kept in English", // i18n: kept in English
  skipped: "skipped", // i18n: skipped
};

const LOCATE_LABELS = {
  repo: "repo", // i18n: repo
  source: "source", // i18n: source
  target: "target", // i18n: target
  rules: "rules", // i18n: rules
  catalog: "Interface catalog", // i18n: Interface catalog
};

function statusLabel(status) {
  return t(STATUS_KEYS[status] || status);
}

function t(key, values = null) {
  const strings = (S.boot && S.boot.ui && S.boot.ui.strings) || {};
  let text = Object.prototype.hasOwnProperty.call(strings, key) ? strings[key] : key;
  if (values) {
    text = text.replace(/\{(\w+)\}/g, (match, name) =>
      Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : match
    );
  }
  return text;
}

function applyI18n() {
  const language = (S.boot && S.boot.ui && S.boot.ui.language) || "en";
  document.documentElement.lang = language;
  document.title = "TranslAIt";
  for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = t(node.dataset.i18n);
  for (const node of document.querySelectorAll("[data-i18n-title]")) node.title = t(node.dataset.i18nTitle);
  for (const node of document.querySelectorAll("[data-i18n-placeholder]")) node.placeholder = t(node.dataset.i18nPlaceholder);
  for (const node of document.querySelectorAll("[data-i18n-aria-label]")) node.setAttribute("aria-label", t(node.dataset.i18nAriaLabel));
}

function esc(value) {
  return String(value ?? "");
}

function notify(message, level = "info", { sticky = null, ms = 4200, key = "" } = {}) {
  const box = $("notifications");
  if (!box || !message) return null;
  if (key) {
    const old = box.querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (old) old.remove();
  }
  const item = el("div", `notice ${level}`);
  item.setAttribute("role", level === "error" ? "alert" : "status");
  if (key) item.dataset.key = key;
  item.append(el("span", "notice-text", String(message)));
  const close = el("button", "notice-close", "×");
  close.type = "button";
  close.setAttribute("aria-label", t("Dismiss notification"));
  close.addEventListener("click", () => item.remove());
  item.append(close);
  box.prepend(item);
  while (box.children.length > 3) box.lastElementChild.remove();
  if (sticky === null) sticky = level === "error" || level === "warning";
  if (!sticky) setTimeout(() => item.remove(), ms);
  return item;
}

function toast(message, isError = false, ms = 4200) {
  return notify(message, isError ? "error" : "success", { ms });
}

async function api(path, body) {
  const options = { method: body === undefined ? "GET" : "POST", headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    throw new Error(t("The local server is not reachable. Is app.py still running?"));
  }
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    throw new Error(t("The server answered {status} without JSON.", { status: response.status }));
  }
  if (!response.ok) {
    const failure = new Error(data && data.error ? data.error : t("The server answered {status}.", { status: response.status }));
    failure.data = data;
    throw failure;
  }
  return data;
}

/* ------------------------------------------------------------------ chrome */

function setFont(size) {
  const value = Math.max(11, Math.min(24, Number(size) || 15));
  document.documentElement.style.setProperty("--font-size", `${value}px`);
  localStorage.setItem("pairfree.font", String(value));
}

function currentFont() {
  return Number(localStorage.getItem("pairfree.font")) || (S.boot && S.boot.font_size) || 15;
}

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("pairfree.theme", theme);
}

function initTheme() {
  const saved = localStorage.getItem("pairfree.theme");
  if (saved) setTheme(saved);
  else setTheme(matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
}

function renderChrome() {
  const boot = S.boot;
  if (!boot) return;
  const project = boot.project || {};
  $("target-path").textContent = project.name || "";
  $("target-path").title = t("{name}\n{target}\nRules: {rules}\nSource: {source}", {
    name: project.name || "",
    target: project.target || "",
    rules: project.rules || "",
    source: project.source || "",
  });
  const progress = boot.progress || {};
  const total = Math.max(1, progress.total || 1);
  const done = (progress.translated || 0) + (progress.kept || 0) + (progress.skipped || 0);
  for (const key of ["translated", "kept", "skipped"]) {
    const count = progress[key] || 0;
    const segment = $(`progress-${key}`);
    segment.style.width = `${(count / total) * 100}%`;
    segment.style.minWidth = count > 0 ? "2px" : "0";
  }
  const progressLabel = $("progress-label");
  progressLabel.textContent = "";
  [
    ["translated", t("{count} translated", { count: progress.translated || 0 })],
    ["kept", t("{count} in English", { count: progress.kept || 0 })],
    ["skipped", t("{count} skipped", { count: progress.skipped || 0 })],
    ["pending", t("{count} left", { count: progress.pending || 0 })],
  ].forEach(([key, text], index) => {
    if (index) progressLabel.append(el("span", "legend-sep", " · "));
    progressLabel.append(el("span", `legend-${key}`, text));
  });
  progressLabel.title = t("{done} of {total} entries are decided", { done, total });
  const history = boot.history || {};
  $("undo-btn").disabled = !(history.undo > 0);
  $("redo-btn").disabled = !(history.redo > 0);
  const settings = boot.settings || {};
  $("ai-model").textContent = settings.rules_only ? t("rules only") : (settings.model || t("no model yet"));
  $("ai-mode").textContent = settings.rules_only ? t("no network") : (settings.endpoint || "");
  if (S.entry) {
    $("entry-status").textContent = `${S.entry.index + 1} / ${S.entry.total}`;
  }
}

function applyPayload(data) {
  if (!data) return;
  if (data.progress) S.boot.progress = data.progress;
  if (data.history) S.boot.history = data.history;
  if (data.file_problems) {
    S.boot.file_problems = data.file_problems;
    const box = $("notifications");
    const old = box && box.querySelector('[data-key="file-problems"]');
    if (old) old.remove();
    notifyFileProblems(data.file_problems);
  }
  if (data.entry) S.entry = data.entry;
  renderChrome();
}

/* ------------------------------------------------------------------ chat */

function chatLog() {
  return $("chat-log");
}

function addDivider(text) {
  const empty = chatLog().querySelector(".chat-empty");
  if (empty) empty.remove();
  const row = el("div", "chat-divider", text);
  chatLog().append(row);
  trimChat();
  return row;
}

function appendInline(parent, text) {
  const pattern = /(\*\*[^*\n]+\*\*|__[^_\n]+__|\*[^*\n]+\*|_[^_\n]+_|`[^`\n]+`)/g;
  let last = 0;
  let match;
  while ((match = pattern.exec(text))) {
    if (match.index > last) parent.append(document.createTextNode(text.slice(last, match.index)));
    const token = match[0];
    let node;
    if (token.startsWith("**") || token.startsWith("__")) {
      node = el("strong");
      node.textContent = token.slice(2, -2);
    } else if (token.startsWith("`")) {
      node = el("code");
      node.textContent = token.slice(1, -1);
    } else {
      node = el("em");
      node.textContent = token.slice(1, -1);
    }
    parent.append(node);
    last = match.index + token.length;
  }
  if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
  return parent;
}

function renderMarkdown(text) {
  const frag = document.createDocumentFragment();
  const lines = String(text ?? "").replace(/\r\n?/g, "\n").split("\n");
  let list = null;
  let listKind = "";
  let code = null;
  for (const line of lines) {
    if (/^\s*```/.test(line)) {
      if (code) {
        frag.append(code);
        code = null;
      } else {
        code = el("pre", "rich-code");
      }
      continue;
    }
    if (code) {
      code.textContent += (code.textContent ? "\n" : "") + line;
      continue;
    }
    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (bullet || numbered) {
      const kind = bullet ? "ul" : "ol";
      if (!list || listKind !== kind) {
        list = el(kind, "rich-list");
        frag.append(list);
        listKind = kind;
      }
      const item = el("li");
      appendInline(item, (bullet || numbered)[1]);
      list.append(item);
      continue;
    }
    list = null;
    listKind = "";
    const heading = line.match(/^\s*#{1,6}\s+(.*)$/);
    if (heading) {
      const headingEl = el("div", "rich-heading");
      appendInline(headingEl, heading[1]);
      frag.append(headingEl);
      continue;
    }
    const quote = line.match(/^\s*>\s?(.*)$/);
    if (quote) {
      const quoteEl = el("div", "rich-quote");
      appendInline(quoteEl, quote[1]);
      frag.append(quoteEl);
      continue;
    }
    if (!line.trim()) continue;
    const paragraph = el("div", "rich-p");
    appendInline(paragraph, line);
    frag.append(paragraph);
  }
  if (code) frag.append(code);
  return frag;
}

const SUGGESTION_KEYS = new Set(["", "_", "text", "string", "suggestion", "zero", "one", "two", "few", "many", "other"]);

function parseJsonObject(text) {
  let value = String(text ?? "").trim();
  if (!value) return null;
  value = value.replace(/^```[a-zA-Z0-9_-]*\s*/, "").replace(/\s*```$/, "").trim();
  const start = value.indexOf("{");
  const end = value.lastIndexOf("}");
  if (start < 0 || end <= start) return null;
  try {
    const parsed = JSON.parse(value.slice(start, end + 1));
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch (error) {
    return null;
  }
}

function stripSuggestionFormatting(value) {
  let text = String(value ?? "").trim();
  if (!text) return "";
  text = text
    .replace(/^(?:suggested(?:\s+(?:translation|text|version))?|correct(?:ed)?(?:\s+(?:translation|text|version))?|better(?:\s+(?:translation|text|version))?|translation|use)\s*:\s*/i, "")
    .trim();
  const pairs = [["**", "**"], ["__", "__"], ["~~", "~~"], ["*", "*"], ["_", "_"], ["`", "`"],
    ['"', '"'], ["'", "'"], ["«", "»"], ["“", "”"], ["‘", "’"]];
  let changed = true;
  while (changed && text) {
    changed = false;
    for (const [open, close] of pairs) {
      if (text.length > open.length + close.length && text.startsWith(open) && text.endsWith(close)) {
        text = text.slice(open.length, text.length - close.length).trim();
        changed = true;
      }
    }
  }
  return text;
}

function suggestionMapFromJson(parsed, depth = 0) {
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
  let source = null;
  if (parsed.suggestions && typeof parsed.suggestions === "object" && !Array.isArray(parsed.suggestions)) {
    source = parsed.suggestions;
  } else if (typeof parsed.suggestions === "string") {
    source = parseJsonObject(parsed.suggestions) || { "": parsed.suggestions };
  } else if (typeof parsed.suggestion === "string") {
    source = { "": parsed.suggestion };
  } else {
    const keys = Object.keys(parsed);
    const values = Object.values(parsed);
    if (keys.length && keys.every((key) => SUGGESTION_KEYS.has(key)) && values.every((value) => typeof value === "string")) {
      source = parsed;
    }
  }
  if (!source) return null;
  const out = {};
  for (const [key, raw] of Object.entries(source)) {
    if (typeof raw !== "string") continue;
    const clean = cleanSuggestionValue(raw, depth + 1);
    if (clean) out[key] = clean;
  }
  return Object.keys(out).length ? out : null;
}

function cleanSuggestionValue(value, depth = 0) {
  const text = stripSuggestionFormatting(value);
  if (!text || depth >= 3) return text;
  const parsed = parseJsonObject(text);
  if (!parsed) return text;
  const map = suggestionMapFromJson(parsed, depth + 1);
  if (map) {
    const values = Object.values(map);
    if (values.length === 1) return values[0];
  }
  return text;
}

function suggestionsFromText(text) {
  return suggestionMapFromJson(parseJsonObject(text));
}

function stripJsonSpan(text) {
  const value = String(text ?? "");
  const start = value.indexOf("{");
  const end = value.lastIndexOf("}");
  if (start < 0 || end <= start) return value.trim();
  let rest = value.slice(0, start) + value.slice(end + 1);
  rest = rest.replace(/```[a-zA-Z0-9_-]*/g, "").replace(/```/g, "");
  return rest.replace(/\s{2,}/g, " ").trim();
}

function extractNoteSuggestion(note) {
  const text = String(note ?? "").trim();
  if (!text) return "";
  const labeled = text.match(
    /(?:^|\n)\s*(?:suggested(?:\s+(?:translation|text|version))?|correct(?:ed)?(?:\s+(?:translation|text|version))?|better(?:\s+(?:translation|text|version))?|translation|use)\s*:\s*(.+)$/im
  );
  if (!labeled) return "";
  const rest = labeled[1].trim();
  const quoted = rest.match(
    /^(?:\*\*|__|\*|_)?\s*(?:"([^"\n]+)"|“([^”\n]+)”|«([^»\n]+)»|'([^'\n]+)'|`([^`\n]+)`)\s*(?:\*\*|__|\*|_)?/
  );
  const value = cleanSuggestionValue(quoted ? (quoted[1] || quoted[2] || quoted[3] || quoted[4] || quoted[5]) : rest);
  if (!value || value.length > 400 || value.endsWith(":")) return "";
  if (!quoted && /\b(should|would|could|see below|see above|translation|placeholder|entry|explanation|because)\b/i.test(value)) {
    return "";
  }
  return value;
}

function glossaryForms(term, spanish) {
  const forms = [];
  const proposed = String(term.spanish || "").trim();
  for (const form of term.forms || []) {
    let text = String(form || "").trim();
    if (!text) continue;
    if (proposed && spanish !== proposed) text = text.split(proposed).join(spanish);
    if (!forms.includes(text)) forms.push(text);
  }
  if (!forms.includes(spanish)) forms.unshift(spanish);
  return forms;
}

function glossaryProposal(term) {
  const block = el("div", "glossary-suggestion");
  block.append(el("div", "quantity", t("Glossary proposal")));
  const row = el("div", "glossary-proposal-row");
  row.append(el("span", "en", term.english));
  row.append(el("span", "arrow", "→"));
  const input = el("input", "glossary-spanish");
  input.type = "text";
  input.value = term.spanish;
  input.spellcheck = false;
  input.setAttribute("aria-label", t("Spanish word to use"));
  row.append(input);
  block.append(row);
  if (term.note) block.append(el("div", "note", term.note));
  const apply = el("button", "btn small", t("Use in glossary"));
  apply.type = "button";
  apply.addEventListener("click", async () => {
    const spanish = input.value.trim();
    if (!spanish) {
      toast(t("Type the word to use."), true);
      return;
    }
    apply.disabled = true;
    try {
      const data = await api("/api/glossary", {
        english: term.english,
        spanish,
        forms: glossaryForms(term, spanish),
        note: term.note || "",
      });
      S.rules = data.rules || S.rules;
      if (S.boot) {
        S.boot.rules = data.rules || S.boot.rules;
        if (S.boot.project && data.file) S.boot.project.rules = data.file;
      }
      if ($("search-view").value === "glossary") loadGlossary();
      toast(data.replaced
        ? t("Glossary updated: {english} → {spanish}.", { english: term.english, spanish })
        : t("Added to the glossary: {english} → {spanish}.", { english: term.english, spanish }));
      block.classList.add("applied");
      input.disabled = true;
      apply.textContent = t("In the glossary");
      runCheck(false, true);
    } catch (error) {
      toast(error.message, true);
      apply.disabled = false;
    }
  });
  block.append(apply);
  return block;
}

function addMessage({ role = "ai", tag = "", title = "", body = null, notes = [], suggestions = null, glossary = [], raw = "", reasoning = "", actions = [] }) {
  const owner = S.entry ? S.entry.name : "";
  const suggestionValues = {};
  const fromNotes = new Set();
  let supplied = suggestions;
  if (typeof supplied === "string") supplied = suggestionsFromText(supplied) || {};
  if (supplied && typeof supplied === "object" && !Array.isArray(supplied)) {
    for (const [key, value] of Object.entries(supplied)) {
      const clean = cleanSuggestionValue(value);
      if (clean) suggestionValues[key] = clean;
    }
  }
  const current = (document.querySelector("textarea.translation") || {}).value || "";
  const shownNotes = [];
  for (const note of notes || []) {
    const text = String(note ?? "");
    const fromJson = suggestionsFromText(text);
    if (fromJson) {
      for (const [key, value] of Object.entries(fromJson)) {
        if (!suggestionValues[key] && value !== current.trim()) {
          suggestionValues[key] = value;
          fromNotes.add(key);
        }
      }
      const rest = stripJsonSpan(text);
      if (rest) shownNotes.push(rest);
      continue;
    }
    if (S.entry && S.entry.kind === "string" && !suggestionValues[""]) {
      const candidate = extractNoteSuggestion(text);
      if (candidate && candidate !== current.trim() && !Object.values(suggestionValues).includes(candidate)) {
        suggestionValues[""] = candidate;
        fromNotes.add("");
      }
    }
    shownNotes.push(text);
  }
  const wrap = el("div", `msg ${role}`);
  const head = el("div", "msg-head");
  head.append(el("span", `tag ${role}`, tag || role));
  if (title) head.append(el("span", "", title));
  wrap.append(head);

  const empty = chatLog().querySelector(".chat-empty");
  if (empty) empty.remove();
  if (!chatLog().querySelector(".msg") && S.entry) {
    addDivider(t("Entry {index} / {total} · {name}", { index: S.entry.index + 1, total: S.entry.total, name: S.entry.name }));
    S.lastEntryName = S.entry.name;
  }
  const bodyEl = el("div", "msg-body");
  if (body instanceof Node) bodyEl.append(body);
  else if (body) {
    if (role === "ai") bodyEl.append(renderMarkdown(body));
    else bodyEl.textContent = body;
  }
  if (shownNotes.length) {
    const list = el("ul");
    for (const note of shownNotes) {
      const item = el("li");
      appendInline(item, String(note));
      list.append(item);
    }
    bodyEl.append(list);
  }
  const suggestionEntries = Object.entries(suggestionValues);
  if (suggestionEntries.length) {
    for (const [key, value] of suggestionEntries) {
      const block = el("div", "suggestion");
      let label = key === "" ? t("suggested text") : t("suggested {form}", { form: key });
      if (fromNotes.has(key)) label += t(" (from the notes)");
      block.append(el("div", "quantity", label));
      block.append(el("div", "", value));
      const apply = el("button", "btn small", t("Apply this"));
      apply.type = "button";
      apply.addEventListener("click", () => applySuggestions({ [key]: value }, owner));
      block.append(apply);
      bodyEl.append(block);
    }
  }
  if (Array.isArray(glossary) && glossary.length) {
    for (const term of glossary) bodyEl.append(glossaryProposal(term));
  }
  if (reasoning) {
    const details = el("details");
    details.append(el("summary", "", t("Reasoning")));
    details.append(el("pre", "", reasoning));
    bodyEl.append(details);
  }
  if (raw) {
    const details = el("details");
    details.append(el("summary", "", t("Raw answer")));
    const pre = el("pre", "", raw);
    details.append(pre);
    bodyEl.append(details);
  }
  wrap.append(bodyEl);

  const row = el("div", "msg-actions");
  if (suggestionEntries.length) {
    const all = el("button", "btn small primary", t("Apply suggestions"));
    all.type = "button";
    all.addEventListener("click", () => applySuggestions(suggestionValues, owner));
    row.append(all);
    row.append(el("span", "hint", t("Alt+A applies the last suggestion")));
    S.lastSuggestion = suggestionValues;
  }
  for (const action of actions) {
    if (!action) continue;
    const button = el("button", `btn small ${action.className || ""}`, action.label);
    button.type = "button";
    button.addEventListener("click", action.run);
    row.append(button);
  }
  if (row.children.length) wrap.append(row);

  chatLog().append(wrap);
  trimChat();
  wrap.scrollIntoView({ block: "nearest" });
  return wrap;
}

function trimChat() {
  const log = chatLog();
  while (log.querySelectorAll(".msg, .chat-divider").length > 90) {
    const first = log.querySelector(".msg, .chat-divider");
    if (!first) break;
    first.remove();
  }
}

function showWorking(label) {
  const old = $("working");
  if (old) old.remove();
  const wrap = el("div", "working");
  wrap.id = "working";
  const head = el("div", "msg-head");
  head.append(el("span", "tag ai", "app"), el("span", "", label));
  const body = el("div", "msg-body typing");
  body.setAttribute("aria-label", label);
  for (let i = 0; i < 3; i += 1) body.append(el("span", "dot"));
  wrap.append(head, body);
  chatLog().append(wrap);
  wrap.scrollIntoView({ block: "nearest" });
  S.workingAt = performance.now();
  return wrap;
}

function hideWorking(node, minimum = 420) {
  if (!node) return;
  const shown = performance.now() - (S.workingAt || 0);
  setTimeout(() => node.remove(), Math.max(0, minimum - shown));
}

function clearChat(reanchor = true) {
  chatLog().innerHTML = S.emptyChat || "";
  S.lastEntryName = null;
  S.turns = [];
  S.lastSuggestion = null;
}

async function askQuestion() {
  const input = $("ask-input");
  if (!input || !S.entry) return;
  const question = input.value.trim();
  if (!question) return;
  if (S.settings && S.settings.rules_only) {
    notify(t("Rules-only mode is on. Turn it off in Settings to ask the model."), "warning", { key: "rules-only" });
    return;
  }
  const name = S.entry.name;
  const history = S.turns.slice(-6);
  input.value = "";
  addMessage({ role: "you", tag: t("You"), title: t("You"), body: question });
  const pending = addMessage({ role: "ai", tag: t("Thinking"), title: t("Model"), body: t("Thinking…") });
  const send = $("ask-send");
  if (send) send.disabled = true;
  try {
    const data = await api("/api/ask", { name, question, texts: gatherTexts(), history });
    pending.remove();
    if (!S.entry || S.entry.name !== name) return;
    addMessage({ role: "ai", tag: t("Model"), title: data.model || t("model"), body: data.answer, reasoning: data.reasoning || "" });
    S.turns.push({ role: "user", content: question }, { role: "assistant", content: data.answer });
    if (S.turns.length > 16) S.turns = S.turns.slice(-16);
  } catch (error) {
    pending.remove();
    if (!S.entry || S.entry.name !== name) return;
    notify(t("{message} Check that the endpoint in Settings has a model loaded.", { message: error.message }), "error", { sticky: true, key: "ask-error" });
  } finally {
    if (send) send.disabled = false;
    input.focus();
  }
}

function issueNode(issue) {
  const row = el("div", `issue ${issue.level || "info"}`);
  row.append(el("span", "dot"));
  const text = el("div", "text");
  text.append(el("div", "", issue.message || issue.code || t("check")));
  if (issue.fixes && issue.fixes.length) {
    const fix = el("button", "btn small fix", t("Apply fix"));
    fix.type = "button";
    fix.addEventListener("click", () => applyFixes(issue.fixes, issue.form));
    text.append(fix);
  }
  row.append(text);
  return row;
}

function issuesNode(issues, fileProblems = []) {
  const box = el("div", "issues");
  const order = { error: 0, warning: 1, info: 2 };
  const sorted = [...(issues || [])].sort((a, b) => (order[a.level] ?? 3) - (order[b.level] ?? 3));
  for (const issue of sorted) box.append(issueNode(issue));
  for (const problem of fileProblems || []) {
    box.append(issueNode({ level: "error", code: "file", message: problem }));
  }
  if (!box.children.length) {
    const ok = el("div", "issue info");
    ok.append(el("span", "dot"));
    ok.append(el("div", "text", t("No local problems found.")));
    box.append(ok);
  }
  return box;
}

function startEntry(entry, force = false) {
  if (!entry) return;
  const changed = entry.name !== S.lastEntryName;
  if (changed) {
    S.lastEntryName = entry.name;
    S.turns = [];
    S.lastSuggestion = null;
    S.lastIssueSignature = "";
    if (chatLog().querySelector(".msg")) {
      addDivider(t("Entry {index} / {total} · {name}", { index: entry.index + 1, total: entry.total, name: entry.name }));
    }
    const caption = $("entry-caption");
    if (caption) caption.textContent = `${entry.index + 1} / ${entry.total} · ${entry.name}`;
    const stale = $("notifications") && $("notifications").querySelector('[data-key="entry-issues"]');
    if (stale) stale.remove();
  }
  renderEntry();
  maybeNotifyIssues(entry.name, entry.issues || []);
  maybePrefill(entry);
}

function notifyFileProblems(problems) {
  if (!problems || !problems.length) return;
  notify(
    t("The repository checker reports {count} problem(s) in the target file. The details are shown under the Spanish text.", { count: problems.length }),
    "error",
    { sticky: true, key: "file-problems" }
  );
}

/* ------------------------------------------------------------------ editor */

function textareaFor(quantity) {
  if (quantity === null || quantity === undefined) quantity = "";
  const direct = document.querySelector(`textarea.translation[data-q="${CSS.escape(String(quantity))}"]`);
  if (direct) return direct;
  return document.querySelector("textarea.translation");
}

function focusTranslation(quantity = null, selection = null) {
  const area = quantity === null || quantity === undefined
    ? document.querySelector("textarea.translation")
    : textareaFor(quantity);
  if (!area) return;
  area.focus();
  const length = area.value.length;
  if (selection) {
    const start = Math.max(0, Math.min(selection.start, length));
    const end = Math.max(0, Math.min(selection.end, length));
    area.setSelectionRange(start, end);
  } else {
    area.setSelectionRange(length, length);
  }
}

function fit(textarea) {
  textarea.style.height = "auto";
  const height = Math.min(420, Math.max(56, textarea.scrollHeight + 2));
  textarea.style.height = `${height}px`;
}

function markChanged() {
  let dirty = false;
  let written = false;
  for (const area of document.querySelectorAll("textarea.translation")) {
    const original = S.entryValues[area.dataset.q] ?? "";
    const changed = area.value !== original;
    area.classList.toggle("changed", changed);
    if (changed) dirty = true;
    if (area.value.trim()) written = true;
  }
  const hint = $("translation-hint");
  if (hint) hint.hidden = written;
  const note = $("save-note");
  if (note) note.textContent = dirty
    ? t("Unsaved changes. Enter reviews; Ctrl+Enter saves and goes on; Ctrl+Shift+Enter saves and stays.")
    : t("Enter review · Ctrl+Enter save & next · Ctrl+Shift+Enter save & stay · Alt+Z undo");
  return dirty;
}

function isDirty() {
  for (const area of document.querySelectorAll("textarea.translation")) {
    if (area.value !== (S.entryValues[area.dataset.q] ?? "")) return true;
  }
  return false;
}

function maybeDiscard() {
  if (!isDirty()) return true;
  return confirm(t("This entry has unsaved changes. Discard them?"));
}

function gatherTexts() {
  const texts = {};
  for (const area of document.querySelectorAll("textarea.translation")) {
    texts[area.dataset.q] = area.value;
  }
  return texts;
}

/* ------------------------------------------------------------------ AI pre-fill */

function applyPrefill(name, forms) {
  if (!S.entry || S.entry.name !== name) return "stale";
  let filled = false;
  let open = false;
  for (const area of document.querySelectorAll("textarea.translation")) {
    const draft = forms[area.dataset.q || ""];
    const usable = typeof draft === "string" && !!draft.trim();
    if ((area.value || "").trim()) continue;
    open = true;
    if (!usable) continue;
    area.value = draft;
    fit(area);
    filled = true;
  }
  if (filled) {
    markChanged();
    scheduleCheck();
    return "filled";
  }
  return open ? "none" : "skipped";
}

function restorePrefillHint(idleText, wasHidden) {
  const hint = $("translation-hint");
  if (!hint) return;
  hint.textContent = idleText;
  hint.hidden = wasHidden;
}

function maybePrefill(entry) {
  const settings = S.settings || {};
  if (!settings.ai_prefill || settings.rules_only) return;
  if (!entry || !Array.isArray(entry.forms)) return;
  if (entry.status === "kept" || entry.status === "skipped") return;
  if (!entry.forms.some((form) => !(form.spanish || "").trim())) return;
  const name = entry.name;
  const hint = $("translation-hint");
  const idleText = hint ? hint.textContent : "";
  const wasHidden = hint ? hint.hidden : true;
  if (hint) {
    hint.hidden = false;
    hint.textContent = t("Drafting a translation with the model…");
  }
  api("/api/translate", { name })
    .then((data) => {
      if (!S.entry || S.entry.name !== name) return;
      const result = applyPrefill(name, data.forms || {});
      const live = $("translation-hint");
      if (result === "filled") {
        if (live) live.textContent = idleText;  // markChanged already hid it
        return;
      }
      restorePrefillHint(idleText, wasHidden);
      if (result === "none") notify(t("The model returned no usable translation for this entry."), "warning", { key: "prefill" });
    })
    .catch((error) => {
      if (!S.entry || S.entry.name !== name) return;
      restorePrefillHint(idleText, wasHidden);
      notify(t("Could not draft a translation: {error}", { error: error.message }), "warning", { key: "prefill" });
    });
}

function insertEnglishPlaceholders(entry, target = null, silentNoop = false) {
  const areas = [...document.querySelectorAll("textarea.translation")];
  if (!areas.length) return false;
  const preferred = target && areas.includes(target)
    ? target
    : (S.lastArea && areas.includes(S.lastArea) ? S.lastArea : null);
  const chosen = preferred ? [preferred] : areas;
  const inserted = [];
  let hadPlaceholders = false;
  for (const area of chosen) {
    const form = entry.forms.find((candidate) => (candidate.quantity || "") === (area.dataset.q || "")) || entry.forms[0];
    const tokens = (form && form.placeholders) || [];
    if (tokens.length) hadPlaceholders = true;
    const seen = new Map();
    const missing = [];
    for (const token of tokens) {
      const already = seen.get(token) || 0;
      const present = area.value.split(token).length - 1;
      if (present <= already) missing.push(token);
      else seen.set(token, already + 1);
    }
    if (!missing.length) continue;
    let start = area.selectionStart ?? area.value.length;
    let end = area.selectionEnd ?? start;
    if (area !== preferred && !target) {
      start = area.value.length;
      end = start;
    }
    let text = missing.join(" ");
    if (start > 0 && !/\s$/.test(area.value.slice(0, start))) text = ` ${text}`;
    if (end < area.value.length && !/^[\s.,;:!?)\]]/.test(area.value.slice(end))) text += " ";
    area.setRangeText(text, start, end, "end");
    fit(area);
    inserted.push(...missing);
  }
  if (!inserted.length) {
    if (!silentNoop) {
      toast(hadPlaceholders ? t("The Spanish text already has every English placeholder.") : t("This entry has no English placeholders."));
    }
    return false;
  }
  markChanged();
  scheduleCheck();
  const unique = [...new Set(inserted)];
  toast(unique.length === 1
    ? t("Placeholder inserted: {tokens}.", { tokens: unique.join(", ") })
    : t("Placeholders inserted: {tokens}.", { tokens: unique.join(", ") }));
  return true;
}

function renderEntry() {
  const entry = S.entry;
  const editor = $("editor");
  if (!entry) {
    editor.replaceChildren(el("div", "empty-state", t("No entry.")));
    const foot = $("editor-foot");
    if (foot) foot.innerHTML = "";
    return;
  }
  editor.innerHTML = "";
  S.entryValues = {};
  for (const form of entry.forms) S.entryValues[form.quantity] = form.spanish;

  const head = el("div", "entry-head");
  head.append(el("span", "entry-index", `${entry.index + 1} / ${entry.total}`));
  const badge = el("span", `badge ${entry.status}`, statusLabel(entry.status));
  head.append(badge);
  head.append(el("span", "entry-name", entry.name));
  const copyName = el("button", "btn ghost small", t("Copy name"));
  copyName.type = "button";
  copyName.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(entry.name);
      toast(t("Entry name copied."));
    } catch (error) {
      toast(entry.name, false, 6000);
    }
  });
  head.append(copyName);
  editor.append(head);

  const contextText = entry.comment && entry.comment !== entry.section ? entry.comment : (entry.section || entry.comment || "");
  if (contextText) editor.append(el("div", "context", contextText));

  const englishField = el("div", "field");
  englishField.append(el("label", "", entry.kind === "plurals" ? t("English (plural forms)") : t("English")));
  const englishBox = el("div", "english");
  for (const form of entry.forms) {
    const wrap = el("div", "form");
    if (entry.kind === "plurals" || form.extra) {
      wrap.append(el("div", "quantity", form.extra ? t("extra form: {form}", { form: form.quantity }) : form.quantity));
    }
    wrap.append(el("div", "", form.english || t("(empty)")));
    if (form.placeholders && form.placeholders.length) {
      const chips = el("div", "placeholders");
      for (const placeholder of form.placeholders) chips.append(el("span", "chip", placeholder));
      wrap.append(chips);
    }
    englishBox.append(wrap);
  }
  englishField.append(englishBox);
  editor.append(englishField);

  if (entry.help) {
    const help = entry.help;
    const uiLocale = (S.boot && S.boot.ui && S.boot.ui.language) || "en";
    const helpName = help.label || languageName(help.code, uiLocale);
    const helpField = el("div", "field");
    helpField.append(el("label", "", t("Translation help: {language}", { language: helpName })));
    const helpBox = el("div", "english help-translation");
    const helpForms = help.forms || {};
    if (!help.found) {
      helpBox.classList.add("empty");
      helpBox.textContent = t("Not translated in {language}.", { language: helpName });
    } else {
      for (const form of entry.forms) {
        if (form.extra && !helpForms[form.quantity]) continue;
        const wrap = el("div", "form");
        if (entry.kind === "plurals" || form.extra) {
          wrap.append(el("div", "quantity", form.extra ? t("extra form: {form}", { form: form.quantity }) : form.quantity));
        }
        wrap.append(el("div", "", helpForms[form.quantity] || t("(empty)")));
        helpBox.append(wrap);
      }
      if (!helpBox.childElementCount) {
        helpBox.classList.add("empty");
        helpBox.textContent = t("Not translated in {language}.", { language: helpName });
      }
    }
    helpField.append(helpBox);
    editor.append(helpField);
  }

  const spanishField = el("div", "field");
  spanishField.append(el("label", "", entry.kind === "plurals" ? t("Spanish (plural forms)") : t("Spanish")));
  for (const form of entry.forms) {
    const wrap = el("div", "translation-form");
    if (entry.kind === "plurals" || form.extra) {
      wrap.append(el("div", "quantity", form.extra ? t("extra form: {form}", { form: form.quantity }) : form.quantity));
    }
    const area = el("textarea", "translation");
    area.dataset.q = form.quantity;
    area.rows = 1;
    area.value = form.spanish || "";
    area.spellcheck = true;
    area.lang = (S.boot && S.boot.rules && S.boot.rules.locale) || "es";
    area.placeholder = form.english ? t("Translate: {text}", { text: form.english }) : t("Spanish text…");
    area.addEventListener("focus", () => { S.lastArea = area; });
    area.addEventListener("input", () => {
      fit(area);
      markChanged();
      scheduleCheck();
    });
    area.addEventListener("keydown", (event) => {
      if (event.isComposing) return;
      if (event.key === "Tab" && !event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey) {
        if (insertEnglishPlaceholders(entry, area, true)) event.preventDefault();
        return;
      }
      if (event.key !== "Enter") return;
      if (event.ctrlKey || event.metaKey) {
        event.preventDefault();
        save(event.shiftKey);
        return;
      }
      if (!event.shiftKey && !event.altKey) {
        event.preventDefault();
        runCheck(true);
      }
    });
    wrap.append(area);
    spanishField.append(wrap);
  }
  const written = entry.forms.some((form) => (form.spanish || "").trim());
  const hint = el("div", "translation-hint", t("Not translated yet. Local checks run as soon as there is text."));
  hint.id = "translation-hint";
  hint.hidden = written;
  spanishField.append(hint);
  editor.append(spanishField);

  const localIssues = entry.issues || [];
  const withFile = issuesNode(localIssues, entry.file_problems || []);
  withFile.id = "live-issues";
  if (!written && !(entry.file_problems || []).length) withFile.hidden = true;
  editor.append(withFile);

  const actions = el("div", "actions");
  const saveNext = el("button", "btn primary", t("Save & next"));
  saveNext.type = "button";
  saveNext.title = t("Save, check and go to the next undecided entry (Ctrl+Enter)");
  saveNext.append(el("kbd", "", "Ctrl+Enter"));
  saveNext.addEventListener("click", () => save(false));
  actions.append(saveNext);

  const saveStay = el("button", "btn", t("Save & stay"));
  saveStay.type = "button";
  saveStay.title = t("Save this entry and stay on it (Ctrl+Shift+Enter)");
  saveStay.append(el("kbd", "", "Ctrl+Shift+Enter"));
  saveStay.addEventListener("click", () => save(true));
  actions.append(saveStay);

  const review = el("button", "btn", t("Review with AI"));
  review.type = "button";
  review.id = "review-ai";
  review.title = t("Local checks and the model for this entry (Enter in the text box, or Alt+R)");
  review.append(el("kbd", "", "Enter"));
  review.addEventListener("click", () => runCheck(true));
  actions.append(review);

  const copyEnglish = el("button", "btn ghost", t("Copy placeholders"));
  copyEnglish.type = "button";
  copyEnglish.title = t("Insert the English placeholders this Spanish text is missing (Tab)");
  copyEnglish.append(el("kbd", "", "Tab"));
  copyEnglish.addEventListener("click", () => insertEnglishPlaceholders(entry));
  actions.append(copyEnglish);

  actions.append(el("span", "grow"));

  const prev = el("button", "btn ghost small", t("← Previous"));
  prev.type = "button";
  prev.title = t("Previous entry (Alt+P)");
  prev.disabled = !entry.has_previous;
  prev.addEventListener("click", () => goRelative(-1));
  actions.append(prev);

  const next = el("button", "btn ghost small", t("Next →"));
  next.type = "button";
  next.title = t("Next entry (Alt+N)");
  next.disabled = !entry.has_next;
  next.addEventListener("click", () => goRelative(1));
  actions.append(next);

  const skip = el("button", "btn ghost small", t("Skip"));
  skip.type = "button";
  skip.title = t("Skip this entry for now (Alt+S)");
  skip.addEventListener("click", () => skipEntry());
  actions.append(skip);

  const keep = el("button", "btn ghost small", t("Keep English"));
  keep.type = "button";
  keep.title = t("Leave this entry out so it shows the English text (Alt+K)");
  keep.addEventListener("click", () => keepEntry());
  actions.append(keep);

  const nextSkipped = el("button", "btn ghost small", t("Next skipped"));
  nextSkipped.type = "button";
  nextSkipped.title = t("Open the next skipped entry, wrapping around (Alt+J)");
  nextSkipped.addEventListener("click", jumpSkipped);
  actions.append(nextSkipped);

  const foot = $("editor-foot");
  foot.innerHTML = "";
  foot.append(actions);

  const note = el("div", "save-note", t("Enter review · Ctrl+Enter save & next · Ctrl+Shift+Enter save & stay · Alt+Z undo"));
  note.id = "save-note";
  foot.append(note);

  for (const area of document.querySelectorAll("textarea.translation")) fit(area);
  renderChrome();
}

function setEntryIssues(issues, fileProblems) {
  const container = $("live-issues");
  if (!container) return;
  const fresh = issuesNode(issues || [], fileProblems || []);
  fresh.id = "live-issues";
  container.replaceWith(fresh);
}

function scheduleCheck() {
  clearTimeout(S.checkTimer);
  S.checkTimer = setTimeout(() => runCheck(false, true), 550);
}

/* ------------------------------------------------------------------ actions */

async function save(stay) {
  if (!S.entry || S.busy) return;
  const active = document.activeElement;
  const activeArea = active && active.matches && active.matches("textarea.translation") ? active : null;
  const activeQuantity = activeArea ? activeArea.dataset.q : null;
  const activeSelection = activeArea
    ? { start: activeArea.selectionStart, end: activeArea.selectionEnd }
    : null;
  S.busy = true;
  try {
    const data = await api("/api/save", { name: S.entry.name, texts: gatherTexts(), stay: !!stay });
    if (!data.ok) {
      if (data.entry) {
        S.entry.issues = data.issues || [];
        setEntryIssues(S.entry.issues, S.entry.file_problems);
      }
      toast(data.error || t("The entry has errors; it was not saved."), true);
      return;
    }
    const previous = S.entry.name;
    applyPayload(data);
    if (stay) {
      renderEntry();
      focusTranslation(activeQuantity, activeSelection);
    } else {
      startEntry(S.entry, true);
      focusTranslation();
    }
    toast(t("Saved {name}.", { name: previous }));
  } catch (error) {
    toast(error.message, true);
  } finally {
    S.busy = false;
  }
}

async function keepEntry() {
  if (!S.entry || S.busy || !maybeDiscard()) return;
  S.busy = true;
  try {
    const data = await api("/api/keep", { name: S.entry.name });
    if (!data.ok) {
      toast(data.error || t("Could not keep the entry."), true);
      return;
    }
    const name = S.entry.name;
    applyPayload(data);
    startEntry(S.entry, true);
    toast(t("{name} will show in English.", { name }));
  } catch (error) {
    toast(error.message, true);
  } finally {
    S.busy = false;
  }
}

async function skipEntry() {
  if (!S.entry || S.busy || !maybeDiscard()) return;
  S.busy = true;
  try {
    const data = await api("/api/skip", { name: S.entry.name });
    if (!data.ok) {
      toast(data.error || t("Could not skip the entry."), true);
      return;
    }
    const name = S.entry.name;
    applyPayload(data);
    startEntry(S.entry, true);
    toast(t("{name} skipped.", { name }));
  } catch (error) {
    toast(error.message, true);
  } finally {
    S.busy = false;
  }
}

async function jumpSkipped() {
  if (S.busy) return;
  try {
    const data = await api("/api/search?q=&scope=all&status=skipped&limit=200");
    const results = data.results || [];
    if (!results.length) {
      toast(t("No {status} entries.", { status: statusLabel("skipped") }));
      return;
    }
    const current = S.entry ? S.entry.index : -1;
    const next = results.find((result) => result.index > current);
    await gotoEntry({ name: (next || results[0]).name });
  } catch (error) {
    toast(error.message, true);
  }
}

async function undo() {
  if (S.busy) return;
  S.busy = true;
  try {
    const data = await api("/api/undo", {});
    if (!data.ok) {
      toast(data.error || t("Nothing to undo."));
      return;
    }
    applyPayload(data);
    startEntry(S.entry, true);
    toast(t("Undid {action} on {name}.", { action: data.action || t("the last action"), name: data.name }));
  } catch (error) {
    toast(error.message, true);
  } finally {
    S.busy = false;
  }
}

async function redo() {
  if (S.busy) return;
  S.busy = true;
  try {
    const data = await api("/api/redo", {});
    if (!data.ok) {
      toast(data.error || t("Nothing to redo."));
      return;
    }
    applyPayload(data);
    startEntry(S.entry, true);
    toast(t("Redid {action} on {name}.", { action: data.action || t("the action"), name: data.name }));
  } catch (error) {
    toast(error.message, true);
  } finally {
    S.busy = false;
  }
}

async function goRelative(delta) {
  if (!S.entry || S.busy) return;
  if (!maybeDiscard()) return;
  const index = S.entry.index + delta;
  if (index < 0 || index >= S.entry.total) return;
  await gotoEntry({ index });
}

async function gotoEntry(payload) {
  if (S.busy) return;
  if (!maybeDiscard()) return;
  S.busy = true;
  try {
    const data = await api("/api/goto", payload);
    if (!data.ok) {
      toast(data.error || t("Could not open that entry."), true);
      return;
    }
    applyPayload(data);
    startEntry(S.entry, true);
    document.getElementById("editor").scrollTop = 0;
    const first = document.querySelector("textarea.translation");
    if (first) first.focus();
  } catch (error) {
    toast(error.message, true);
  } finally {
    S.busy = false;
  }
}

function maybeNotifyIssues(name, issues) {
  const errors = (issues || []).filter((issue) => issue.level === "error");
  const messages = errors.map((issue) => issue.message);
  const signature = JSON.stringify(messages);
  if (signature === S.lastIssueSignature) return;
  S.lastIssueSignature = signature;
  const box = $("notifications");
  const old = box && box.querySelector('[data-key="entry-issues"]');
  if (!errors.length) {
    if (old) old.remove();
    return;
  }
  const shown = [...new Set(messages.map((message) => message.replace(/\.$/, "")))].slice(0, 3).join(" ");
  const more = messages.length > 3 ? t(" (+{count} more)", { count: messages.length - 3 }) : "";
  notify(`${shown}${more}`, "error", { sticky: true, key: "entry-issues" });
}

async function runCheck(useAi, quiet = false) {
  if (!S.entry) return;
  if (useAi && S.settings && S.settings.rules_only) {
    notify(t("Rules-only mode is on in Settings, so no model was asked."), "warning", { key: "rules-only" });
    useAi = false;
  }
  if (useAi && S.reviewing) {
    notify(t("A review is still running. Wait for it to finish."), "info", { ms: 2500 });
    return;
  }
  const targetName = S.entry.name;
  const button = $("review-ai");
  let pending = null;
  if (useAi) {
    S.reviewing = true;
    pending = addMessage({ role: "ai", tag: t("Thinking"), title: t("Model"), body: t("Thinking…") });
  }
  if (button) button.disabled = useAi;
  try {
    const answer = await api("/api/review", { name: S.entry.name, texts: gatherTexts(), use_ai: !!useAi });
    if (!S.entry || S.entry.name !== targetName) {
      if (useAi) {
        notify(
          t("The review of {name} finished after you moved to another entry, so it was dropped. Open {name} and review it again.", { name: targetName }),
          "info",
          { ms: 8000 }
        );
      }
      return;
    }
    const local = answer.local || {};
    const blank = Object.values(gatherTexts()).every((text) => !String(text).trim());
    S.entry.issues = blank ? [] : (local.issues || []);
    setEntryIssues(S.entry.issues, S.entry.file_problems);
    if (blank) {
      const live = $("live-issues");
      if (live) live.hidden = true;
    }
    maybeNotifyIssues(S.entry.name, S.entry.issues);
    if (useAi) {
      if (answer.ai_error) {
        notify(
          t("The model did not answer. {error} Is your AI server running with a model available? Check Settings.", { error: answer.ai_error }),
          "error",
          { sticky: true, key: "model-error" }
        );
      } else if (answer.ai) {
        const ai = answer.ai;
        const suggestions = ai.suggestions || {};
        const glossary = ai.glossary_suggestions || [];
        const notes = ai.notes || [];
        const verdict = ai.verdict || t("unclear");
        const noChanges = !Object.keys(suggestions).length && !glossary.length;
        const allGood = verdict === "ok" && noChanges && !notes.length;
        addMessage({
          role: "ai",
          tag: t("Model"),
          title: `${ai.model || t("model")} · ${verdict}`,
          body: allGood ? t("The model found no change to make.") : null,
          notes,
          suggestions,
          glossary,
          raw: ai.raw || "",
        });
        if (noChanges && verdict === "ok") {
          notify(t("The model found no change to make."), "success", { ms: 3000 });
          await save(false);
        }
      }
    }
  } catch (error) {
    toast(error.message, true);
  } finally {
    if (pending) pending.remove();
    S.reviewing = false;
    if (button) button.disabled = false;
  }
}

function replacePreservingCase(text, find, replace, ignoreCase) {
  if (!find) return text;
  const escaped = find.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const regex = new RegExp(escaped, ignoreCase ? "gi" : "g");
  return text.replace(regex, (match) => {
    if (!replace) return "";
    const first = match.charAt(0);
    if (first && first === first.toUpperCase() && first !== first.toLowerCase()) {
      return replace.charAt(0).toUpperCase() + replace.slice(1);
    }
    return replace;
  });
}

function applyFixes(fixes, form) {
  const area = textareaFor(form);
  if (!area) return;
  let value = area.value;
  for (const fix of fixes || []) {
    value = replacePreservingCase(value, fix.find, fix.replace, fix.ignore_case !== false);
  }
  area.value = value;
  fit(area);
  markChanged();
  scheduleCheck();
  area.focus();
  toast(t("Fix applied. Review the sentence before saving."));
}

function applySuggestions(suggestions, owner = "") {
  if (!suggestions) return;
  if (owner && S.entry && S.entry.name !== owner) {
    toast(t("That suggestion is for {name}. Open that entry before applying it.", { name: owner }), true);
    return;
  }
  let applied = 0;
  const entries = Object.entries(suggestions)
    .map(([key, value]) => [key, cleanSuggestionValue(value)])
    .filter(([, value]) => value);
  if (!entries.length) return;
  const areas = [...document.querySelectorAll("textarea.translation")];
  for (const [key, value] of entries) {
    let area = areas.find((candidate) => candidate.dataset.q === key);
    if (!area && (key === "" || key === "_" || key === "text" || key === "suggestion")) {
      area = areas[0];
    }
    if (!area && areas.length === 1) area = areas[0];
    if (!area) continue;
    area.value = value;
    fit(area);
    applied += 1;
  }
  markChanged();
  scheduleCheck();
  if (applied) {
    const first = document.querySelector("textarea.translation");
    if (first) first.focus();
    toast(applied === 1
      ? t("{count} suggestion applied. Review and edit before saving.", { count: applied })
      : t("{count} suggestions applied. Review and edit before saving.", { count: applied }));
  } else {
    toast(t("The suggestion did not match a form in this entry."), true);
  }
}

/* ------------------------------------------------------------------ review all */

function reviewAllOpen() {
  return $("review-all-modal").classList.contains("open");
}

function reviewKindLabel(kind) {
  if (kind === "spelling") return t("spelling");
  if (kind === "grammar") return t("grammar");
  if (kind === "consistency") return t("consistency");
  if (kind === "wording") return t("wording");
  if (kind === "punctuation") return t("punctuation");
  return t("other");
}

function allReviewChanges(snapshot = S.reviewAll) {
  const out = [];
  for (const group of (snapshot && snapshot.groups) || []) {
    for (const change of group.changes || []) {
      out.push({ ...change, name: group.name });
    }
  }
  return out;
}

function activeReviewChanges(snapshot = S.reviewAll) {
  return allReviewChanges(snapshot).filter((change) => !change.hidden);
}

function selectedReviewChanges() {
  return activeReviewChanges().filter((change) => !S.reviewAllUnselected.has(String(change.id)));
}

function updateReviewAllButtons() {
  const status = S.reviewAll && S.reviewAll.status;
  const running = status === "running";
  const changes = activeReviewChanges();
  const hiddenCount = (S.reviewAll && S.reviewAll.hidden_count) || 0;
  const selected = changes.filter((change) => !S.reviewAllUnselected.has(String(change.id)));
  const cancel = $("review-all-cancel");
  const start = $("review-all-start");
  const apply = $("review-all-apply");
  const selectAllWrap = $("review-all-select-all-wrap");
  const selectAll = $("review-all-select-all");
  const showHiddenWrap = $("review-all-show-hidden-wrap");
  const showHidden = $("review-all-show-hidden");
  const showHiddenLabel = $("review-all-show-hidden-label");
  if (!cancel || !start || !apply || !selectAllWrap || !selectAll) return;
  cancel.hidden = !running;
  cancel.disabled = S.reviewAllBusy;
  start.hidden = running;
  start.disabled = S.reviewAllBusy || running;
  apply.disabled = S.reviewAllBusy || running || !selected.length;
  apply.textContent = selected.length
    ? t("Accept selected ({count})", { count: selected.length })
    : t("Accept selected");
  selectAllWrap.hidden = !changes.length;
  selectAll.disabled = S.reviewAllBusy;
  selectAll.checked = changes.length > 0 && selected.length === changes.length;
  selectAll.indeterminate = selected.length > 0 && selected.length < changes.length;
  if (showHiddenWrap && showHidden && showHiddenLabel) {
    showHiddenWrap.hidden = hiddenCount <= 0;
    showHidden.checked = S.reviewAllShowHidden;
    showHidden.disabled = S.reviewAllBusy;
    showHiddenLabel.textContent = t("Show hidden ({count})", { count: hiddenCount });
  }
}

function reviewTextWithMark(text, start, length, className) {
  const span = el("span", "review-text");
  if (start < 0 || length <= 0) {
    span.textContent = text;
    return span;
  }
  span.append(document.createTextNode(text.slice(0, start)));
  span.append(el("mark", className, text.slice(start, start + length)));
  span.append(document.createTextNode(text.slice(start + length)));
  return span;
}

function reviewSentenceLine(label, node) {
  const line = el("div", "review-sentence");
  line.append(el("span", "review-label", label));
  line.append(node);
  return line;
}

function reviewChangeNode(group, change) {
  const id = String(change.id);
  const hidden = Boolean(change.hidden);
  const row = el("div", "review-change");
  if (hidden) row.classList.add("hidden-change");
  const error = S.reviewAllRejected[id];
  if (error && !hidden) row.classList.add("rejected");
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.dataset.changeId = id;
  checkbox.checked = !hidden && !S.reviewAllUnselected.has(id);
  checkbox.disabled = S.reviewAllBusy || hidden;
  checkbox.setAttribute("aria-label", hidden ? t("Hidden change") : t("Accept this change"));
  checkbox.addEventListener("change", () => {
    if (checkbox.checked) S.reviewAllUnselected.delete(id);
    else S.reviewAllUnselected.add(id);
    updateReviewAllButtons();
  });
  row.append(checkbox);

  const main = el("div", "review-change-main");
  const head = el("div", "review-change-head");
  head.append(el("span", `review-kind ${change.kind || "other"}`, reviewKindLabel(change.kind)));
  if (change.form) head.append(el("span", "review-form", t("Form: {form}", { form: change.form })));
  if (hidden) head.append(el("span", "review-kind hidden-tag", t("Hidden")));
  if (error && !hidden) head.append(el("span", "review-error", error));
  const hide = el("button", "btn ghost small review-hide-btn", hidden ? t("Unhide") : t("Hide"));
  hide.type = "button";
  hide.disabled = S.reviewAllBusy;
  hide.addEventListener("click", () => setReviewChangeHidden(id, !hidden));
  head.append(hide);
  main.append(head);

  const english = ((group.english || {})[change.form] || "").trim();
  const spanish = (group.spanish || {})[change.form] || "";
  if (english) {
    const line = el("div", "review-english");
    line.append(el("span", "review-label", t("English")));
    line.append(el("span", "review-text", english));
    main.append(line);
  }

  const diff = el("div", "review-diff");
  diff.append(el("span", "review-old", change.find));
  diff.append(el("span", "review-arrow", "→"));
  diff.append(el("span", "review-new", change.replace || t("(remove)")));
  main.append(diff);

  const start = spanish.indexOf(change.find);
  if (start < 0) {
    main.append(reviewSentenceLine(t("Current"), reviewTextWithMark(spanish, -1, 0, "review-old-mark")));
  } else {
    main.append(reviewSentenceLine(t("Current"), reviewTextWithMark(spanish, start, change.find.length, "review-old-mark")));
    const after = spanish.slice(0, start) + change.replace + spanish.slice(start + change.find.length);
    main.append(reviewSentenceLine(t("After this change"), reviewTextWithMark(after, start, change.replace.length, "review-new-mark")));
  }
  if (change.detail) main.append(el("div", "review-detail", change.detail));
  if (change.reason) main.append(el("div", "review-reason", change.reason));
  row.append(main);
  return row;
}

function reviewStatusText(snapshot) {
  const status = snapshot.status || "idle";
  if (status === "running") {
    return t("Reviewing translations: {processed} of {total} entries checked (batch {batch} of {batches})…", {
      processed: snapshot.processed,
      total: snapshot.total,
      batch: snapshot.batch,
      batches: snapshot.batches,
    });
  }
  if (status === "done") {
    const count = snapshot.change_count || 0;
    return count
      ? t("Review finished. Suggested changes: {count}", { count })
      : t("Review finished. No changes were suggested.");
  }
  if (status === "cancelled") {
    return t("Review stopped. Suggested changes so far: {count}", { count: snapshot.change_count || 0 });
  }
  if (status === "error") {
    return t("The review stopped with an error: {error}", { error: snapshot.error || t("unknown error") });
  }
  return t("No review has been run yet.");
}

function renderReviewList(snapshot) {
  const list = $("review-all-list");
  const body = document.querySelector(".review-body");
  const scroll = body ? body.scrollTop : 0;
  const rejected = S.reviewAllRejected;
  const showHidden = S.reviewAllShowHidden;
  const key = JSON.stringify({
    status: snapshot.status,
    groups: snapshot.groups || [],
    rejected,
    showHidden,
  });
  if (key === S.reviewAllListKey) return;
  S.reviewAllListKey = key;
  list.textContent = "";
  const groups = snapshot.groups || [];
  const hiddenCount = (snapshot.groups || []).reduce(
    (total, group) => total + (group.changes || []).filter((change) => change.hidden).length,
    0,
  );
  if (!groups.length) {
    let message = t("Waiting for results…");
    if (snapshot.status === "done") message = t("The review found no changes.");
    else if (snapshot.status === "error") message = t("The review stopped before finishing. Press Review again to try again.");
    else if (snapshot.status === "cancelled") message = t("The review was stopped. Press Review again to check the remaining entries.");
    list.append(el("div", "review-empty", message));
  } else if (!showHidden && hiddenCount === (snapshot.change_count || 0)) {
    list.append(el("div", "review-empty", t("All suggested changes are hidden. Check “Show hidden” to see them again.")));
  } else {
    for (const group of groups) {
      const changes = (group.changes || []).filter((change) => showHidden || !change.hidden);
      if (!changes.length) continue;
      const node = el("div", "review-group");
      const head = el("div", "review-group-head");
      head.append(el("span", "entry-name", group.name));
      const open = el("button", "btn ghost small", t("Open entry"));
      open.type = "button";
      open.addEventListener("click", () => {
        const name = group.name;
        closeReviewAll();
        gotoEntry({ name });
      });
      head.append(open);
      node.append(head);
      if (group.context) node.append(el("div", "review-context", group.context));
      for (const change of changes) node.append(reviewChangeNode(group, change));
      list.append(node);
    }
  }
  if (body) body.scrollTop = scroll;
}

function renderReviewAll(snapshot) {
  if (!snapshot) return;
  S.reviewAll = snapshot;
  const present = new Set(allReviewChanges(snapshot).map((change) => String(change.id)));
  for (const id of [...S.reviewAllUnselected]) {
    if (!present.has(id)) S.reviewAllUnselected.delete(id);
  }
  for (const id of Object.keys(S.reviewAllRejected)) {
    if (!present.has(id)) delete S.reviewAllRejected[id];
  }
  const statusNode = $("review-all-status");
  statusNode.className = "review-status";
  statusNode.textContent = reviewStatusText(snapshot);
  if (snapshot.status === "error") statusNode.classList.add("error");
  if (snapshot.status === "done") statusNode.classList.add("ok");
  const progress = $("review-all-progress");
  if (snapshot.total > 0) {
    progress.hidden = false;
    const percent = snapshot.status === "done"
      ? 100
      : Math.max(0, Math.min(100, Math.round((snapshot.processed / snapshot.total) * 100)));
    $("review-all-progress-bar").style.width = `${percent}%`;
  } else {
    progress.hidden = true;
  }
  const warnings = snapshot.warnings || [];
  const box = $("review-all-warnings");
  box.textContent = "";
  box.hidden = !warnings.length;
  if (warnings.length) {
    box.append(el("div", "review-warnings-title", t("Notes from the review:")));
    const ul = el("ul");
    for (const warning of warnings) ul.append(el("li", "", warning));
    box.append(ul);
  }
  renderReviewList(snapshot);
  updateReviewAllButtons();
}

function stopReviewAllPoll() {
  if (S.reviewAllTimer) {
    clearTimeout(S.reviewAllTimer);
    S.reviewAllTimer = null;
  }
}

function scheduleReviewAllPoll() {
  stopReviewAllPoll();
  S.reviewAllTimer = setTimeout(pollReviewAll, 700);
}

async function pollReviewAll() {
  S.reviewAllTimer = null;
  if (!reviewAllOpen()) return;
  try {
    const snapshot = await api("/api/review-all/status");
    renderReviewAll(snapshot);
    if (snapshot.status === "running" && reviewAllOpen()) scheduleReviewAllPoll();
  } catch (error) {
    const statusNode = $("review-all-status");
    statusNode.textContent = error.message;
    statusNode.className = "review-status error";
  }
}

async function openReviewAll() {
  const modal = $("review-all-modal");
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  try {
    const snapshot = await api("/api/review-all/status");
    renderReviewAll(snapshot);
    if (snapshot.status === "running") scheduleReviewAllPoll();
    else if (snapshot.status === "idle") startReviewAll();
  } catch (error) {
    const statusNode = $("review-all-status");
    statusNode.textContent = error.message;
    statusNode.className = "review-status error";
    toast(error.message, true);
  }
}

function closeReviewAll() {
  const modal = $("review-all-modal");
  modal.classList.remove("open");
  modal.setAttribute("aria-hidden", "true");
  stopReviewAllPoll();
}

async function startReviewAll() {
  if (S.reviewAllBusy) return;
  const statusNode = $("review-all-status");
  if (S.settings && S.settings.rules_only) {
    const message = t("Rules-only mode is on. Turn it off in Settings to ask a model.");
    notify(message, "warning", { key: "rules-only" });
    statusNode.className = "review-status warning";
    statusNode.textContent = message;
    return;
  }
  S.reviewAllBusy = true;
  S.reviewAllUnselected = new Set();
  S.reviewAllRejected = {};
  S.reviewAllShowHidden = false;
  S.reviewAllListKey = "";
  updateReviewAllButtons();
  statusNode.className = "review-status";
  statusNode.textContent = t("Starting review…");
  try {
    const snapshot = await api("/api/review-all/start", {});
    renderReviewAll(snapshot);
    if (snapshot.status === "running") scheduleReviewAllPoll();
  } catch (error) {
    statusNode.textContent = error.message;
    statusNode.className = "review-status error";
    toast(error.message, true);
  } finally {
    S.reviewAllBusy = false;
    updateReviewAllButtons();
  }
}

async function cancelReviewAll() {
  if (S.reviewAllBusy) return;
  try {
    const snapshot = await api("/api/review-all/cancel", {});
    stopReviewAllPoll();
    renderReviewAll(snapshot);
  } catch (error) {
    toast(error.message, true);
  }
}

async function setReviewChangeHidden(id, hidden) {
  if (S.reviewAllBusy) return;
  S.reviewAllBusy = true;
  updateReviewAllButtons();
  for (const button of document.querySelectorAll("#review-all-list button")) button.disabled = true;
  try {
    const snapshot = await api("/api/review-all/hide", { id, hidden });
    if (hidden && S.reviewAllUnselected.has(String(id))) S.reviewAllUnselected.delete(String(id));
    S.reviewAllListKey = "";
    renderReviewAll(snapshot);
  } catch (error) {
    toast(error.message, true);
  } finally {
    S.reviewAllBusy = false;
    for (const button of document.querySelectorAll("#review-all-list button")) button.disabled = false;
    updateReviewAllButtons();
  }
}

function toggleShowHiddenReviewChanges() {
  S.reviewAllShowHidden = $("review-all-show-hidden").checked;
  S.reviewAllListKey = "";
  if (S.reviewAll) renderReviewAll(S.reviewAll);
}

async function applySelectedReviewChanges() {
  if (S.reviewAllBusy) return;
  const changes = selectedReviewChanges();
  if (!changes.length) return;
  if (!maybeDiscard()) return;
  S.reviewAllBusy = true;
  updateReviewAllButtons();
  for (const box of document.querySelectorAll("#review-all-list input[data-change-id]")) box.disabled = true;
  try {
    const payload = changes.map((change) => ({
      id: change.id,
      name: change.name,
      form: change.form,
      find: change.find,
      replace: change.replace,
    }));
    const data = await api("/api/review-all/apply", { changes: payload });
    const applied = data.applied || [];
    const rejected = data.rejected || [];
    S.reviewAllRejected = {};
    for (const item of rejected) {
      if (item && item.id !== undefined) {
        S.reviewAllRejected[String(item.id)] = item.error || t("That change could not be applied.");
      }
    }
    if (applied.length) {
      for (const item of applied) {
        if (item && item.id !== undefined) S.reviewAllUnselected.delete(String(item.id));
      }
      applyPayload(data);
      if (data.entry) startEntry(S.entry, true);
    }
    const snapshot = await api("/api/review-all/status");
    S.reviewAllListKey = "";
    renderReviewAll(snapshot);
    if (applied.length && rejected.length) {
      notify(t("Applied {applied} changes; {rejected} could not be applied.", {
        applied: applied.length,
        rejected: rejected.length,
      }), "warning");
    } else if (applied.length) {
      notify(applied.length === 1 ? t("Applied 1 change.") : t("Applied {count} changes.", { count: applied.length }), "success");
    } else if (rejected.length) {
      notify(t("{count} changes could not be applied; see the reasons beside them.", { count: rejected.length }), "warning");
    }
  } catch (error) {
    toast(error.message, true);
  } finally {
    S.reviewAllBusy = false;
    for (const box of document.querySelectorAll("#review-all-list input[data-change-id]")) box.disabled = false;
    updateReviewAllButtons();
  }
}

function toggleAllReviewChanges() {
  const checked = $("review-all-select-all").checked;
  S.reviewAllUnselected = new Set();
  if (!checked) {
    for (const change of activeReviewChanges()) S.reviewAllUnselected.add(String(change.id));
  }
  for (const box of document.querySelectorAll("#review-all-list input[data-change-id]")) {
    if (!box.disabled) box.checked = checked;
  }
  updateReviewAllButtons();
}

/* ------------------------------------------------------------------ search */

function syncGlossary() {
  if ($("search-view").value !== "results") loadGlossary();
}

function applySearchView() {
  const view = $("search-view").value;
  $("section-results").hidden = view === "glossary";
  $("section-glossary").hidden = view === "results";
  syncGlossary();
}

function scheduleSearch() {
  clearTimeout(S.searchTimer);
  S.searchTimer = setTimeout(runSearch, 180);
}

async function runSearch() {
  const query = $("search-input").value.trim();
  const scope = $("search-scope").value;
  const status = $("search-status").value;
  if (!query && !status) {
    $("search-count").textContent = "";
    $("search-results").replaceChildren(
      el("div", "search-meta", t("Type to search the English file, the Spanish file and the glossary."))
    );
    syncGlossary();
    return;
  }
  try {
    const params = new URLSearchParams({ q: query, scope });
    if (status) params.set("status", status);
    if (!query) params.set("limit", "200");
    const data = await api(`/api/search?${params}`);
    renderSearch(data.results || [], query, status);
    syncGlossary();
  } catch (error) {
    toast(error.message, true);
  }
}

function renderSearch(results, query, status) {
  const box = $("search-results");
  box.innerHTML = "";
  $("search-count").textContent = results.length === 1
    ? t("{count} result", { count: results.length })
    : t("{count} results", { count: results.length });
  if (!results.length) {
    box.append(el("div", "search-meta", query
      ? t("Nothing matches “{query}” in this scope.", { query })
      : t("No {status} entries.", { status: statusLabel(status) })));
    return;
  }
  for (const result of results) {
    const button = el("button", "result");
    button.type = "button";
    const line = el("div", "line1");
    const dot = el("span", `status-dot ${result.status}`);
    dot.title = statusLabel(result.status);
    line.append(dot);
    line.append(el("span", "key", result.name));
    button.append(line);
    button.append(el("div", "en", result.english || t("(empty)")));
    const spanish = el("div", `es${result.spanish ? "" : " empty"}`, result.spanish || t("— not translated yet —"));
    button.append(spanish);
    button.title = `${result.name}\n${statusLabel(result.status)}\n${t("Click to open this entry")}`;
    button.addEventListener("click", () => gotoEntry({ name: result.name }));
    box.append(button);
  }
  if (!query && results.length >= 200) {
    box.append(el("div", "search-meta", t("Showing the first {count}. Add text to narrow the list.", { count: results.length })));
  }
}

async function loadGlossary() {
  const query = $("search-input").value.trim();
  const box = $("glossary-list");
  try {
    const data = await api(`/api/glossary?q=${encodeURIComponent(query)}`);
    renderGlossary(data.terms || []);
  } catch (error) {
    toast(error.message, true);
  }
}

function renderGlossary(terms) {
  const box = $("glossary-list");
  box.innerHTML = "";
  if (!terms.length) {
    const file = (S.boot && S.boot.project && S.boot.project.rules) || t("the active rules file");
    box.append(el("div", "search-meta", t("No glossary term matches. The glossary lives in {path}.", { path: file })));
    return;
  }
  for (const term of terms) {
    const row = el("div", "glossary-term");
    row.append(el("div", "en", term.english));
    row.append(el("div", "arrow", "→"));
    row.append(el("div", "es", term.spanish));
    const extraForms = (term.forms || []).filter((form) => form && form !== term.spanish);
    if (extraForms.length) row.append(el("div", "forms", t("Also: {forms}", { forms: extraForms.join(", ") })));
    if (term.note) row.append(el("div", "note", term.note));
    row.title = t("Click to search for this term");
    row.addEventListener("click", () => {
      $("search-input").value = term.spanish || term.english;
      if ($("search-view").value === "glossary") {
        $("search-view").value = "results";
        applySearchView();
      }
      runSearch();
    });
    box.append(row);
  }
}

/* ------------------------------------------------------------------ settings */

async function openSettings() {
  const modal = $("settings-modal");
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  for (const id of ["settings-status", "save-all-status"]) {
    $(id).textContent = "";
    $(id).className = "settings-status";
  }
  $("locate-results").hidden = true;
  showSettingsTab("general");
  $("api-key").value = "";
  $("clear-key").checked = false;
  try {
    const data = await api("/api/settings");
    applySettings(data.settings || {});
  } catch (error) {
    toast(error.message, true);
  }
  try {
    const cfg = await api("/api/config");
    S.cfgBaseline = {
      ui_language: cfg.ui_language,
      target_language: cfg.target_language,
      source_language: cfg.source_language,
      localization: cfg.localization,
      help_localization: cfg.help_localization || "",
      repo: cfg.repo,
      source: cfg.source,
      target: cfg.target,
      header: cfg.header,
      include_vendor: !!cfg.include_vendor,
      exclude_prefixes: cfg.exclude_prefixes || [],
      adapter: cfg.adapter,
      font_size: cfg.font_size,
    };
    S.localizations = cfg.localizations || [];
    S.helpLocalizations = cfg.help_localizations || [];
    fillSelect($("ui-language"), cfg.ui_languages, cfg.ui_language, cfg.ui_language);
    fillSelect($("target-language"), cfg.target_languages, cfg.target_language, cfg.ui_language);
    fillLocalizations($("localization"), S.localizations, cfg.localization, cfg.target_language);
    fillHelpLocalizations($("help-localization"), S.helpLocalizations, cfg.help_localization || "", cfg.target_language, cfg.ui_language);
    $("cfg-repo").value = cfg.repo;
    $("cfg-source").value = cfg.source;
    $("cfg-target").value = cfg.target;
    $("cfg-source-language").value = cfg.source_language || "";
    $("cfg-font-size").value = cfg.font_size ?? 15;
    $("cfg-header").value = cfg.header || "";
    $("cfg-include-vendor").checked = !!cfg.include_vendor;
    $("cfg-exclude-prefixes").value = (cfg.exclude_prefixes || []).join(", ");
    const adapterSelect = $("cfg-adapter");
    const adapterValue = cfg.adapter || "auto";
    if (![...adapterSelect.options].some((option) => option.value === adapterValue)) {
      const option = document.createElement("option");
      option.value = adapterValue;
      option.textContent = adapterValue;
      adapterSelect.append(option);
    }
    adapterSelect.value = adapterValue;
  } catch (error) {
    toast(error.message, true);
  }
  const boot = S.boot || {};
  const project = boot.project || {};
  $("paths").textContent =
    `${t("repo")}      ${project.repo}\n${t("source")}    ${project.source}\n${t("target")}    ${project.target}\n${t("rules")}     ${project.rules}\n${t("settings")}  ${boot.settings_path || ""}`;
  const banner = $("migration-banner");
  if (boot.needs_migration) {
    banner.hidden = false;
    $("migration-text").textContent =
      t(" Many entries are identical to English. Making the file sparse keeps only translated entries, so the language list and coverage stay honest. The full copy is backed up in state/backup first.");
  } else {
    banner.hidden = true;
  }
  $("endpoint").focus();
}

function providerLabel(provider) {
  const name = (provider.name || "").trim();
  const endpoint = (provider.endpoint || "").trim();
  if (name && endpoint && name !== endpoint) return `${name} — ${endpoint}`;
  return name || endpoint || provider.id;
}

function updateKeyHelp(provider) {
  $("key-help").textContent = provider.has_api_key
    ? t("A key is stored locally ({hint}). Leave the box blank to keep it.", { hint: provider.api_key_hint || t("set") })
    : t("Only needed if your server asks for one. Stored locally in the state folder.");
}

function renderProviderSelect() {
  const select = $("provider-select");
  select.textContent = "";
  for (const provider of S.providerDrafts) {
    const option = document.createElement("option");
    option.value = provider.id;
    option.textContent = providerLabel(provider);
    if (provider.id === S.activeProviderId) option.selected = true;
    select.append(option);
  }
  $("provider-delete").disabled = S.providerDrafts.length <= 1;
}

function renderModelOptions(models, selected) {
  const select = $("model");
  const names = [...new Set((models || []).map((name) => String(name || "").trim()).filter(Boolean))];
  if (selected && !names.includes(selected)) names.unshift(selected);
  select.textContent = "";
  if (!names.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = t("Pick a model");
    select.append(option);
    return;
  }
  for (const name of names) {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.append(option);
  }
  select.value = selected && names.includes(selected) ? selected : names[0];
}

function renderActiveProvider() {
  const draft = S.providerDrafts.find((provider) => provider.id === S.activeProviderId);
  if (!draft) return;
  $("provider-name").value = draft.name || "";
  $("endpoint").value = draft.endpoint || "";
  renderModelOptions([], draft.model || "");
  $("temperature").value = draft.temperature ?? 0.2;
  $("timeout").value = draft.timeout ?? 120;
  $("api-key").value = draft.api_key || "";
  $("clear-key").checked = !!draft.clear_api_key;
  updateKeyHelp(draft);
}

function syncProviderDraft() {
  const draft = S.providerDrafts.find((provider) => provider.id === S.activeProviderId);
  if (!draft) return;
  draft.name = $("provider-name").value.trim();
  draft.endpoint = $("endpoint").value.trim();
  draft.model = $("model").value.trim();
  const temperature = Number($("temperature").value);
  if (Number.isFinite(temperature)) draft.temperature = temperature;
  const timeout = Number($("timeout").value);
  if (Number.isFinite(timeout)) draft.timeout = timeout;
  draft.api_key = ($("api-key").value || "").trim();
  draft.clear_api_key = $("clear-key").checked;
  refreshActiveProviderOption();
}

function refreshActiveProviderOption() {
  const name = $("provider-name").value.trim();
  const endpoint = $("endpoint").value.trim();
  for (const option of $("provider-select").options) {
    if (option.value === S.activeProviderId) {
      option.textContent = providerLabel({ id: S.activeProviderId, name, endpoint });
    }
  }
}

function selectProvider(id) {
  if (!S.providerDrafts.some((provider) => provider.id === id)) return;
  syncProviderDraft();
  S.activeProviderId = id;
  renderProviderSelect();
  renderActiveProvider();
  $("settings-status").textContent = "";
  $("settings-status").className = "settings-status";
}

function addProvider() {
  syncProviderDraft();
  const current = S.providerDrafts.find((provider) => provider.id === S.activeProviderId) || {};
  const draft = {
    id: `new-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`,
    name: t("New endpoint"),
    endpoint: "",
    model: "",
    temperature: Number(current.temperature ?? 0.2),
    timeout: Number(current.timeout ?? 120),
    has_api_key: false,
    api_key_hint: "",
    api_key: "",
    clear_api_key: false,
  };
  S.providerDrafts.push(draft);
  S.activeProviderId = draft.id;
  renderProviderSelect();
  renderActiveProvider();
  $("endpoint").focus();
}

function deleteProvider() {
  if (S.providerDrafts.length <= 1) return;
  const index = S.providerDrafts.findIndex((provider) => provider.id === S.activeProviderId);
  if (index < 0) return;
  S.providerDrafts.splice(index, 1);
  const next = S.providerDrafts[Math.max(0, index - 1)] || S.providerDrafts[0];
  S.activeProviderId = next.id;
  renderProviderSelect();
  renderActiveProvider();
}

function applySettings(settings) {
  S.settings = settings;
  const rawProviders = Array.isArray(settings.providers) && settings.providers.length
    ? settings.providers
    : [{
      id: settings.provider || "default",
      name: "",
      endpoint: settings.endpoint || "",
      model: settings.model || "",
      temperature: settings.temperature ?? 0.2,
      timeout: settings.timeout ?? 120,
      has_api_key: !!settings.has_api_key,
      api_key_hint: settings.api_key_hint || "",
    }];
  S.providerDrafts = rawProviders.map((provider) => ({
    id: provider.id,
    name: provider.name || "",
    endpoint: provider.endpoint || "",
    model: provider.model || "",
    temperature: Number(provider.temperature ?? 0.2),
    timeout: Number(provider.timeout ?? 120),
    has_api_key: !!provider.has_api_key,
    api_key_hint: provider.api_key_hint || "",
    api_key: "",
    clear_api_key: false,
  }));
  S.activeProviderId = settings.provider && S.providerDrafts.some((provider) => provider.id === settings.provider)
    ? settings.provider
    : S.providerDrafts[0].id;
  S.providerBaseline = S.providerDrafts.map((provider) => ({
    id: provider.id,
    name: provider.name,
    endpoint: provider.endpoint,
    model: provider.model,
    temperature: Number(provider.temperature),
    timeout: Number(provider.timeout),
    has_api_key: provider.has_api_key,
  }));
  S.providerBaselineActive = S.activeProviderId;
  renderProviderSelect();
  renderActiveProvider();
  $("rules-only").checked = !!settings.rules_only;
  $("ai-prefill").checked = !!settings.ai_prefill;
  $("disable-reasoning").checked = settings.disable_reasoning !== false;
  $("ai-model").textContent = settings.rules_only ? t("rules only") : (settings.model || t("no model yet"));
  $("ai-mode").textContent = settings.rules_only ? t("no network") : (settings.endpoint || "");
}

function closeSettings() {
  const modal = $("settings-modal");
  modal.classList.remove("open");
  modal.setAttribute("aria-hidden", "true");
}

async function refreshModels() {
  const status = $("settings-status");
  status.className = "settings-status";
  status.textContent = t("Fetching the model list…");
  try {
    const data = await api("/api/models", {
      endpoint: $("endpoint").value.trim(),
      provider: S.activeProviderId,
      ...(($("api-key").value || "").trim() ? { api_key: $("api-key").value.trim() } : {}),
    });
    if (!data.models || !data.models.length) {
      status.className = "settings-status error";
      status.textContent = t("The server listed no models. Load or serve a model, then press Refresh again.");
      return;
    }
    renderModelOptions(data.models, $("model").value);
    status.className = "settings-status ok";
    status.textContent = data.models.length === 1
      ? t("{count} model found. Pick it from the Model list.", { count: data.models.length })
      : t("{count} models found. Pick one from the Model list.", { count: data.models.length });
  } catch (error) {
    status.className = "settings-status error";
    status.textContent = error.message;
  }
}

async function testConnection() {
  const status = $("settings-status");
  status.className = "settings-status";
  status.textContent = t("Testing…");
  try {
    const data = await api("/api/test", {
      endpoint: $("endpoint").value.trim(),
      provider: S.activeProviderId,
      ...(($("api-key").value || "").trim() ? { api_key: $("api-key").value.trim() } : {}),
    });
    status.className = "settings-status ok";
    status.textContent = data.count === 1
      ? t("Connected. {count} model available.", { count: data.count })
      : t("Connected. {count} models available.", { count: data.count });
    if (data.models && data.models.length) {
      renderModelOptions(data.models, $("model").value);
    }
  } catch (error) {
    status.className = "settings-status error";
    status.textContent = error.message;
  }
}

function collectChanges() {
  const cfgBody = {};
  const base = S.cfgBaseline || {};
  if ($("ui-language").value !== (base.ui_language ?? "")) cfgBody.ui_language = $("ui-language").value;
  if ($("target-language").value !== (base.target_language ?? "")) cfgBody.target_language = $("target-language").value;
  if ($("localization").value && $("localization").value !== (base.localization ?? "")) cfgBody.localization = $("localization").value;
  if (($("help-localization").value || "") !== (base.help_localization ?? "")) cfgBody.help_localization = $("help-localization").value || "";
  const sourceLanguage = $("cfg-source-language").value.trim();
  if (sourceLanguage !== (base.source_language ?? "")) cfgBody.source_language = sourceLanguage;
  const fontRaw = $("cfg-font-size").value.trim();
  if (fontRaw !== String(base.font_size ?? 15)) cfgBody.font_size = fontRaw === "" ? "" : Number(fontRaw);
  const repo = $("cfg-repo").value.trim();
  if (repo && repo !== (base.repo ?? "")) cfgBody.repo = repo;
  const source = $("cfg-source").value.trim();
  if (source && source !== (base.source ?? "")) cfgBody.source = source;
  const target = $("cfg-target").value.trim();
  if (target && target !== (base.target ?? "")) cfgBody.target = target;
  const adapter = $("cfg-adapter").value.trim() || "auto";
  if (adapter !== (base.adapter ?? "auto")) cfgBody.adapter = adapter;
  const header = $("cfg-header").value.replace(/\r\n/g, "\n");
  if (header !== (base.header ?? "")) cfgBody.header = header;
  const includeVendor = $("cfg-include-vendor").checked;
  if (includeVendor !== !!base.include_vendor) cfgBody.include_vendor = includeVendor;
  const prefixes = $("cfg-exclude-prefixes").value
    .split(/[,\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
  if (JSON.stringify(prefixes) !== JSON.stringify(base.exclude_prefixes || [])) cfgBody.exclude_prefixes = prefixes;

  syncProviderDraft();
  const settingsBody = {};
  const cur = S.settings || {};
  const shape = (provider) => JSON.stringify({
    id: provider.id,
    name: provider.name,
    endpoint: provider.endpoint,
    model: provider.model,
    temperature: Number(provider.temperature),
    timeout: Number(provider.timeout),
  });
  const baseline = S.providerBaseline || [];
  let providersChanged = S.providerDrafts.length !== baseline.length;
  if (!providersChanged) {
    providersChanged = S.providerDrafts.some((provider, index) => {
      const base = baseline[index];
      return shape(provider) !== shape(base)
        || !!(provider.api_key || "").trim()
        || (!!provider.clear_api_key && !!base.has_api_key);
    });
  }
  if (providersChanged) {
    settingsBody.providers = S.providerDrafts.map((provider) => {
      const item = {
        id: provider.id,
        name: (provider.name || "").trim(),
        endpoint: (provider.endpoint || "").trim(),
        model: (provider.model || "").trim(),
        temperature: Number(provider.temperature),
        timeout: Number(provider.timeout),
      };
      if (provider.clear_api_key) item.clear_api_key = true;
      else if ((provider.api_key || "").trim()) item.api_key = provider.api_key.trim();
      return item;
    });
    settingsBody.provider = S.activeProviderId;
  } else if (S.activeProviderId !== S.providerBaselineActive) {
    settingsBody.provider = S.activeProviderId;
  }
  if ($("rules-only").checked !== !!cur.rules_only) settingsBody.rules_only = $("rules-only").checked;
  if ($("ai-prefill").checked !== !!cur.ai_prefill) settingsBody.ai_prefill = $("ai-prefill").checked;
  if ($("disable-reasoning").checked !== (cur.disable_reasoning !== false)) settingsBody.disable_reasoning = $("disable-reasoning").checked;
  return { cfgBody, settingsBody };
}

async function browseRepo() {
  const button = $("repo-browse");
  if (button.disabled) return;
  button.disabled = true;
  try {
    const data = await api("/api/pick-folder", {});
    if (data.path) {
      $("cfg-repo").value = data.path;
      toast(t("Repository folder set. Press Save settings to apply."));
    } else if (data.error) {
      toast(data.error, true);
    }
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function locateFiles() {
  const repo = $("cfg-repo").value.trim();
  const source = $("cfg-source").value.trim();
  const target = $("cfg-target").value.trim();
  if (!repo || !source || !target) {
    toast(t("Fill in the repository folder, source file and target file first."), true);
    return;
  }
  try {
    const data = await api("/api/locate-files", {
      repo,
      ui_language: $("ui-language").value,
      target_language: $("target-language").value,
      localization: $("localization").value,
      source,
      target,
      applied_target_language: (S.cfgBaseline || {}).target_language || "",
      source_language: $("cfg-source-language").value.trim(),
    });
    renderLocate(data.files || []);
  } catch (error) {
    toast(error.message, true);
  }
}

function locateTargetFor(relative) {
  const language = $("target-language").value;
  if (!language) return "";
  if (relative.endsWith(".json")) {
    const name = relative.split("/").pop();
    if (!name || name === `${language}.json`) return relative;
    return `${relative.slice(0, relative.length - name.length)}${language}.json`;
  }
  const marker = "/values/";
  const index = relative.lastIndexOf(marker);
  if (index < 0) return "";
  return `${relative.slice(0, index)}/values-${language}/${relative.slice(index + marker.length)}`;
}

function renderLocate(files) {
  const box = $("locate-results");
  box.hidden = false;
  box.textContent = "";
  let filledSource = "";
  let filledTarget = "";
  for (const file of files) {
    const row = el("div", "locate-row");
    if (file.key === "candidate") {
      row.classList.add("locate-candidate");
      row.append(el("span", "locate-label", t("Source file")));
      row.append(el("span", "locate-path", file.path));
      row.append(el("span", "locate-status", t("use")));
      row.title = t("Use this file");
      row.addEventListener("click", () => {
        $("cfg-source").value = file.relative;
        $("cfg-target").value = locateTargetFor(file.relative) || $("cfg-target").value;
        locateFiles();
      });
      box.append(row);
      continue;
    }
    row.append(el("span", "locate-label", t(LOCATE_LABELS[file.key] || file.key)));
    row.append(el("span", "locate-path", file.path));
    row.append(el("span", `locate-status${file.exists ? "" : " missing"}`, file.exists ? t("exists") : t("missing")));
    box.append(row);
    if (file.note) box.append(el("div", "locate-note", file.note));
    if (file.key === "source" && file.relative) filledSource = file.relative;
    if (file.key === "target" && file.relative) filledTarget = file.relative;
  }
  if (filledSource) {
    const changed = $("cfg-source").value !== filledSource
      || !!(filledTarget && $("cfg-target").value !== filledTarget);
    $("cfg-source").value = filledSource;
    if (filledTarget) $("cfg-target").value = filledTarget;
    if (changed) toast(t("Found the source file in this folder and filled the paths."));
  }
}

async function saveAllSettings() {
  const status = $("save-all-status");
  status.className = "settings-status";
  status.textContent = "";
  const { cfgBody, settingsBody } = collectChanges();
  if (!Object.keys(cfgBody).length && !Object.keys(settingsBody).length) {
    closeSettings();
    toast(t("No changes to apply."));
    return;
  }
  try {
    let bootData = null;
    if (Object.keys(cfgBody).length) {
      bootData = await api("/api/config", cfgBody);
      S.cfgBaseline = { ...(S.cfgBaseline || {}), ...cfgBody };
    }
    let savedSettings = null;
    if (Object.keys(settingsBody).length) {
      savedSettings = await api("/api/settings", settingsBody);
    }
    if (savedSettings) {
      S.boot.settings = savedSettings.settings;
      applySettings(savedSettings.settings);
      renderChrome();
    }
    if (bootData) {
      bootData.settings = savedSettings ? savedSettings.settings : S.boot.settings;
      if (Object.prototype.hasOwnProperty.call(cfgBody, "font_size") && Number.isFinite(Number(bootData.font_size))) {
        setFont(Number(bootData.font_size));
      }
      applyConfigResult(bootData);
    } else {
      closeSettings();
    }
    toast(t("Settings saved."));
  } catch (error) {
    status.className = "settings-status error";
    status.textContent = error.message;
  }
}

function languageName(code, locale) {
  try {
    return new Intl.DisplayNames([locale || "en"], { type: "language" }).of(String(code)) || String(code);
  } catch (error) {
    return String(code);
  }
}

function fillSelect(select, options, selected, locale) {
  select.textContent = "";
  for (const code of options || []) {
    const option = document.createElement("option");
    option.value = code;
    option.textContent = languageName(code, locale);
    if (code === selected) option.selected = true;
    select.appendChild(option);
  }
}

function fillLocalizations(select, options, selected, language) {
  select.textContent = "";
  const matching = (options || []).filter((option) => option.language === language);
  for (const option of matching) {
    const node = document.createElement("option");
    node.value = option.code;
    node.textContent = option.label || option.code;
    if (option.code === selected) node.selected = true;
    select.appendChild(node);
  }
  select.disabled = matching.length === 0;
}

function fillHelpLocalizations(select, options, selected, language, locale) {
  select.textContent = "";
  const off = document.createElement("option");
  off.value = "";
  off.textContent = t("Off");
  select.appendChild(off);
  const matching = (options || []).filter((option) => option.language === language);
  for (const option of matching) {
    const node = document.createElement("option");
    node.value = option.code;
    node.textContent = option.label || languageName(option.code, locale || "en");
    select.appendChild(node);
  }
  select.value = matching.some((option) => option.code === selected) ? selected : "";
  select.disabled = matching.length === 0;
}

function syncHelpLocalizationSelect() {
  const language = $("target-language").value;
  const select = $("help-localization");
  fillHelpLocalizations(
    select,
    S.helpLocalizations || [],
    select.value,
    language,
    $("ui-language").value,
  );
}

function syncLocalizationSelect() {
  const language = $("target-language").value;
  const options = S.localizations || [];
  const current = $("localization").value;
  const valid = options.some((option) => option.language === language && option.code === current);
  const fallback = (options.find((option) => option.language === language && option.code === language)
    || options.find((option) => option.language === language)
    || {}).code;
  fillLocalizations($("localization"), options, valid ? current : fallback, language);
}

function showSettingsTab(name) {
  for (const button of document.querySelectorAll("[data-settings-tab]")) {
    const active = button.dataset.settingsTab === name;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
  }
  for (const pane of document.querySelectorAll("[data-settings-pane]")) {
    pane.hidden = pane.dataset.settingsPane !== name;
  }
}

function applyConfigResult(data) {
  S.boot = data;
  S.entry = data.entry;
  S.lastEntryName = null;
  clearChat(false);
  applyI18n();
  renderChrome();
  startEntry(S.entry, true);
  closeSettings();
  if (data.history_archived) {
    notify(t("The entries changed with the file switch. The undo history and decisions were copied to state/backup and cleared."), "warning", { sticky: true, key: "config-archived" });
  }
}

async function reloadFile() {
  if (!confirm(t("Read the target file from disk again? Any unsaved text in the editor is lost."))) return;
  try {
    const data = await api("/api/reload", {});
    S.boot = data;
    S.entry = data.entry;
    S.lastEntryName = null;
    clearChat(false);
    applyI18n();
    renderChrome();
    startEntry(S.entry, true);
    closeSettings();
    toast(t("File reloaded."));
  } catch (error) {
    toast(error.message, true);
  }
}

async function migrateFile() {
  if (!confirm(t("Make the target file sparse? A full backup is copied to state/backup first. Only entries that differ from English are kept."))) return;
  try {
    const data = await api("/api/migrate", { confirm: true });
    if (!data.ok) {
      toast(data.error || t("Migration failed."), true);
      return;
    }
    const backup = data.backup ? `\n${t("Backup")}: ${data.backup}` : "";
    toast(data.kept_count === 1
      ? t("Sparse file written: {count} translated entry kept.{backup}", { count: data.kept_count, backup })
      : t("Sparse file written: {count} translated entries kept.{backup}", { count: data.kept_count, backup }), false, 9000);
    const fresh = await api("/api/bootstrap");
    S.boot = fresh;
    S.entry = fresh.entry;
    S.lastEntryName = null;
    clearChat(false);
    applyI18n();
    renderChrome();
    startEntry(S.entry, true);
    closeSettings();
  } catch (error) {
    toast(error.message, true);
  }
}

/* ------------------------------------------------------------------ keyboard */

function isTyping(target) {
  return target && /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName);
}

function focusSearch() {
  $("search-input").focus();
  $("search-input").select();
}

function flashEnglish() {
  const box = document.querySelector(".english");
  if (!box) return;
  box.scrollIntoView({ block: "center" });
  box.style.transition = "box-shadow 0.2s ease";
  box.style.boxShadow = "0 0 0 3px var(--blue)";
  setTimeout(() => { box.style.boxShadow = ""; }, 700);
}

function showShortcuts() {
  toast(
    t("Enter in the Spanish box: review · Tab: insert English placeholders\nAlt+R review · Alt+A apply last suggestion · Ctrl+Enter save & next\nCtrl+Shift+Enter save & stay · Alt+S skip · Alt+K keep English · Alt+J next skipped\nAlt+Z undo · Alt+Shift+Z redo · Alt+P/Alt+N previous/next · Alt+F search · Alt+E English"),
    false, 9000
  );
}

function onKeydown(event) {
  const reviewOpen = $("review-all-modal").classList.contains("open");
  if (reviewOpen) {
    if (event.key === "Escape") {
      event.preventDefault();
      closeReviewAll();
    }
    return;
  }
  const modalOpen = $("settings-modal").classList.contains("open");
  if (modalOpen) {
    if (event.key === "Escape") {
      event.preventDefault();
      closeSettings();
    }
    return;
  }
  if (event.key === "Escape" && isTyping(event.target)) {
    event.target.blur();
    return;
  }
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
    event.preventDefault();
    save(event.shiftKey);
    return;
  }
  if (event.altKey && !event.ctrlKey && !event.metaKey) {
    const key = event.key.toLowerCase();
    if (key === "r") { event.preventDefault(); runCheck(true); return; }
    if (key === "a") { event.preventDefault(); if (S.lastSuggestion) applySuggestions(S.lastSuggestion); else toast(t("No model suggestion yet. Press Alt+R first."), true); return; }
    if (key === "s") { event.preventDefault(); skipEntry(); return; }
    if (key === "k") { event.preventDefault(); keepEntry(); return; }
    if (key === "j") { event.preventDefault(); jumpSkipped(); return; }
    if (key === "z") { event.preventDefault(); if (event.shiftKey) redo(); else undo(); return; }
    if (key === "y") { event.preventDefault(); redo(); return; }
    if (key === "n") { event.preventDefault(); goRelative(1); return; }
    if (key === "p") { event.preventDefault(); goRelative(-1); return; }
    if (key === "f") { event.preventDefault(); focusSearch(); return; }
    if (key === "e") { event.preventDefault(); flashEnglish(); return; }
  }
  if (!isTyping(event.target)) {
    if (event.key === "/") { event.preventDefault(); focusSearch(); return; }
    if (event.key === "?") { event.preventDefault(); showShortcuts(); return; }
  }
}

/* ------------------------------------------------------------------ startup */

function wire() {
  $("font-down").addEventListener("click", () => setFont(currentFont() - 1));
  $("font-up").addEventListener("click", () => setFont(currentFont() + 1));
  $("font-reset").addEventListener("click", () => { setFont(15); toast(t("Text size reset to 15 px.")); });
  $("theme-toggle").addEventListener("click", () => {
    setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
  });
  $("undo-btn").addEventListener("click", undo);
  $("redo-btn").addEventListener("click", redo);
  $("settings-btn").addEventListener("click", openSettings);
  $("review-all-btn").addEventListener("click", openReviewAll);
  $("review-all-close").addEventListener("click", closeReviewAll);
  $("review-all-start").addEventListener("click", startReviewAll);
  $("review-all-cancel").addEventListener("click", cancelReviewAll);
  $("review-all-apply").addEventListener("click", applySelectedReviewChanges);
  $("review-all-select-all").addEventListener("change", toggleAllReviewChanges);
  $("review-all-show-hidden").addEventListener("change", toggleShowHiddenReviewChanges);
  $("review-all-modal").addEventListener("click", (event) => {
    if (event.target === $("review-all-modal")) closeReviewAll();
  });
  $("settings-close").addEventListener("click", closeSettings);
  $("settings-cancel").addEventListener("click", closeSettings);
  $("settings-save").addEventListener("click", saveAllSettings);
  $("target-language").addEventListener("change", () => {
    syncLocalizationSelect();
    syncHelpLocalizationSelect();
  });
  for (const button of document.querySelectorAll("[data-settings-tab]")) {
    button.addEventListener("click", () => showSettingsTab(button.dataset.settingsTab));
  }
  $("repo-browse").addEventListener("click", browseRepo);
  $("locate-files").addEventListener("click", locateFiles);
  $("provider-select").addEventListener("change", () => selectProvider($("provider-select").value));
  $("provider-add").addEventListener("click", addProvider);
  $("provider-delete").addEventListener("click", deleteProvider);
  $("provider-name").addEventListener("input", refreshActiveProviderOption);
  $("endpoint").addEventListener("input", refreshActiveProviderOption);
  $("api-key").addEventListener("input", () => {
    if ($("api-key").value.trim()) $("clear-key").checked = false;
  });
  $("clear-key").addEventListener("change", () => {
    if ($("clear-key").checked) $("api-key").value = "";
  });
  $("models-btn").addEventListener("click", refreshModels);
  $("test-btn").addEventListener("click", testConnection);
  $("reload-btn").addEventListener("click", reloadFile);
  $("migrate-btn").addEventListener("click", migrateFile);
  $("settings-modal").addEventListener("click", (event) => {
    if (event.target === $("settings-modal")) closeSettings();
  });

  S.emptyChat = chatLog().innerHTML;
  $("clear-chat").addEventListener("click", () => clearChat());
  $("ask-send").addEventListener("click", askQuestion);
  $("ask-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      if ($("ask-input").value.trim()) askQuestion();
      else runCheck(true);
    }
  });

  $("search-input").addEventListener("input", () => scheduleSearch());
  $("search-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); runSearch(); }
  });
  $("search-scope").addEventListener("change", runSearch);
  $("search-status").addEventListener("change", runSearch);
  $("search-view").addEventListener("change", applySearchView);

  document.addEventListener("keydown", onKeydown);
}

async function init() {
  initTheme();
  setFont(currentFont());
  wire();
  applySearchView();
  try {
    const boot = await api("/api/bootstrap");
    S.boot = boot;
    S.entry = boot.entry;
    S.settings = boot.settings;
    S.rules = boot.rules;
    applyI18n();
    renderChrome();
    startEntry(S.entry, true);
    if (boot.warnings && boot.warnings.length) notify(boot.warnings.join("\n"), "error", { sticky: true, key: "config-warnings" });
    notifyFileProblems(boot.file_problems);
    if (boot.needs_migration) {
      notify(t("The target file looks like a full copy of the English one. Open Settings to make it sparse (a backup is kept)."), "warning", { sticky: true, key: "migration" });
    }
  } catch (error) {
    $("editor").replaceChildren(el("div", "empty-state", error.message));
    toast(error.message, true, 9000);
  }
}

init();