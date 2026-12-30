"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

let settings = null;   // gespeicherter Stand
let draft = null;      // Stand im Formular
let meta = null;
let libraries = [];    // von Plex geladen
let lastField = null;  // zuletzt fokussiertes Vorlagenfeld
const examples = {};   // Platzhalter -> Beispielwert aus der letzten Vorschau

const KIND_ICON = { movie: "🎬", show: "📺", season: "📀", episode: "🎞️", album: "🎵" };
const LIB_ICON = { movie: "🎬", show: "📺", artist: "🎵" };

// ------------------------------------------------------------ Helfer
async function api(path, opts = {}) {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await r.json(); } catch { /* leer */ }
  if (!r.ok) {
    const msg = (data && (data.detail || data.message)) || `HTTP ${r.status}`;
    const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    err.data = data;
    throw err;
  }
  return data;
}

function toast(text, isErr = false) {
  const el = document.createElement("div");
  el.className = "toast" + (isErr ? " err" : "");
  el.textContent = text;
  $("#toast").append(el);
  setTimeout(() => el.remove(), isErr ? 8000 : 4000);
}

const getPath = (o, p) => p.split(".").reduce((a, k) => (a == null ? a : a[k]), o);
function setPath(o, p, v) {
  const keys = p.split(".");
  const last = keys.pop();
  keys.reduce((a, k) => (a[k] ??= {}), o)[last] = v;
}
const clone = (o) => JSON.parse(JSON.stringify(o));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

function fmtTime(ts) {
  if (!ts) return "–";
  const d = new Date(ts * 1000);
  const today = new Date().toDateString() === d.toDateString();
  return today ? d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleString("de-DE", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}
function fmtIn(ts) {
  if (!ts) return "–";
  const s = Math.round(ts - Date.now() / 1000);
  if (s <= 0) return "läuft…";
  return s < 90 ? `in ${s} s` : `in ${Math.round(s / 60)} min`;
}
async function busy(btn, fn) {
  btn.disabled = true;
  try { return await fn(); } finally { btn.disabled = false; }
}

// ------------------------------------------------------------ Tabs
$$("nav button").forEach((b) => b.addEventListener("click", () => {
  $$("nav button").forEach((x) => x.classList.toggle("active", x === b));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
  history.replaceState(null, "", "#" + b.dataset.tab);
  if (b.dataset.tab === "templates") refreshAllPreviews();
  if (b.dataset.tab === "gaps") loadGaps();
  if (b.dataset.tab === "log" || b.dataset.tab === "overview") pollLog();
}));

// ------------------------------------------------------------ Formular <-> draft
function fillForm() {
  sonarrSelects();
  $$("[data-path]").forEach((el) => {
    const v = getPath(draft, el.dataset.path);
    if (el.type === "checkbox") el.checked = !!v;
    else el.value = v ?? "";
  });
  renderLibraries();
  renderTemplates();
  markDirty();
}

function readField(el) {
  let v = el.type === "checkbox" ? el.checked : el.value;
  if (el.type === "number" || el.dataset.path === "sonarr.profile") v = parseInt(v || "0", 10);
  setPath(draft, el.dataset.path, v);
  markDirty();
  const p = el.dataset.path;
  if (p.startsWith("templates.")) schedulePreview(p.split(".")[1]);
  if (p === "options.html") { updateHtmlHint(); refreshAllPreviews(); }
  if (p === "options.tv_mode") updateKindVisibility();
  if (p === "options.poster" || p === "options.links" || p === "options.group_episodes") refreshAllPreviews();
}

document.addEventListener("input", (e) => { if (e.target.dataset?.path) readField(e.target); });
document.addEventListener("change", (e) => { if (e.target.dataset?.path && e.target.type !== "text" && e.target.tagName !== "TEXTAREA") readField(e.target); });
document.addEventListener("focusin", (e) => {
  if (e.target.matches?.("[data-path^='templates.']")) lastField = e.target;
});

function markDirty() {
  const dirty = JSON.stringify(draft) !== JSON.stringify(settings);
  $("#savebar").classList.toggle("hidden", !dirty);
}

$$("[data-reveal]").forEach((b) => b.addEventListener("click", () => {
  const inp = b.previousElementSibling;
  inp.type = inp.type === "password" ? "text" : "password";
}));

// ------------------------------------------------------------ Bibliotheken
function renderLibraries() {
  const box = $("#libraries");
  if (!libraries.length) {
    box.innerHTML = `<span class="muted">${settings?.plex?.url ? "Bibliotheken werden geladen…" : "Erst mit Plex verbinden."}</span>`;
  } else {
    box.innerHTML = libraries.map((l) => `
      <label class="lib"><input type="checkbox" value="${esc(l.key)}" ${draft.libraries.includes(l.key) ? "checked" : ""}>
      ${LIB_ICON[l.type] || ""} ${esc(l.title)}</label>`).join("");
    $$("input", box).forEach((cb) => cb.addEventListener("change", () => {
      draft.libraries = $$("input:checked", box).map((x) => x.value);
      markDirty();
    }));
  }
  renderRunLibs();
  renderGapLibs();
}

// Übersicht: Auswahl für "Jetzt prüfen" / "Test senden"
function renderRunLibs() {
  const box = $("#run-libs");
  const enabled = libraries.filter((l) => settings?.libraries.includes(l.key));
  if (!enabled.length) {
    box.innerHTML = `<span class="muted">${libraries.length ? "Keine Bibliothek aktiv – unter Einstellungen auswählen." : "Erst Plex verbinden und Bibliotheken aktivieren."}</span>`;
    $("#run").disabled = $("#test-send").disabled = true;
    return;
  }
  const prev = new Set($$("input[data-lib]:checked", box).map((x) => x.dataset.lib));
  const fresh = !$$("input[data-lib]", box).length;
  box.innerHTML = `<label class="lib all"><input type="checkbox" id="run-all"> <b>Alle</b></label>` +
    enabled.map((l) => `<label class="lib"><input type="checkbox" data-lib="${esc(l.key)}" ${fresh || prev.has(l.key) ? "checked" : ""}>
      ${LIB_ICON[l.type] || ""} ${esc(l.title)}</label>`).join("");
  const all = $("#run-all");
  const items = $$("input[data-lib]", box);
  const sync = () => {
    const n = items.filter((x) => x.checked).length;
    all.checked = n === items.length;
    all.indeterminate = n > 0 && n < items.length;
    $("#run").disabled = $("#test-send").disabled = n === 0;
  };
  all.addEventListener("change", () => { items.forEach((x) => (x.checked = all.checked)); sync(); });
  items.forEach((x) => x.addEventListener("change", sync));
  sync();
}
const selectedRunLibs = () => $$("#run-libs input[data-lib]:checked").map((x) => x.dataset.lib);

async function connect(silent = false) {
  try {
    const r = await api("/api/plex/connect", { method: "POST", body: draft.plex });
    libraries = r.libraries;
    $("#plex-info").textContent = `✓ ${r.name}${r.version ? " · " + r.version.split("-")[0] : ""}`;
    renderLibraries();
    refreshAllPreviews();
    if (!silent) toast(`Verbunden mit ${r.name}`);
  } catch (e) {
    $("#plex-info").textContent = "";
    libraries = [];
    renderLibraries();
    if (!silent) toast(e.message, true);
  }
}
$("#connect").addEventListener("click", (e) => busy(e.target, () => connect(false)));

// ------------------------------------------------------------ Ziele testen
$$("[data-test]").forEach((b) => b.addEventListener("click", () => busy(b, async () => {
  const name = b.dataset.test;
  try {
    await api(`/api/notify/test/${name}`, { method: "POST", body: draft.notifiers[name] });
    toast(`${b.closest(".target").querySelector("b").textContent}: Testnachricht gesendet`);
  } catch (e) { toast(e.message, true); }
})));

// ------------------------------------------------------------ Vorlagen
function updateHtmlHint() {
  const on = !!draft.options.html;
  $("#html-hint").innerHTML = on
    ? `Erlaubt: <code>&lt;b&gt;</code> <code>&lt;i&gt;</code> <code>&lt;u&gt;</code> <code>&lt;s&gt;</code> <code>&lt;a href="…"&gt;</code> <code>&lt;code&gt;</code> <code>&lt;pre&gt;</code> <code>&lt;blockquote&gt;</code> <code>&lt;tg-spoiler&gt;</code>. Zeilenumbrüche wie getippt (<code>&lt;br&gt;</code> geht auch). Discord und ntfy bekommen automatisch Markdown, die erste Zeile wird dort zum Titel.`
    : `Reiner Text: die erste Zeile wird fett (bzw. Titel bei Discord/ntfy), alles andere wie getippt. HTML-Zeichen werden als Text geschickt.`;
  $("#html-hint").innerHTML += ` Zeilen, deren Platzhalter alle leer sind, fallen automatisch weg.`;
}

function updateKindVisibility() {
  const smart = draft.options.tv_mode !== "episodes";
  ["show", "season"].forEach((k) => $(`.tpl[data-kind="${k}"]`)?.classList.toggle("hidden", !smart));
}

const newSeed = () => Math.floor(Math.random() * 1e9);
const seeds = {};

function renderTemplates() {
  if (!meta) return;
  const box = $("#tpls");
  box.innerHTML = Object.keys(meta.kinds).map((k) => `
    <div class="card tpl" data-kind="${k}">
      <div class="row tpl-head">
        <h3>${KIND_ICON[k]} ${esc(meta.kinds[k])}</h3>
        <span class="sep"></span>
        <button class="ghost" data-pvsend title="Diese Vorschau an alle aktiven Ziele schicken">Vorschau senden</button>
        <button class="ghost" data-reset="${k}">Standard</button>
      </div>
      <div class="tpl-grid">
        <div class="tpl-edit">
          <textarea data-path="templates.${k}" spellcheck="false"></textarea>
          <div class="chips">${(meta.important[k] || []).map((p) => `<button class="chip ghost" data-ph="${p}">{${p}}</button>`).join("")}
            <button class="chip ghost more" data-legend>alle …</button></div>
        </div>
        <div class="pv">
          <div class="pv-tabs"><button class="on" data-pv="tg">Telegram</button><button data-pv="dc">Discord / ntfy</button>
            <span class="pv-state muted"></span><button class="reroll" data-reroll title="Anderes Beispiel">🎲 anderes Beispiel</button></div>
          <div class="pv-body pv-tg"><img class="pv-poster" alt=""><div class="pv-text"></div></div>
          <div class="pv-body pv-dc hidden"><div class="dc-embed"><div class="dc-main"><div class="dc-title"></div><div class="dc-desc"></div><div class="dc-foot"></div></div><img class="dc-thumb" alt=""></div></div>
          <div class="pv-item muted"></div>
        </div>
      </div>
    </div>`).join("");

  $$("textarea[data-path]", box).forEach((el) => { el.value = getPath(draft, el.dataset.path) ?? ""; });
  $$(".tpl", box).forEach((card) => {
    const k = card.dataset.kind;
    $$("[data-ph]", card).forEach((b) => b.addEventListener("click", () => insertPlaceholder(b.dataset.ph, $("textarea", card))));
    $("[data-legend]", card).addEventListener("click", () => { $("#legend").open = true; $("#legend").scrollIntoView({ behavior: "smooth" }); $("#ph-search").focus(); });
    $("[data-reset]", card).addEventListener("click", () => {
      draft.templates[k] = meta.default_templates[k];
      $("textarea", card).value = draft.templates[k];
      markDirty();
      schedulePreview(k, 0);
    });
    $$("[data-pv]", card).forEach((b) => b.addEventListener("click", () => {
      $$("[data-pv]", card).forEach((x) => x.classList.toggle("on", x === b));
      $(".pv-tg", card).classList.toggle("hidden", b.dataset.pv !== "tg");
      $(".pv-dc", card).classList.toggle("hidden", b.dataset.pv !== "dc");
    }));
    $("[data-reroll]", card).addEventListener("click", () => { seeds[k] = newSeed(); schedulePreview(k, 0); });
    $("[data-pvsend]", card).addEventListener("click", (e) => busy(e.target, async () => {
      try {
        const r = await api("/api/preview/send", { method: "POST", body: previewBody(k) });
        const failed = Object.values(r.results).filter(Boolean);
        toast(`Gesendet: ${r.title}` + (failed.length ? ` – Fehler: ${failed.join("; ")}` : ""), failed.length > 0);
      } catch (err) { toast(err.message, true); }
    }));
  });
  updateHtmlHint();
  updateKindVisibility();
  renderLegend();
}

function insertPlaceholder(key, fallback) {
  const field = lastField && document.body.contains(lastField) ? lastField : fallback || $("#tpls textarea");
  if (!field) return;
  const ins = `{${key}}`;
  const s = field.selectionStart ?? field.value.length;
  const e = field.selectionEnd ?? field.value.length;
  field.value = field.value.slice(0, s) + ins + field.value.slice(e);
  field.focus();
  field.setSelectionRange(s + ins.length, s + ins.length);
  readField(field);
}

// --- Live-Vorschau
const timers = {};
function schedulePreview(kind, ms = 450) {
  clearTimeout(timers[kind]);
  timers[kind] = setTimeout(() => updatePreview(kind), ms);
}
function refreshAllPreviews() {
  if (!$("#tab-templates").classList.contains("active")) return;
  Object.keys(meta?.kinds || {}).forEach((k, i) => schedulePreview(k, 50 + i * 120));
}
function previewBody(kind) {
  const card = $(`.tpl[data-kind="${kind}"]`);
  seeds[kind] ??= newSeed();
  return { kind, seed: seeds[kind], template: draft.templates[kind],
           html: !!draft.options.html, options: draft.options };
}
function mdToHtml(md) {
  let h = esc(md);
  h = h.replace(/```\n?([\s\S]*?)\n?```/g, "<pre>$1</pre>")
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
    .replace(/__([^_\n]+)__/g, "<u>$1</u>")
    .replace(/\*([^*\n]+)\*/g, "<i>$1</i>")
    .replace(/~~([^~\n]+)~~/g, "<s>$1</s>")
    .replace(/\|\|([^|\n]+)\|\|/g, '<span class="spoiler">$1</span>')
    .replace(/\[([^\]\n]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/^&gt; (.*)$/gm, "<blockquote>$1</blockquote>");
  return h;
}
async function updatePreview(kind) {
  const card = $(`.tpl[data-kind="${kind}"]`);
  if (!card || card.classList.contains("hidden")) return;
  const state = $(".pv-state", card);
  state.textContent = "lädt …";
  try {
    const r = await api("/api/preview/render", { method: "POST", body: previewBody(kind) });
    // Telegram: Server liefert bereinigtes HTML (nur erlaubte Tags)
    $(".pv-text", card).innerHTML = r.telegram.replace(/<tg-spoiler>/g, '<span class="spoiler">').replace(/<\/tg-spoiler>/g, "</span>");
    $$(".pv-text a", card).forEach((a) => { a.target = "_blank"; a.rel = "noopener"; });
    for (const img of [$(".pv-poster", card), $(".dc-thumb", card)]) {
      img.src = r.poster || "";
      img.classList.toggle("hidden", !r.poster);
    }
    $(".dc-title", card).textContent = r.discord.title;
    $(".dc-desc", card).innerHTML = mdToHtml(r.discord.description);
    $(".dc-foot", card).textContent = r.library || "";
    $(".pv-item", card).textContent = r.real ? `Beispiel aus „${r.library}“: ${r.item}` : "Erfundenes Beispiel – in Plex gibt es dafür gerade nichts Passendes";
    if (r.real || !Object.keys(examples).length) Object.assign(examples, r.values);
    state.textContent = "";
    renderLegendExamples();
  } catch (e) {
    state.textContent = e.message;
  }
}

// --- Legende
function renderLegend() {
  const total = meta.catalog.reduce((n, g) => n + g.items.length, 0);
  $("#ph-count").textContent = `(${total})`;
  $("#ph-table").innerHTML = meta.catalog.map((g) => `
    <div class="ph-group" data-group>
      <h4>${esc(g.group)}</h4>
      <table class="ph"><tbody>${g.items.map((it) => `
        <tr data-key="${it.key}" data-search="${esc((it.key + " " + it.desc + " " + g.group).toLowerCase())}">
          <td><button class="chip ghost" data-ph="${it.key}">{${it.key}}</button></td>
          <td>${esc(it.desc)}</td>
          <td class="ex muted"></td>
          <td class="kinds">${it.kinds.length === 5 ? `<span class="kb">alle</span>` : it.kinds.map((k) => `<span class="kb" title="${esc(meta.kinds[k])}">${KIND_ICON[k]}</span>`).join("")}</td>
        </tr>`).join("")}</tbody></table>
    </div>`).join("");
  $$("#ph-table [data-ph]").forEach((b) => b.addEventListener("click", () => insertPlaceholder(b.dataset.ph)));
  renderLegendExamples();
}
function renderLegendExamples() {
  $$("#ph-table tr[data-key]").forEach((tr) => {
    const v = examples[tr.dataset.key];
    const td = $(".ex", tr);
    td.textContent = v ? (v.length > 60 ? v.slice(0, 60) + "…" : v) : "";
    td.title = v || "";
  });
}
$("#ph-search").addEventListener("input", (e) => {
  const q = e.target.value.trim().toLowerCase();
  $$("#ph-table tr[data-key]").forEach((tr) => tr.classList.toggle("hidden", !!q && !tr.dataset.search.includes(q)));
  $$("#ph-table [data-group]").forEach((g) => g.classList.toggle("hidden", !$$("tr[data-key]:not(.hidden)", g).length));
});

// ------------------------------------------------------------ Speichern
$("#save").addEventListener("click", (e) => busy(e.target, async () => {
  try {
    settings = await api("/api/settings", { method: "PUT", body: draft });
    draft = clone(settings);
    fillForm();
    refreshAllPreviews();
    toast("Gespeichert");
    refreshStatus();
  } catch (err) { toast(err.message, true); }
}));
$("#discard").addEventListener("click", () => { draft = clone(settings); fillForm(); refreshAllPreviews(); });
window.addEventListener("beforeunload", (e) => {
  if (!$("#savebar").classList.contains("hidden")) e.preventDefault();
});

// ------------------------------------------------------------ Übersicht
const STATE_TEXT = { ok: "läuft", warn: "läuft (Hinweis)", error: "Fehler", idle: "wartet auf Einrichtung", start: "startet" };
const KIND_SHORT = { movie: "Film", show: "Serie", season: "Staffel", episode: "Folge", album: "Album" };
async function refreshStatus() {
  let s;
  try { s = await api("/api/status"); } catch { return; }
  const pill = $("#statepill");
  pill.className = "pill " + s.state;
  $("span", pill).textContent = s.running ? "prüft …" : (STATE_TEXT[s.state] || s.state);
  $("#st-msg").textContent = s.message || "–";
  $("#st-msg").title = s.message || "";
  $("#st-last").textContent = fmtTime(s.last_poll);
  $("#st-next").textContent = fmtIn(s.next_poll);
  const err = $("#st-err");
  err.textContent = s.last_error ? `${fmtTime(s.last_error_ts)} · ${s.last_error}` : "keiner";
  err.title = s.last_error || "";
  err.classList.toggle("muted", !s.last_error);

  const rows = s.history.map((h) => `
    <tr><td class="when">${fmtTime(h.ts)}</td>
    <td>${KIND_ICON[h.kind] || ""} ${esc(h.title)}${h.detail ? `<div class="err-detail">${esc(h.detail)}</div>` : ""}</td>
    <td class="muted">${esc(KIND_SHORT[h.kind] || h.kind)} · ${esc(h.library)}</td>
    <td><span class="badge ${esc(h.status)}">${esc(h.status)}</span></td></tr>`).join("");
  $("#history").innerHTML = rows || `<tr><td colspan="4" class="muted">Noch nichts angekündigt.</td></tr>`;
}

$("#run").addEventListener("click", (e) => busy(e.target, async () => {
  try {
    const r = await api("/api/run", { method: "POST", body: { libraries: selectedRunLibs(), scan: $("#run-scan").checked } });
    toast(r.message);
    burstLog();
  } catch (err) { toast(err.message, true); }
  setTimeout(refreshStatus, 1500);
}));

$("#test-send").addEventListener("click", (e) => busy(e.target, async () => {
  try {
    const r = await api("/api/test-send", { method: "POST", body: { libraries: selectedRunLibs() } });
    for (const x of r.results) {
      const failed = Object.values(x.results).filter(Boolean);
      toast(`${x.library}: ${x.title || "–"}` + (failed.length ? ` – Fehler: ${failed.join("; ")}` : " ✓"), failed.length > 0);
    }
  } catch (err) { toast(err.message, true); }
}));

// ------------------------------------------------------------ Log
const LEVELS = [["DEBUG", "Debug"], ["INFO", "Info"], ["WARNING", "Warnung"], ["ERROR", "Fehler"]];
const LEVEL_SHORT = { DEBUG: "debug", INFO: "info", WARNING: "warn", ERROR: "fehler", CRITICAL: "fehler" };
const lvl = (l) => (l === "CRITICAL" ? "ERROR" : l);
const store = (k, v) => { try { if (v === undefined) return JSON.parse(localStorage.getItem(k)); localStorage.setItem(k, JSON.stringify(v)); } catch { return null; } };
const logLines = [];   // alle bisher geholten Zeilen, älteste zuerst
let logLast = 0;

class LogView {
  constructor(root, id) {
    this.root = root;
    this.id = id;
    this.box = $(".log", root);
    this.search = $(".log-filter", root);
    this.on = new Set(store("log-lv-" + id) || ["INFO", "WARNING", "ERROR"]);
    $(".lvls", root).innerHTML = LEVELS.map(([l, t]) =>
      `<button data-l="${l}" class="${this.on.has(l) ? "on" : ""}"><i></i>${t} <small>0</small></button>`).join("");
    $$(".lvls button", root).forEach((b) => b.addEventListener("click", () => {
      const l = b.dataset.l;
      this.on.has(l) ? this.on.delete(l) : this.on.add(l);
      b.classList.toggle("on", this.on.has(l));
      store("log-lv-" + id, [...this.on]);
      this.apply();
    }));
    this.search.addEventListener("input", debounce(() => this.apply(), 150));
    this.reset();
  }
  visible(row) {
    const q = this.search.value.trim().toLowerCase();
    return this.on.has(row.dataset.level) && (!q || row.dataset.search.includes(q));
  }
  row(l, fresh) {
    const d = new Date(l.ts * 1000);
    const row = document.createElement("div");
    row.className = "ln " + l.level + (fresh ? " new" : "");
    row.dataset.level = lvl(l.level);
    row.dataset.search = l.msg.toLowerCase();
    row.innerHTML = `<time>${d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" })} ${d.toLocaleTimeString("de-DE")}</time>`
      + `<b>${esc(LEVEL_SHORT[l.level] || l.level)}</b><span>${esc(l.msg)}</span>`;
    if (!this.visible(row)) row.classList.add("hidden");
    return row;
  }
  add(lines, fresh = true) {   // neueste oben
    if (!lines.length) return;
    const frag = document.createDocumentFragment();
    for (let i = lines.length - 1; i >= 0; i--) frag.appendChild(this.row(lines[i], fresh));
    this.box.prepend(frag);
    while (this.box.children.length > 2000) this.box.lastChild.remove();
    this.apply(false);
  }
  reset() {
    this.box.innerHTML = "";
    this.add(logLines, false);
    this.apply();
  }
  apply(refilter = true) {
    const counts = { DEBUG: 0, INFO: 0, WARNING: 0, ERROR: 0 };
    let shown = 0;
    $$(".ln", this.box).forEach((r) => {
      counts[r.dataset.level]++;
      if (refilter) r.classList.toggle("hidden", !this.visible(r));
      if (!r.classList.contains("hidden")) shown++;
    });
    $$(".lvls button", this.root).forEach((b) => { $("small", b).textContent = counts[b.dataset.l]; });
    let empty = $(".empty", this.box);
    if (!shown && !empty) {
      empty = document.createElement("div");
      empty.className = "empty";
      this.box.appendChild(empty);
    }
    if (empty) {
      if (shown) empty.remove();
      else empty.textContent = $$(".ln", this.box).length ? "Keine Einträge für diesen Filter." : "Noch keine Einträge.";
    }
  }
}

const logViews = [new LogView($("#log-main"), "main"), new LogView($("#log-ov"), "ov")];
const logActive = () => $("#tab-log").classList.contains("active")
  || ($("#tab-overview").classList.contains("active") && !$("#log-ov").classList.contains("hidden"));

async function pollLog(force = false) {
  if (!force && !logActive()) return;
  let r;
  try { r = await api(`/api/log?after=${logLast}`); } catch { return; }
  if (!r.lines.length) return;
  logLines.push(...r.lines);
  if (logLines.length > 2000) logLines.splice(0, logLines.length - 2000);
  logLast = r.lines[r.lines.length - 1].id;
  logViews.forEach((v) => v.add(r.lines));
}
setInterval(pollLog, 2000);

function setOvLog(on) {
  $("#ov-log-toggle").checked = on;
  $("#log-ov").classList.toggle("hidden", !on);
  store("log-ov", on);
  if (on) pollLog();
}
$("#ov-log-toggle").addEventListener("change", (e) => setOvLog(e.target.checked));
setOvLog(store("log-ov") ?? true);

$("[data-log-clear]").addEventListener("click", async () => {
  try { await api("/api/log", { method: "DELETE" }); } catch (err) { return toast(err.message, true); }
  logLines.length = 0;
  logViews.forEach((v) => v.reset());
});
$("[data-log-run]").addEventListener("click", (e) => busy(e.target, async () => {
  try { toast((await api("/api/run", { method: "POST", body: {} })).message); burstLog(); } catch (err) { toast(err.message, true); }
}));

// nach dem Anstoßen einer Prüfung eine Weile schneller nachsehen
function burstLog() {
  let n = 0;
  const t = setInterval(() => { pollLog(true); if (++n > 40) clearInterval(t); }, 700);
}

// ------------------------------------------------------------ Lücken
let gapData = null;
let gapTimer = null;
let gapBusy = "";      // Serie, die gerade einzeln geprüft wird, oder "*" bei der ganzen Suche
const gapOpen = new Set();   // aufgeklappte Serien/Staffeln

$("#tvdb-test").addEventListener("click", (e) => busy(e.target, async () => {
  try { await api("/api/tvdb/test", { method: "POST", body: draft.tvdb }); toast("TheTVDB: Anmeldung klappt"); }
  catch (err) { toast(err.message, true); }
}));

// Sonarr: Auswahl für Ordner und Profil, der gespeicherte Wert bleibt auch ohne Verbindung stehen
let sonarrOpts = null;
function sonarrSelects() {
  const c = draft.sonarr;
  const roots = sonarrOpts?.roots || [], profiles = sonarrOpts?.profiles || [];
  const fill = (path, rows, cur, empty) => {
    if (cur && !rows.some(([v]) => v === cur)) rows = [[cur, sonarrOpts ? `${cur} (gibt es nicht mehr)` : String(cur)], ...rows];
    const el = $(`[data-path="${path}"]`);
    el.innerHTML = [[empty, empty === 0 ? "Automatisch (das erste)" : "Automatisch (wie die Plex-Bibliothek)"], ...rows].map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
    el.value = cur || empty;
  };
  fill("sonarr.root", roots.map((r) => [r, r]), c.root, "");
  fill("sonarr.profile", profiles.map((p) => [p.id, p.name]), c.profile, 0);
}
async function sonarrConnect() {
  sonarrOpts = await api("/api/sonarr/connect", { method: "POST", body: draft.sonarr });
  sonarrSelects();
  $("#sonarr-info").textContent = `Verbunden, Version ${sonarrOpts.version}` + (sonarrOpts.roots.length ? "" : " · In Sonarr ist noch kein Root Folder angelegt");
}
$("#sonarr-test").addEventListener("click", (e) => busy(e.target, async () => {
  try { await sonarrConnect(); } catch (err) { $("#sonarr-info").textContent = ""; toast(err.message, true); }
}));

let orders = {};       // TheTVDB-Folgen-ID -> Stand in Sonarr
let orderTimer = null;
let orderBusy = false;
async function loadOrders() {
  clearTimeout(orderTimer);
  let r;
  try { r = await api("/api/sonarr/orders"); } catch { return; }
  const changed = JSON.stringify(orders) !== JSON.stringify(r.orders);
  if (!r.error) orders = r.orders;
  if (r.error) toast(r.error, true);
  else if (changed && !orderBusy) renderGaps();
  const active = $("#tab-gaps").classList.contains("active");
  if (active && !r.error && Object.values(orders).some((o) => o.state !== "moved")) orderTimer = setTimeout(loadOrders, 15000);
}

// Weg zu Sonarr prüfen, allgemein oder für eine Folge
async function sonarrCheck(btn, body, title) {
  const box = $("#gap-check");
  box.classList.remove("hidden");
  box.innerHTML = `<p class="muted">${esc(title)}: wird geprüft … ${body.episode ? "Die Probesuche kann ein paar Minuten dauern." : ""}</p>`;
  box.scrollIntoView({ block: "center", behavior: "smooth" });
  await busy(btn, async () => {
    try {
      const { steps } = await api("/api/sonarr/check", { method: "POST", body });
      box.innerHTML = `<p><b>${esc(title)}</b></p><ul>${steps.map((s) => `<li class="${s.ok === true ? "good" : s.ok === false ? "bad" : "note"}">${esc(s.text)}</li>`).join("")}</ul>`;
    } catch (err) { box.innerHTML = ""; toast(err.message, true); }
  });
  if (body.episode) loadOrders();
}
$("#sonarr-check").addEventListener("click", (e) => sonarrCheck(e.target, {}, "Verbindung zu Sonarr"));

function sonarrInfo() {
  $("#gap-sonarr").classList.toggle("hidden", !settings.sonarr.key);
  const n = Object.values(orders).filter((o) => o.state === "wanted").length;
  $("#gap-sonarr-info").textContent = `Automatisch melden: ${settings.sonarr.auto ? "an" : "aus"}` + (n ? ` · ${nEp(n)} gemeldet, noch nichts gefunden` : "");
}

function renderGapLibs() {
  const box = $("#gap-libs");
  const shows = libraries.filter((l) => l.type === "show");
  if (!shows.length) {
    box.innerHTML = `<span class="muted">Keine Serien-Bibliothek gefunden – erst Plex verbinden.</span>`;
    return;
  }
  const saved = store("gap-libs");
  const on = (k) => (saved ? saved.includes(k) : settings.libraries.includes(k));
  box.innerHTML = shows.map((l) => `<label class="lib"><input type="checkbox" value="${esc(l.key)}" ${on(l.key) ? "checked" : ""}>
    ${LIB_ICON.show} ${esc(l.title)}</label>`).join("");
  $$("input", box).forEach((x) => x.addEventListener("change", () => store("gap-libs", gapLibs())));
}
const gapLibs = () => $$("#gap-libs input:checked").map((x) => x.value);

async function loadGaps() {
  try { gapData = await api("/api/gaps"); } catch (err) { return toast(err.message, true); }
  gapState(gapData.progress);
  renderGaps();
  loadOrders();
  if (gapData.progress.running) watchGaps();
}

function gapState(p) {
  $("#gap-run").disabled = p.running;
  gapBusy = p.running ? p.show || "*" : "";
  $("#gap-state").textContent = p.running ? p.show ? "Plex scannt, dann wird die Serie geprüft …" : `prüft … ${p.done}/${p.total || "?"} Serien`
    : p.error ? `Fehler: ${p.error}` : gapData?.report_error ? `Sonarr: ${gapData.report_error}` : gapData?.ts ? `Stand ${fmtTime(gapData.ts)} · ${gapData.libraries.join(", ")}` : "";
}

function watchGaps() {
  if (gapTimer) return;
  gapTimer = setInterval(async () => {
    let p;
    try { p = await api("/api/gaps/progress"); } catch { return; }
    gapState(p);
    if (p.running) return;
    clearInterval(gapTimer);
    gapTimer = null;
    if (p.error) toast(p.error, true);
    loadGaps();
  }, 1000);
}

// Herald prüft Serien auch von selbst neu – eine offene Liste dann nachladen
setInterval(async () => {
  if (gapTimer || !gapData || document.hidden || !$("#tab-gaps").classList.contains("active")) return;
  try { if ((await api("/api/gaps/progress")).rev !== gapData.rev) loadGaps(); } catch { /* nächstes Mal */ }
}, 30000);

$("#gap-run").addEventListener("click", async () => {
  const libs = gapLibs();
  if (!libs.length) return toast("Keine Serien-Bibliothek ausgewählt", true);
  try {
    toast((await api("/api/gaps/run", { method: "POST", body: { libraries: libs, fresh: $("#gap-fresh").checked } })).message);
    gapState({ running: true, done: 0, total: 0 });
    renderGaps();
    watchGaps();
  } catch (err) { toast(err.message, true); }
});

const epNum = (n) => String(n).padStart(2, "0");
const seasonName = (n) => (n === 0 ? "Specials" : `Staffel ${n}`);
const nEp = (n) => (n === 1 ? "1 Folge" : `${n} Folgen`);
const missText = (n) => (n === 1 ? "es fehlt 1 Folge" : `es fehlen ${n} Folgen`);

const fetchBtn = (r, eps, label) => `<button class="ghost gap-hide" data-fetch="${eps.map((e) => e.id).join(",")}" data-show="${esc(r.key)}" ${orderBusy || gapBusy ? "disabled" : ""} title="Sonarr sucht und lädt ${eps.length === 1 ? "diese Folge" : `diese ${eps.length} Folgen`}">${label}</button>`;

function gapEpisode(r, s, e, state, ign) {
  const info = [e.absolute ? `absolut ${e.absolute}` : "", e.aired ? new Date(e.aired + "T12:00").toLocaleDateString("de-DE") : "",
    e.german ? "" : "kein deutscher Titel"].filter(Boolean).join(" · ");
  const o = state === "missing" ? orders[e.id] : null;
  const find = state === "missing" && settings.sonarr.key && o?.state !== "loading"
    ? fetchBtn(r, [e], o ? "Nochmal suchen" : "Suchen")
      + `<button class="ghost gap-hide" data-why="${esc(e.id)}" data-show="${esc(r.key)}" data-title="${esc(`${r.title} S${epNum(s.season)}E${epNum(e.number)}`)}" title="Prüft jeden Schritt bis zu Sonarr, lädt nichts">Warum?</button>` : "";
  const [cls, text] = o ? [{ done: "ok", problem: "fehler" }[o.state] || "teilweise", o.text] : { missing: ["fehler", "fehlt"], unsure: ["teilweise", e.disk ? "Datei da" : "unsicher"], ok: ["ok", "passt"] }[state];
  const key = `ok:${r.key}:${e.id}`;
  const btn = state === "missing" || !e.id ? "" : `<button class="ghost gap-hide" data-ign="${esc(key)}" title="Die Datei ist richtig: Folge als vorhanden zählen">${ign.has(key) ? "Doch nicht" : "Passt so"}</button>`;
  return `<tr><td class="when">S${epNum(s.season)}E${epNum(e.number)}</td>
    <td>${esc(e.title || "(ohne Titel)")}${[...(e.why || []), ...(o?.why ? [o.why] : [])].map((w) => `<div class="why">${esc(w)}</div>`).join("")}</td>
    <td class="muted">${esc(info)}</td><td><span class="badge ${cls}">${text}</span>${btn}${find}</td></tr>`;
}

const GAP_SORT = {
  name: ["Name A–Z", () => 0],
  most: ["Meiste Lücken", (a, b) => b.miss - a.miss],
  least: ["Wenigste Lücken", (a, b) => (a.miss || Infinity) - (b.miss || Infinity) || 0],
  unsure: ["Unsichere zuerst", (a, b) => b.uns - a.uns],
  added: ["Neueste Serie zuerst", (a, b) => (b.r.added || 0) - (a.r.added || 0)],
};

function renderGaps() {
  sonarrInfo();
  const box = $("#gap-list");
  if (!gapData?.ts) {
    box.innerHTML = `<div class="card muted">Noch nicht gesucht. Die Suche liest nur, an Plex und deinen Dateien ändert sich nichts.</div>`;
    return;
  }
  const q = $("#gap-search").value.trim().toLowerCase();
  const german = $("#gap-german").checked;
  const showHidden = $("#gap-hidden").checked;
  const ign = new Set(gapData.ignored);
  const keep = (e) => !german || e.german;
  const hideBtn = (key) => `<button class="ghost gap-hide" data-ign="${esc(key)}">${ign.has(key) ? "Einblenden" : "Ausblenden"}</button>`;
  const det = (key, cls, head, body, open = gapOpen.has(key)) => `<details class="${cls}" data-open="${esc(key)}" ${open ? "open" : ""}><summary>${head}</summary>${body}</details>`;
  const checkBtn = (r) => `<button class="ghost gap-hide" data-recheck="${esc(r.key)}" ${gapBusy ? "disabled" : ""} title="Nach einer Korrektur: Plex scannt den Ordner der Serie, danach wird nur sie neu geprüft">${gapBusy === r.key ? "prüft …" : "Neu prüfen"}</button>`;

  const groups = new Map();   // Bibliothek (und Ordner, wenn sie mehrere hat) -> Serien
  for (const r of gapData.shows) {
    const id = `${r.library_key}|${r.folder || ""}`;
    if (!groups.has(id)) groups.set(id, { id, title: r.library, folder: r.folder || "", cards: [], failed: [], complete: 0 });
    const g = groups.get(id);
    if (q && !r.title.toLowerCase().includes(q)) continue;
    if (ign.has(r.key) && !showHidden) continue;
    if (r.error) { g.failed.push(r); continue; }
    const seasons = r.seasons.filter((s) => showHidden || !ign.has(`${r.key}:${s.season}`)).map((s) => {
      const fine = s.unsure.filter((e) => ign.has(`ok:${r.key}:${e.id}`));
      return { ...s, have: s.have + fine.length, fine: showHidden ? fine : [],
               missing: s.missing.filter(keep), unsure: s.unsure.filter((e) => keep(e) && !fine.includes(e)) };
    }).filter((s) => s.missing.length || s.unsure.length || s.fine.length);
    const miss = seasons.reduce((n, s) => n + s.missing.length, 0);
    const uns = seasons.reduce((n, s) => n + s.unsure.length, 0);
    if (!seasons.length && !r.conflicts.length && !r.unknown.length) { g.complete++; continue; }
    const body = seasons.map((s) => {
      const key = `${r.key}:${s.season}`;
      const all = s.missing.length && !s.have && !s.unsure.length;
      const txt = [s.missing.length ? (all ? `fehlt ganz (${nEp(s.missing.length)})` : missText(s.missing.length)) : "",
        s.unsure.length ? `${s.unsure.length} unsicher` : ""].filter(Boolean).join(", ") || "nichts offen";
      const open = s.missing.filter((e) => e.id && !orders[e.id]);
      const eps = [...s.missing.map((e) => [e, "missing"]), ...s.unsure.map((e) => [e, "unsure"]), ...s.fine.map((e) => [e, "ok"])]
        .sort((a, b) => a[0].number - b[0].number);
      return det(key, "gap-season", `<b>${seasonName(s.season)}:</b> ${txt} <span class="muted">${s.have}/${s.total} vorhanden</span>${open.length > 1 && settings.sonarr.key ? fetchBtn(r, open, `${open.length} Folgen suchen`) : ""}${hideBtn(key)}`,
        `<table>${eps.map(([e, st]) => gapEpisode(r, s, e, st, ign)).join("")}</table>`);
    }).join("")
      + (r.conflicts.length ? det(r.key + ":c", "gap-season", `<b>Widersprüche:</b> ${r.conflicts.length}`,
        `<p class="muted">Gezählt wurde nach dem Folgennamen im Dateinamen.</p><table>${r.conflicts.map((c) => `<tr><td>${esc(c.file)}</td><td>Name: ${esc(c.name)}<br>${esc(c.source)}: ${esc(c.other)}</td></tr>`).join("")}</table>`) : "")
      + (r.unknown.length ? det(r.key + ":u", "gap-season", `<b>Nicht zugeordnet:</b> ${r.unknown.length} Datei(en)`,
        `<table>${r.unknown.map((f) => `<tr><td>${esc(f)}</td></tr>`).join("")}</table>`) : "");
    const sum = [miss ? missText(miss) : "", uns ? `${uns} unsicher` : ""].filter(Boolean).join(", ") || "Hinweise";
    g.cards.push({ r, miss, uns, html: det(r.key, "card gap-show", `<b>${esc(r.title)}</b><span class="sep"></span><span>${sum}</span>${checkBtn(r)}${hideBtn(r.key)}`,
      `<p class="muted"><a href="https://thetvdb.com/dereferrer/series/${esc(r.tvdb_id)}" target="_blank" rel="noopener">TheTVDB</a>${r.shifted ? " · Die Nummern in Dateien oder Plex weichen hier laufend von TheTVDB ab, deshalb zählt nur der Folgenname." : ""}</p>${body}`) });
  }

  const sorts = store("gap-sort") || {};
  const closed = store("gap-closed") || [];
  const list = [...groups.values()].filter((g) => g.cards.length || g.failed.length || (g.complete && !q))
    .sort((a, b) => a.title.localeCompare(b.title, "de") || a.folder.localeCompare(b.folder, "de"));
  box.innerHTML = list.map((g) => {
    const sort = GAP_SORT[sorts[g.id]] ? sorts[g.id] : "name";
    g.cards.sort((a, b) => GAP_SORT[sort][1](a, b) || a.r.title.localeCompare(b.r.title, "de"));
    const total = (k) => g.cards.reduce((n, c) => n + c[k], 0);
    const sum = [`${total("miss")} fehlen`, `${total("uns")} unsicher`, `${g.complete} Serie(n) ohne Lücken`].join(" · ");
    const failed = g.failed.length ? det("failed:" + g.id, "card gap-show", `<b>Nicht prüfbar</b><span class="sep"></span>${g.failed.length} Serie(n)`,
      `<table>${g.failed.map((r) => `<tr><td>${esc(r.title)}</td><td class="muted">${esc(r.error)}</td><td>${checkBtn(r)} ${hideBtn(r.key)}</td></tr>`).join("")}</table>`) : "";
    return det("g:" + g.id, "gap-group", `<b>${LIB_ICON.show} ${esc(g.title)}</b>${g.folder ? ` <span class="muted">${esc(g.folder)}</span>` : ""}
      <span class="muted">${sum}</span><span class="sep"></span>
      <select data-gapsort="${esc(g.id)}" title="Sortierung in diesem Ordner">${Object.entries(GAP_SORT).map(([k, [t]]) => `<option value="${k}" ${k === sort ? "selected" : ""}>${t}</option>`).join("")}</select>`,
      g.cards.map((c) => c.html).join("") + failed, !closed.includes("g:" + g.id));
  }).join("") || `<div class="muted gap-foot">Nichts anzuzeigen</div>`;
}

$("#gap-list").addEventListener("change", (e) => {
  if (!e.target.dataset?.gapsort) return;
  store("gap-sort", { ...(store("gap-sort") || {}), [e.target.dataset.gapsort]: e.target.value });
  renderGaps();
});
$("#gap-list").addEventListener("toggle", (e) => {
  const k = e.target.dataset?.open;
  if (k?.startsWith("g:")) {   // Ordner sind offen, bis man sie zuklappt
    const c = new Set(store("gap-closed") || []);
    e.target.open ? c.delete(k) : c.add(k);
    store("gap-closed", [...c]);
  } else if (k) e.target.open ? gapOpen.add(k) : gapOpen.delete(k);
}, true);
$("#gap-list").addEventListener("click", async (e) => {
  if (e.target.closest("[data-gapsort]")) return;
  const re = e.target.closest("[data-recheck]");
  if (re) {
    e.preventDefault();
    try {
      await api("/api/gaps/run", { method: "POST", body: { show: re.dataset.recheck } });
      gapState({ running: true, done: 0, total: 1, show: re.dataset.recheck });
      renderGaps();
      watchGaps();
      loadOrders();
    } catch (err) { toast(err.message, true); }
    return;
  }
  const w = e.target.closest("[data-why]");
  if (w) {
    e.preventDefault();
    return sonarrCheck(w, { show: w.dataset.show, episode: Number(w.dataset.why) }, w.dataset.title);
  }
  const f = e.target.closest("[data-fetch]");
  if (f) {
    e.preventDefault();
    orderBusy = true;
    renderGaps();
    toast("Sonarr wird beauftragt …");
    try {
      toast((await api("/api/sonarr/search", { method: "POST", body: { show: f.dataset.show, episodes: f.dataset.fetch.split(",").map(Number) } })).message);
    } catch (err) { toast(err.message, true); }
    orderBusy = false;
    await loadOrders();
    renderGaps();
    return;
  }
  const b = e.target.closest("[data-ign]");
  if (!b) return;
  e.preventDefault();   // nicht auf- oder zuklappen
  try {
    gapData.ignored = (await api("/api/gaps/ignore", { method: "POST", body: { key: b.dataset.ign, on: !gapData.ignored.includes(b.dataset.ign) } })).ignored;
    renderGaps();
  } catch (err) { toast(err.message, true); }
});
$("#gap-search").addEventListener("input", debounce(renderGaps, 150));
for (const id of ["gap-german", "gap-hidden"]) {
  $("#" + id).checked = !!store(id);
  $("#" + id).addEventListener("change", (e) => { store(id, e.target.checked); renderGaps(); });
}

// ------------------------------------------------------------ Start
(async function init() {
  [meta, settings] = await Promise.all([api("/api/meta"), api("/api/settings")]);
  $("#appname").textContent = meta.name;
  $("#version").textContent = "v" + meta.version;
  document.title = meta.name;
  draft = clone(settings);
  fillForm();
  refreshStatus();
  setInterval(refreshStatus, 5000);
  const tab = location.hash.slice(1);
  if (settings.sonarr.url && settings.sonarr.key) sonarrConnect().catch(() => {});
  if (settings.plex.url && settings.plex.token) {
    await connect(true);
    if (tab) $(`nav button[data-tab="${tab}"]`)?.click();
  } else {
    $("nav button[data-tab='settings']").click();
  }
})();
