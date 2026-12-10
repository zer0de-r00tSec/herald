"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

let settings = null;   // gespeicherter Stand
let draft = null;      // Stand im Formular
let meta = null;
let libraries = [];    // von Plex geladen
let lastField = null;  // für Platzhalter-Einfügen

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
  setTimeout(() => el.remove(), isErr ? 7000 : 3500);
}

const getPath = (o, p) => p.split(".").reduce((a, k) => (a == null ? a : a[k]), o);
function setPath(o, p, v) {
  const keys = p.split(".");
  const last = keys.pop();
  keys.reduce((a, k) => (a[k] ??= {}), o)[last] = v;
}
const clone = (o) => JSON.parse(JSON.stringify(o));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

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
  location.hash = b.dataset.tab;
}));
if (location.hash) $(`nav button[data-tab="${location.hash.slice(1)}"]`)?.click();

// ------------------------------------------------------------ Formular <-> draft
function fillForm() {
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
  if (el.type === "number") v = parseInt(v || "0", 10);
  setPath(draft, el.dataset.path, v);
  markDirty();
}

document.addEventListener("input", (e) => { if (e.target.dataset?.path) readField(e.target); });
document.addEventListener("change", (e) => { if (e.target.dataset?.path) readField(e.target); });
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
const LIB_ICON = { movie: "🎬", show: "📺", artist: "🎵" };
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
  const sel = $("#preview-lib");
  const enabled = libraries.filter((l) => settings?.libraries.includes(l.key));
  sel.innerHTML = enabled.length
    ? enabled.map((l) => `<option value="${esc(l.key)}">${esc(l.title)}</option>`).join("")
    : `<option value="">keine Bibliothek aktiv</option>`;
  $("#preview").disabled = !enabled.length;
}

async function connect(silent = false) {
  try {
    const r = await api("/api/plex/connect", { method: "POST", body: draft.plex });
    libraries = r.libraries;
    $("#plex-info").textContent = `✓ ${r.name}${r.version ? " · " + r.version.split("-")[0] : ""}`;
    renderLibraries();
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
const KIND_LABEL = { movie: "🎬 Filme", episode: "📺 Serien", album: "🎵 Musik" };
function renderTemplates() {
  const box = $("#tpls");
  box.innerHTML = Object.keys(KIND_LABEL).map((k) => `
    <div class="card tpl">
      <div class="row"><h3>${KIND_LABEL[k]}</h3><button class="ghost right" data-reset="${k}">Standard</button></div>
      <div class="fields">
        <label>Titel<input data-path="templates.${k}.title"></label>
        <label>Text<textarea data-path="templates.${k}.body"></textarea></label>
      </div>
      <div class="chips">${(meta?.placeholders[k] || []).map((p) => `<button class="chip ghost" data-ph="${p}">{${p}}</button>`).join("")}</div>
    </div>`).join("");
  $$("[data-path]", box).forEach((el) => { el.value = getPath(draft, el.dataset.path) ?? ""; });
  $$("[data-ph]", box).forEach((b) => b.addEventListener("click", () => {
    const card = b.closest(".tpl");
    const field = lastField && card.contains(lastField) ? lastField : $("textarea", card);
    const ins = `{${b.dataset.ph}}`;
    const [s, e] = [field.selectionStart ?? field.value.length, field.selectionEnd ?? field.value.length];
    field.value = field.value.slice(0, s) + ins + field.value.slice(e);
    field.focus();
    field.setSelectionRange(s + ins.length, s + ins.length);
    readField(field);
  }));
  $$("[data-reset]", box).forEach((b) => b.addEventListener("click", () => {
    const k = b.dataset.reset;
    draft.templates[k] = clone(meta.default_templates[k]);
    renderTemplates();
    markDirty();
  }));
}

// ------------------------------------------------------------ Speichern
$("#save").addEventListener("click", (e) => busy(e.target, async () => {
  try {
    settings = await api("/api/settings", { method: "PUT", body: draft });
    draft = clone(settings);
    fillForm();
    toast("Gespeichert");
    refreshStatus();
  } catch (err) { toast(err.message, true); }
}));
$("#discard").addEventListener("click", () => { draft = clone(settings); fillForm(); });
window.addEventListener("beforeunload", (e) => {
  if (!$("#savebar").classList.contains("hidden")) e.preventDefault();
});

// ------------------------------------------------------------ Übersicht
const STATE_TEXT = { ok: "läuft", warn: "läuft (Hinweis)", error: "Fehler", idle: "wartet auf Einrichtung", start: "startet" };
async function refreshStatus() {
  let s;
  try { s = await api("/api/status"); } catch { return; }
  const pill = $("#statepill");
  pill.className = "pill " + s.state;
  $("span", pill).textContent = STATE_TEXT[s.state] || s.state;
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
    <td>${esc(h.title)}${h.detail ? `<div class="err-detail">${esc(h.detail)}</div>` : ""}</td>
    <td class="muted">${esc(h.library)}</td>
    <td><span class="badge ${esc(h.status)}">${esc(h.status)}</span></td></tr>`).join("");
  $("#history").innerHTML = rows || `<tr><td colspan="4" class="muted">Noch nichts angekündigt.</td></tr>`;
}

$("#run").addEventListener("click", (e) => busy(e.target, async () => {
  await api("/api/run", { method: "POST" });
  toast("Prüfung gestartet");
  setTimeout(refreshStatus, 1500);
}));

$("#preview").addEventListener("click", (e) => busy(e.target, async () => {
  const key = $("#preview-lib").value;
  if (!key) return;
  try {
    const r = await api(`/api/preview/${encodeURIComponent(key)}`, { method: "POST" });
    const failed = Object.entries(r.results).filter(([, v]) => v);
    toast(`Gesendet: ${r.title}` + (failed.length ? ` – Fehler: ${failed.map(([, v]) => v).join("; ")}` : ""), failed.length > 0);
  } catch (err) {
    const res = err.data?.results;
    toast(res ? Object.values(res).filter(Boolean).join("; ") : err.message, true);
  }
}));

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
  if (settings.plex.url && settings.plex.token) connect(true);
  else $("nav button[data-tab='settings']").click();
})();
