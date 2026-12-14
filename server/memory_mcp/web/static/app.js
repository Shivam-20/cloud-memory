/* memory — web UI client logic
 *
 * A dependency-free single-page app. Talks to the FastAPI JSON API.
 * Tabs: Dashboard, Configure, Memories, Tokens, Help.
 * Every API call goes through `api()` which normalizes the {ok, error, ...}
 * envelope into {ok, data, error}.
 */

"use strict";

// ── Small DOM helpers ────────────────────────────────────────────────────
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const TOKEN_KEY = "memory.theme";
const API_TOKEN_STORAGE_KEY = "memory.api_token";
const MEM_STATUS_KEY = "memory.list_status";

// ── State ────────────────────────────────────────────────────────────────
let SCHEMA = { fields: [], types: [], scopes: [], defaults: {} };
let selectedMemoryId = null;
let memoriesView = "list";
let selectedMemoryContent = "";
let selectedMemoryDoc = null;
let currentTab = "dashboard";
let memoryRowsCache = [];
let memPage = 1;
let memPageSize = 20;
let memTotal = 0;
let memTotalPages = 1;
let memFocusIndex = -1;
let selectedMemIds = new Set();
let auditPage = 1;
let auditTotal = 0;
let auditUser = "";
let auditAction = "";
let previewMode = "rendered";  // "rendered" | "raw"
let metaCollapsed = true;  // metadata grid hidden until toggled
let storeDirty = false;  // true once the Store/Edit form is edited

// Cap the rendered preview HTML so a huge memory cannot freeze the UI.
const MAX_PREVIEW_HTML = 50000;

// ── Hash routing ─────────────────────────────────────────────────────────
const VALID_TABS = ["dashboard", "configure", "memories", "workspaces", "tokens", "audit", "skill", "help"];
let isRouting = false;

const RouteState = window.MemoryRouteState;
// Canonical route state drives both the Memories controls and organization UI.
let memRouteOnly = { workspace: "", tags: [], tag_match: "any", sort: "", view: "", extras: [] };
// Context key of the last-requested result set; bulk selection is dropped
// whenever it changes (workspace, filters, saved view, page, …).
let memSelectionContext = null;
const organizationUI = {
  enabled: document.body?.dataset?.memoryOrgUi === "1",
  loaded: false,
  workspaces: [],
  tags: [],
  views: [],
  permissions: [],
  workspaceAccess: "all",
  workspace: "",
  error: "",
  failedBulk: null,
  dialogSubmit: null,
};

function parseHash() {
  // `search` keeps repeated keys (tags=a&tags=b); never flatten it for Memories.
  return RouteState.splitHash(window.location.hash);
}

function setRoute(tab, id = null, params = {}, { replace = false } = {}) {
  let path = tab === "dashboard" ? "" : tab;
  if (id) path += "/" + id;
  const qs = new URLSearchParams(params).toString();
  const hash = `#/${path}${qs ? "?" + qs : ""}`;
  const url = hash === "#/" ? "#/" : hash;
  if (window.location.hash === url) return;
  if (replace) history.replaceState(null, "", url);
  else history.pushState(null, "", url);
}

function setSelectValue(el, value, fallback) {
  if (!el) return;
  const want = String(value == null ? "" : value);
  const has = Array.from(el.options || []).some((o) => o.value === want);
  el.value = has ? want : fallback;
}

/** Current Memories route state from controls + route-only fields. */
function readMemState() {
  return RouteState.normalize({
    ...memRouteOnly,
    layout: memoriesView,
    q: (($("#mem-query") || {}).value || "").trim(),
    type: ($("#mem-type") || {}).value || "all",
    scope: ($("#mem-scope") || {}).value || "all",
    days: ($("#mem-days") || {}).value || "",
    agent: (($("#mem-agent") || {}).value || "").trim(),
    status: ($("#mem-status-filter") || {}).value || "active",
    mode: ($("#mem-mode") || {}).value || "hybrid",
    page: memPage,
    page_size: ($("#mem-page-size") || {}).value || 20,
  });
}

/** Apply a (parsed) route state to every Memories control. Absent = default. */
function applyMemState(state) {
  const s = RouteState.normalize(state);
  memRouteOnly = {
    workspace: s.workspace, tags: s.tags.slice(), tag_match: s.tag_match,
    sort: s.sort, view: s.view, extras: s.extras.slice(),
  };
  const q = $("#mem-query");
  if (q) q.value = s.q;
  setSelectValue($("#mem-type"), s.type, "all");
  setSelectValue($("#mem-scope"), s.scope, "all");
  setSelectValue($("#mem-days"), s.days, "");
  const a = $("#mem-agent");
  if (a) a.value = s.agent;
  setSelectValue($("#mem-status-filter"), s.status, "active");
  setSelectValue($("#mem-mode"), s.mode, "hybrid");
  setSelectValue($("#mem-page-size"), String(s.page_size), "20");
  memPage = s.page;
  syncMemStatusSeg();
  if (s.layout !== memoriesView) setMemoriesView(s.layout);
  syncOrgTagMatch();
  syncOrgWorkspaceControls();
}

/** Write the current Memories state (+ open memory id) to the hash. */
function syncMemRoute({ replace = false } = {}) {
  if (currentTab !== "memories" || isRouting) return;
  const url = RouteState.toHash(readMemState(), selectedMemoryId);
  if (window.location.hash === url) return;
  if (replace) history.replaceState(null, "", url);
  else history.pushState(null, "", url);
}

function routeFromHash() {
  if (!AUTH.authenticated) return; // stay on the landing; boot() routes after login
  const { tab, id, search: params } = parseHash();
  if (!VALID_TABS.includes(tab)) {
    activateTab("dashboard");
    return;
  }
  if (ADMIN_ONLY_TABS.includes(tab) && AUTH.kind === "token") {
    // Token sessions must not reach cookie-only admin panels via #/configure etc.
    activateTab("dashboard");
    return;
  }
  if (tab === "memories") {
    // Hash is the source of truth: reset every control to the URL state so
    // back/forward cannot leave stale filters behind.
    applyMemState(RouteState.parse(params));
    selectedMemoryId = id || null;
  }
  isRouting = true;
  activateTab(tab);
  isRouting = false;
  if (tab === "memories") {
    // Canonicalise (drop invalid values, normalise legacy keys) in place.
    syncMemRoute({ replace: true });
    if (id) selectMemory(id);
  }
}

// ── Left sidebar menu + customization ───────────────────────────────────
const MENU_KEY = "memory.menu.settings";
const TAB_LABELS = {
  dashboard: "Dashboard",
  configure: "Configure",
  memories: "Memories",
  workspaces: "Workspaces",
  tokens: "Users",
  audit: "Audit",
  skill: "Skill",
  help: "Help",
};
const TAB_ICONS = {
  dashboard: "⌂",
  configure: "⚙",
  memories: "☰",
  workspaces: "▦",
  tokens: "🔑",
  audit: "🕘",
  skill: "✦",
  help: "?",
};

function getMenuHidden() {
  try {
    const raw = JSON.parse(localStorage.getItem(MENU_KEY) || "{}");
    return Array.isArray(raw.hidden) ? raw.hidden : [];
  } catch {
    return [];
  }
}

function saveMenuHidden(hidden) {
  const raw = JSON.parse(localStorage.getItem(MENU_KEY) || "{}");
  raw.hidden = hidden;
  localStorage.setItem(MENU_KEY, JSON.stringify(raw));
}

const MENU_MODES = ["both", "left", "top"];
const MENU_MODE_LABELS = {
  both: "Both (left + top)",
  left: "Left sidebar only",
  top: "Top tabs only",
};

function getMenuMode() {
  try {
    const raw = JSON.parse(localStorage.getItem(MENU_KEY) || "{}");
    return MENU_MODES.includes(raw.mode) ? raw.mode : "top";
  } catch {
    return "top";
  }
}

function saveMenuMode(mode) {
  const raw = JSON.parse(localStorage.getItem(MENU_KEY) || "{}");
  raw.mode = MENU_MODES.includes(mode) ? mode : "top";
  localStorage.setItem(MENU_KEY, JSON.stringify(raw));
}

function applyMenuMode() {
  document.body.dataset.menuMode = getMenuMode();
}

function renderMenu() {
  const nav = $("#app-menu-nav");
  if (!nav) return;
  const hidden = getMenuHidden();
  const visible = VALID_TABS
    .filter((t) => t !== "workspaces" || organizationUI.enabled)
    .filter((t) => !hidden.includes(t));
  // Always keep at least one item so the menu is never empty.
  const shown = visible.length ? visible : ["dashboard"];
  nav.innerHTML = "";
  shown.forEach((tab) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "app-menu-item" + (tab === currentTab ? " active" : "");
    btn.dataset.tab = tab;
    btn.innerHTML = `<span class="app-menu-ico" aria-hidden="true">${TAB_ICONS[tab] || ""}</span><span>${TAB_LABELS[tab] || tab}</span>`;
    btn.addEventListener("click", () => activateTab(tab));
    nav.appendChild(btn);
  });
}

function updateMenuActive(name) {
  $$(".app-menu-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === name);
  });
}

function renderMenuSettings() {
  const list = $("#menu-settings-list");
  if (!list) return;
  const hidden = getMenuHidden();
  const mode = getMenuMode();
  list.innerHTML = "";
  // Navigation mode: left sidebar, top tabs, or both.
  const modeWrap = document.createElement("div");
  modeWrap.className = "menu-settings-mode";
  modeWrap.innerHTML = `<div class="menu-settings-mode-title">Navigation</div>` +
    MENU_MODES.map((m) =>
      `<label class="menu-settings-item"><input type="radio" name="menu-mode" value="${m}" ${mode === m ? "checked" : ""}><span>${MENU_MODE_LABELS[m] || m}</span></label>`
    ).join("");
  modeWrap.querySelectorAll("input[name='menu-mode']").forEach((r) => {
    r.addEventListener("change", () => {
      if (r.checked) {
        saveMenuMode(r.value);
        applyMenuMode();
      }
    });
  });
  list.appendChild(modeWrap);
  const sep = document.createElement("div");
  sep.className = "menu-settings-sep";
  sep.textContent = "Sections";
  list.appendChild(sep);
  VALID_TABS.forEach((tab) => {
    const label = document.createElement("label");
    label.className = "menu-settings-item";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = !hidden.includes(tab);
    cb.dataset.tab = tab;
    const span = document.createElement("span");
    span.textContent = TAB_LABELS[tab] || tab;
    label.append(cb, span);
    label.addEventListener("change", () => {
      const h = getMenuHidden();
      if (cb.checked) {
        const i = h.indexOf(tab);
        if (i >= 0) h.splice(i, 1);
      } else if (!h.includes(tab)) {
        h.push(tab);
      }
      saveMenuHidden(h);
      renderMenu();
    });
    list.appendChild(label);
  });
}

// ── Toasts ───────────────────────────────────────────────────────────────
function showToast(message, kind = "info", ms = 3500) {
  const root = $("#toast-root");
  if (!root || !message) return;
  const el = document.createElement("div");
  el.className = `toast toast--${kind === "ok" ? "ok" : kind === "err" ? "err" : kind === "warn" ? "warn" : "info"}`;
  el.setAttribute("role", "status");
  el.textContent = message;
  root.appendChild(el);
  const t = setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.2s";
    setTimeout(() => el.remove(), 200);
  }, ms);
  el.addEventListener("click", () => {
    clearTimeout(t);
    el.remove();
  });
}

// ── Time / markdown helpers ──────────────────────────────────────────────
function formatMemDetailSubtitle(doc) {
  if (!doc || typeof doc !== "object") return "";
  const parts = [];
  if (doc.type) parts.push(String(doc.type));
  let scopeLabel = doc.scope || "";
  if (doc.project) scopeLabel = scopeLabel ? `${scopeLabel}/${doc.project}` : String(doc.project);
  if (scopeLabel && scopeLabel !== "global") parts.push(scopeLabel);
  if (doc.agent) parts.push(String(doc.agent));
  const when = relativeTime(doc.updated_at || doc.created_at);
  if (when) parts.push(when);
  if (doc.archived_at) parts.push("archived");
  return parts.length ? parts.join(" · ") : "—";
}

function setMemDetailHeader(docOrNull, { loading = false } = {}) {
  const titleEl = $("#mem-detail-title");
  const meta = $("#mem-detail-meta");
  const pills = $("#mem-detail-pills");
  if (loading) {
    if (titleEl) titleEl.textContent = "Loading…";
    if (meta) {
      meta.hidden = false;
      meta.textContent = "Fetching markdown…";
    }
    if (pills) {
      pills.hidden = true;
      pills.innerHTML = "";
    }
    return;
  }
  if (!docOrNull) {
    if (titleEl) titleEl.textContent = "Select a memory";
    if (meta) {
      meta.hidden = false;
      meta.textContent = "Choose a row in the list to read the full markdown.";
    }
    if (pills) {
      pills.hidden = true;
      pills.innerHTML = "";
    }
    return;
  }
  const doc = docOrNull;
  const title = (doc.title || "").trim() || (doc.snippet || "").trim().slice(0, 120) || "(untitled)";
  if (titleEl) {
    titleEl.textContent = title;
    titleEl.title = (doc.title || doc.snippet || doc.id || "").trim();
  }
  const subtitle = formatMemDetailSubtitle(doc);
  const idShort = doc.id ? String(doc.id).slice(0, 12) : "";
  if (pills) {
    const items = [];
    if (doc.type) items.push({ text: String(doc.type), id: false });
    let scopeLabel = doc.scope || "";
    if (doc.project) scopeLabel = scopeLabel ? `${scopeLabel}/${doc.project}` : String(doc.project);
    if (scopeLabel) items.push({ text: scopeLabel, id: false });
    if (doc.agent) items.push({ text: String(doc.agent), id: false });
    const when = relativeTime(doc.updated_at || doc.created_at);
    if (when && when !== "—") items.push({ text: when, id: false });
    if (doc.archived_at) items.push({ text: "archived", id: false });
    if (idShort) items.push({ text: idShort, id: true });
    pills.innerHTML = items
      .map((it) => `<span class="memv-pill${it.id ? " memv-pill--id" : ""}">${escapeHtml(it.text)}</span>`)
      .join("");
    pills.hidden = items.length === 0;
    if (meta) {
      meta.hidden = items.length > 0;
      meta.textContent = subtitle;
    }
  } else if (meta) {
    meta.hidden = false;
    meta.textContent = subtitle;
    const idHint = idShort ? ` · ${idShort}…` : "";
    if (idHint && meta.textContent !== "—") meta.textContent += idHint;
  }
}

function relativeTime(iso) {
  if (!iso) return "—";
  // Naive ISO (no Z/offset) is UTC from our API — force Z so local TZ is correct.
  let s = String(iso);
  if (
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(s) &&
    !/[zZ]|[+-]\d{2}:?\d{2}$/.test(s)
  ) {
    s += "Z";
  }
  const t = Date.parse(s);
  if (Number.isNaN(t)) return String(iso).replace("T", " ").slice(0, 16);
  const sec = Math.round((Date.now() - t) / 1000);
  if (sec < 45) return "just now";
  if (sec < 3600) return `${Math.floor(sec / 60)}m ago`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}h ago`;
  if (sec < 86400 * 30) return `${Math.floor(sec / 86400)}d ago`;
  return new Date(t).toLocaleDateString();
}

function shortRelativeTime(iso) {
  const rel = relativeTime(iso);
  if (rel === "just now") return "now";
  if (rel === "—") return "—";
  return rel.replace(/ ago$/, "");
}

function parseApiTime(iso) {
  if (!iso) return NaN;
  let s = String(iso);
  if (
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(s) &&
    !/[zZ]|[+-]\d{2}:?\d{2}$/.test(s)
  ) {
    s += "Z";
  }
  return Date.parse(s);
}

function memoryActivityVerb(row) {
  const created = parseApiTime(row.created_at);
  const updated = parseApiTime(row.updated_at || row.created_at);
  if (Number.isNaN(created) || Number.isNaN(updated)) return "Updated";
  return updated - created > 60_000 ? "Updated" : "Stored";
}

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/** Sanitize markdown-rendered HTML: keep a safe element/attribute allowlist,
 *  unwrap disallowed tags (preserve text), drop every on* handler, and only
 *  allow http(s)/mailto: hrefs. */
function sanitizeHtml(html) {
  const doc = new DOMParser().parseFromString(html, "text/html");
  const allowed = new Set([
    "p", "br", "h1", "h2", "h3", "ul", "ol", "li",
    "strong", "em", "code", "pre", "blockquote", "a", "span", "mark",
  ]);
  const walker = document.createTreeWalker(doc.body, NodeFilter.SHOW_ELEMENT);
  const seen = [];
  // Advance with nextNode()'s return value — currentNode can stay on the last
  // element after nextNode() returns null (infinite loop if we only test it).
  let node = walker.nextNode();
  while (node) {
    seen.push(node);
    node = walker.nextNode();
  }
  for (const el of seen) {
    const tag = el.tagName.toLowerCase();
    if (!allowed.has(tag)) {
      // Unwrap: move children up instead of deleting text.
      while (el.firstChild) el.parentNode.insertBefore(el.firstChild, el);
      el.remove();
      continue;
    }
    // Keep only allow-listed attributes; drop every on* handler.
    const attrs = [...el.attributes];
    for (const attr of attrs) {
      const name = attr.name.toLowerCase();
      if (name.startsWith("on")) {
        el.removeAttribute(attr.name);
        continue;
      }
      if (el.tagName.toLowerCase() === "a") {
        if (["href", "target", "rel"].includes(name)) {
          if (name === "href") {
            const url = attr.value;
            if (!/^https?:\/\//i.test(url) && !/^mailto:/i.test(url)) {
              el.removeAttribute(attr.name);
            }
          }
          continue;
        }
        el.removeAttribute(attr.name);
        continue;
      }
      if ((el.tagName.toLowerCase() === "code" || el.tagName.toLowerCase() === "span") && name === "class") {
        continue;
      }
      el.removeAttribute(attr.name);
    }
  }
  return doc.body.innerHTML;
}

function escapeRegex(s) {
  return String(s ?? "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// Escape text, then highlight a case-insensitive match (already-escaped query).
function highlightEscaped(text, q) {
  let t = escapeHtml(text);
  if (q && String(q).trim()) {
    const pat = escapeRegex(escapeHtml(String(q).trim()));
    t = t.replace(new RegExp(pat, "gi"), "<mark>$&</mark>");
  }
  return t;
}

/** Minimal safe markdown → HTML (escape first, then light formatting). */
function renderMarkdown(src) {
  let text = String(src || "").replace(/\r\n/g, "\n");
  // Extract fenced code blocks
  const blocks = [];
  text = text.replace(/```([\w-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const i = blocks.length;
    blocks.push(
      `<pre><code class="lang-${escapeHtml(lang)}">${escapeHtml(code.replace(/\n$/, ""))}</code></pre>`
    );
    return `\u0000B${i}\u0000`;
  });
  text = escapeHtml(text);
  // Headings
  text = text.replace(/^### (.+)$/gm, "<h3>$1</h3>");
  text = text.replace(/^## (.+)$/gm, "<h2>$1</h2>");
  text = text.replace(/^# (.+)$/gm, "<h1>$1</h1>");
  // Blockquotes
  text = text.replace(/^&gt; (.+)$/gm, "<blockquote>$1</blockquote>");
  // Unordered lists
  text = text.replace(/^(?:[-*] .+(\n|$))+?/gm, (block) => {
    const items = block
      .trim()
      .split("\n")
      .map((l) => l.replace(/^[-*] /, ""))
      .map((l) => `<li>${l}</li>`)
      .join("");
    return `<ul>${items}</ul>`;
  });
  // Inline
  text = text.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  // Images: do not load external images; show them as a link instead.
  text = text.replace(
    /!\[([^\]]*)\]\(([^)\s]+)\)/g,
    (_, alt, url) => {
      const safeUrl = /^https?:\/\//i.test(url) ? url : "";
      const label = alt || "image";
      return safeUrl
        ? `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer">🖼 ${label}</a>`
        : `<span>🖼 ${label}</span>`;
    }
  );
  text = text.replace(
    /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
  );
  // Paragraphs
  text = text
    .split(/\n{2,}/)
    .map((para) => {
      if (/^<(h[1-3]|ul|pre|blockquote)/.test(para.trim())) return para;
      return `<p>${para.replace(/\n/g, "<br>")}</p>`;
    })
    .join("");
  // Restore code blocks
  text = text.replace(/\u0000B(\d+)\u0000/g, (_, i) => blocks[Number(i)] || "");
  // Cap the preview HTML so a huge memory cannot freeze the pane.
  if (text.length > MAX_PREVIEW_HTML) {
    text = text.slice(0, MAX_PREVIEW_HTML) + '<p class="muted small">… preview truncated. Use Raw to view the full body.</p>';
  }
  return sanitizeHtml(text);
}

function isMobilePreview() {
  return window.matchMedia("(max-width: 768px)").matches;
}

function openMemoryPreview() {
  document.body.classList.add("mem-preview-open");
}

function closeMemoryPreview() {
  document.body.classList.remove("mem-preview-open");
}

// ── API helper ───────────────────────────────────────────────────────────
async function api(path, opts = {}) {
  const init = {
    headers: { "Accept": "application/json" },
    credentials: "same-origin",
    ...opts,
  };
  const bearer = localStorage.getItem(API_TOKEN_STORAGE_KEY);
  if (bearer) init.headers["Authorization"] = `Bearer ${bearer}`;
  if (init.body && typeof init.body !== "string") {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(init.body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (err) {
    return { ok: false, error: `Network error: ${err.message || err}`, status: 0 };
  }
  if (res.status === 401) {
    if (path !== "/api/login" && path !== "/api/me") showLanding();
    return { ok: false, error: "Unauthorized", status: 401 };
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    return { ok: false, error: `Bad response (HTTP ${res.status})`, status: res.status };
  }
  if (!res.ok && data && data.error) {
    return { ok: false, error: data.error, data, status: res.status };
  }
  if (!res.ok) {
    return { ok: false, error: `HTTP ${res.status}`, data, status: res.status };
  }
  if (data && data.ok === false) {
    return { ok: false, error: data.error || "Request failed", data, status: res.status };
  }
  return { ok: true, data: data || {}, status: res.status };
}

// ── Theme ────────────────────────────────────────────────────────────────
function initTheme() {
  const saved = localStorage.getItem(TOKEN_KEY);
  const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  const theme = saved || (prefersDark ? "dark" : "light");
  applyTheme(theme);
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem(TOKEN_KEY, theme);
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme");
  applyTheme(cur === "dark" ? "light" : "dark");
}

// ── Auth ─────────────────────────────────────────────────────────────────
// Fail-closed shell: assume auth is on and the user is signed out until
// /api/me proves otherwise. A network error keeps the lock screen up.
let AUTH = { auth_enabled: true, authenticated: false, username: null, role: null, kind: "admin" };

// Tabs that require the admin cookie session (Tokens/Configure/Audit are
// cookie-only server-side, so hide them for token-based sign-ins and for
// stored users whose role is viewer/editor).
const ADMIN_ONLY_TABS = ["configure", "tokens", "audit"];

function isAdminSession() {
  if (!AUTH.auth_enabled) return true;
  if (!AUTH.authenticated) return false;
  if (AUTH.kind === "token") return false;
  return !AUTH.role || AUTH.role === "admin";
}

function applyAuthRestrictions() {
  const admin = isAdminSession();
  ADMIN_ONLY_TABS.forEach((t) => {
    $$(`[data-tab="${t}"]`).forEach((el) => el.classList.toggle("hidden", !admin));
  });
  if (!admin && ADMIN_ONLY_TABS.includes(currentTab)) {
    activateTab("dashboard");
  }
}

function renderDashHeroSub(cfg, stats) {
  const el = $("#dash-sub");
  if (!el) return;
  const parts = [];
  if (stats && stats.total != null) {
    const n = stats.total;
    parts.push(`${n.toLocaleString()} memor${n === 1 ? "y" : "ies"}`);
  }
  if (cfg && !cfg.complete) parts.push("Storage incomplete — check Configure");
  el.textContent = parts.length ? parts.join(" · ") : "Your shared memory workspace";
}

function renderDashConfigChips(cfg) {
  const el = $("#dash-config-status");
  if (!el) return;
  el.innerHTML = "";
}

function renderAuthGate() {
  const msg = "Sign in to load dashboard data.";
  const sub = $("#dash-sub");
  if (sub) sub.textContent = msg;
  const cfg = $("#dash-config-status");
  if (cfg) cfg.innerHTML = "";
  const health = $("#dash-health");
  if (health) health.innerHTML = `<span class="muted small">${escapeHtml(msg)}</span>`;
  ["dash-chart-activity", "dash-chart-types", "dash-chart-mix"].forEach((id) => {
    const el = $(`#${id}`);
    if (el) el.innerHTML = `<p class="muted small">${escapeHtml(msg)}</p>`;
  });
  const actSub = $("#dash-chart-activity-sub");
  if (actSub) actSub.textContent = "";
  const mem = $("#dash-memories");
  if (mem) {
    mem.innerHTML = `<div class="empty-state"><div class="empty-state-title">Sign in required</div>
      <div class="empty-state-desc">Use your admin credentials to view memories and stats.</div></div>`;
  }
  const activity = $("#dash-activity");
  if (activity) activity.innerHTML = `<span class="muted small">${escapeHtml(msg)}</span>`;
  const gs = $("#global-status");
  if (gs) {
    const label = gs.querySelector(".hchip-label");
    if (label) label.textContent = "sign in";
    gs.className = "hchip hchip--idle";
    gs.title = "Admin sign-in required";
  }
}

const LANDING_TERMINAL = {
  claude: [
    ["cmd", "$ claude — new session in product repo"],
    ["dim", "Agent: storing today's decision…"],
    ["cmd", 'memory_store(title="Use JWT RS256", type="decision", workspace="product")'],
    ["dim", "✓ stored · memories/9f2c…e1.md"],
    ["dim", "— session ends; context would be lost without Memex —"],
    ["cmd", "$ codex — fresh session, same repo"],
    ["cmd", 'memory_search("jwt signing")'],
    ["dim", "→ Use JWT RS256 (decision, product)"],
    ["dim", "  RS256 with rotating keys; HMAC rejected for public APIs."],
    ["cmd", "Agent: applying the recorded decision — no re-briefing needed."],
  ],
  codex: [
    ["cmd", "$ codex — new session in product repo"],
    ["cmd", 'memory_search("deploy cadence")'],
    ["dim", "→ Deploy Fridays after 4pm (preference, personal)"],
    ["dim", "  Friday deploys wait until Monday unless urgent."],
    ["cmd", "Agent: scheduling around the recorded preference."],
    ["cmd", 'memory_store(title="Kafka partition plan", type="decision", workspace="product")'],
    ["dim", "✓ stored · memories/41ab…77c.md"],
  ],
  copilot: [
    ["cmd", "$ copilot — new session in product repo"],
    ["cmd", 'memory_search("onboarding checklist")'],
    ["dim", "→ Onboarding checklist v3 (reference, product)"],
    ["dim", "  Accounts, keys, first PR within week one."],
    ["cmd", "Agent: following the stored checklist step by step."],
  ],
};
let landingTermTimers = [];
let landingTermAgent = "claude";
let landingRevealsWired = false;

function landingTermClear() { landingTermTimers.forEach(clearTimeout); landingTermTimers = []; }
function landingTermRenderFinal(agent) {
  const body = $("#term-body");
  if (!body) return;
  body.replaceChildren(...LANDING_TERMINAL[agent].map(([kind, text]) => {
    const line = document.createElement("span");
    line.className = `lp-term-line lp-term-line--${kind}`;
    line.textContent = text;
    return line;
  }));
}
function runLandingTerminal(agent) {
  const body = $("#term-body");
  if (!body) return;
  landingTermAgent = agent;
  landingTermClear();
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) { landingTermRenderFinal(agent); return; }
  body.replaceChildren();
  let delay = 350;
  LANDING_TERMINAL[agent].forEach(([kind, text]) => {
    const line = document.createElement("span");
    line.className = `lp-term-line lp-term-line--${kind} lp-term-caret`;
    body.appendChild(line);
    const step = kind === "cmd" ? 14 : 5;
    for (let i = 1; i <= text.length; i += 1) {
      landingTermTimers.push(setTimeout(() => { line.textContent = text.slice(0, i); }, delay));
      delay += step;
    }
    landingTermTimers.push(setTimeout(() => line.classList.remove("lp-term-caret"), delay));
    delay += kind === "cmd" ? 650 : 320;
  });
}
function initLandingBehaviors() {
  if (landingRevealsWired) return;
  landingRevealsWired = true;
  $$("[data-term-tab]").forEach((tab) => tab.addEventListener("click", () => {
    $$("[data-term-tab]").forEach((t) => {
      const on = t === tab;
      t.classList.toggle("is-on", on);
      t.setAttribute("aria-selected", String(on));
    });
    runLandingTerminal(tab.dataset.termTab);
  }));
  $("#term-replay")?.addEventListener("click", () => runLandingTerminal(landingTermAgent));
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches || !("IntersectionObserver" in window)) {
    landingTermRenderFinal(landingTermAgent);
    $$("[data-reveal]").forEach((el) => el.classList.add("is-revealed"));
    return;
  }
  document.documentElement.classList.add("js-reveal");
  const io = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (!entry.isIntersecting) return;
      entry.target.classList.add("is-revealed");
      if (entry.target.querySelector?.("#term-body") && !$("#term-body")?.children.length) runLandingTerminal(landingTermAgent);
      io.unobserve(entry.target);
    });
  }, { threshold: 0.12, rootMargin: "0px 0px -8% 0px" });
  $$("[data-reveal]").forEach((el, i) => {
    el.style.setProperty("--reveal-delay", `${Math.min(i * 60, 240)}ms`);
    io.observe(el);
  });
  const termEl = $("#term-body");
  if (termEl) new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting && !termEl.children.length) runLandingTerminal(landingTermAgent);
      if (!entry.isIntersecting && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) landingTermClear();
    });
  }, { threshold: 0.25 }).observe(termEl);
}

function showLanding() {
  // Public front porch: hide the app chrome while signed out. Token-session
  // users and cookie users both converge here via showLogin()/hideLogin().
  const landing = $("#landing");
  if (landing) landing.classList.remove("hidden");
  document.body.classList.add("lp-gated");
  initLandingBehaviors();
}

function hideLanding() {
  const landing = $("#landing");
  if (landing) landing.classList.add("hidden");
  document.body.classList.remove("lp-gated");
  // Landing-internal anchors aren't routes; drop them so they can't shadow
  // the post-login tab. Real deep links like #/memories are kept.
  if (/^#lp-/.test(location.hash)) {
    history.replaceState(null, "", location.pathname + location.search);
  }
}

function showLogin() {
  showLanding();
  const screen = $("#login-screen");
  if (screen) screen.classList.remove("hidden");
  AUTH.authenticated = false;
  updateAuthUI();
  renderAuthGate();
  // Move focus to the username field (dialog semantics).
  const uname = $("#login-username");
  if (uname && !uname.disabled) uname.focus();
}

function dismissLogin() {
  // Close the modal without signing in — the landing stays up underneath.
  const screen = $("#login-screen");
  if (screen) screen.classList.add("hidden");
  const pass = $("#login-password");
  if (pass) pass.value = "";
  $("#landing-signin")?.focus();
}

function hideLogin() {
  hideLanding();
  const screen = $("#login-screen");
  if (screen) screen.classList.add("hidden");
  AUTH.authenticated = true;
  updateAuthUI();
}

function updateAuthUI() {
  const user = $("#auth-user");
  const logout = $("#logout-btn");
  const show = AUTH.auth_enabled && AUTH.authenticated;
  if (user) {
    user.classList.toggle("hidden", !show);
    const label = user.querySelector(".hchip-label");
    if (label) label.textContent = AUTH.username || "admin";
    else user.textContent = AUTH.username || "admin";
  }
  if (logout) logout.classList.toggle("hidden", !show);
  updateDocLinkHints();
  applyAuthRestrictions();
}

function updateDocLinkHints() {
  // When auth is on, /docs + /openapi.json are gated behind a session. Don't
  // advertise them as public links; show a sign-in-required note instead.
  const note = AUTH.auth_enabled;
  ["#skill-docs-hint", "#help-docs-hint"].forEach((sel) => {
    const el = $(sel);
    if (el) el.classList.toggle("hidden", !note);
  });
}

async function checkAuth() {
  // A stored API token authenticates the UI directly (token-based login).
  const stored = localStorage.getItem(API_TOKEN_STORAGE_KEY);
  if (stored) {
    const probe = await api("/api/memories?limit=1");
    // Fail closed: only 200 (valid+scoped) or 403 (valid token, missing scope)
    // count. A network error (status 0) or 401 clears the token.
    if (probe.status === 200 || probe.status === 403) {
      AUTH = { auth_enabled: true, authenticated: true, username: "token", kind: "token" };
      await applyMeFlags();
      hideLogin();
      return true;
    }
    localStorage.removeItem(API_TOKEN_STORAGE_KEY);
  }
  const { ok, data } = await api("/api/me");
  if (ok && data) {
    AUTH = {
      auth_enabled: !!data.auth_enabled,
      authenticated: !!data.authenticated,
      username: data.username,
      role: data.role || null,
      kind: data.kind || "admin",
      capabilities: data.capabilities || {},
    };
    applyOrganizationFlags(data);
    if (AUTH.auth_enabled && !AUTH.authenticated) {
      showLanding();
    } else {
      hideLogin();
    }
  } else {
    // /api/me failed (network / server error): fail closed, stay on landing.
    AUTH = { auth_enabled: true, authenticated: false, username: null, kind: "admin" };
    showLanding();
  }
  return AUTH.authenticated;
}

async function onLoginSubmit(e) {
  e.preventDefault();
  const err = $("#login-error");
  err.classList.add("hidden");
  const submit = $("#login-submit");
  const useToken = $("#login-use-token") && $("#login-use-token").checked;
  if (useToken) {
    const token = ($("#login-token").value || "").trim();
    if (!token) {
      err.textContent = "Enter an API token.";
      err.classList.remove("hidden");
      return;
    }
    submit.disabled = true;
    localStorage.setItem(API_TOKEN_STORAGE_KEY, token);
    const probe = await api("/api/memories?limit=1");
    submit.disabled = false;
    if (probe.status !== 200 && probe.status !== 403) {
      localStorage.removeItem(API_TOKEN_STORAGE_KEY);
      err.textContent = "Invalid or revoked token.";
      err.classList.remove("hidden");
      showToast("Invalid token", "err");
      return;
    }
    AUTH = { auth_enabled: true, authenticated: true, username: "token", kind: "token" };
    await applyMeFlags();
    $("#login-token").value = "";
    hideLogin();
    showToast("Signed in with token", "ok");
    await boot();
    return;
  }
  submit.disabled = true;
  const { ok, data, error } = await api("/api/login", {
    method: "POST",
    body: {
      username: $("#login-username").value.trim(),
      password: $("#login-password").value,
    },
  });
  submit.disabled = false;
  if (!ok) {
    err.textContent = error || "Sign in failed.";
    err.classList.remove("hidden");
    showToast(error || "Sign in failed", "err");
    return;
  }
  AUTH.auth_enabled = true;
  AUTH.authenticated = true;
  AUTH.kind = "admin";
  AUTH.username = data && data.username;
  AUTH.role = (data && data.role) || null;
  // A cookie session must not be shadowed by a leftover bearer token (the
  // server prefers Bearer over the cookie, which would flip us back to token).
  localStorage.removeItem(API_TOKEN_STORAGE_KEY);
  $("#login-password").value = "";
  hideLogin();
  showToast("Signed in", "ok");
  await boot();
}

function clearPrivateCaches() {
  if (typeof caches !== "undefined") {
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys.filter((k) => k.startsWith("memory-data-")).map((k) => caches.delete(k))
        )
      )
      .catch(() => {});
  }
  if (navigator.serviceWorker && navigator.serviceWorker.controller) {
    navigator.serviceWorker.controller.postMessage({ type: "CLEAR_PRIVATE_CACHE" });
  }
}

async function onLogout() {
  localStorage.removeItem(API_TOKEN_STORAGE_KEY);
  await api("/api/logout", { method: "POST" });
  clearPrivateCaches();
  AUTH.authenticated = false;
  AUTH.role = null;
  showLanding();
  showToast("Signed out", "info");
  // Fresh signed-out shell: no private data left in the DOM.
  setTimeout(() => location.reload(), 600);
}

// ── Tabs ─────────────────────────────────────────────────────────────────
function isNavTab(el) {
  return el && el.dataset.tab && VALID_TABS.includes(el.dataset.tab);
}

function initTabs() {
  const tabs = $$(".tab").filter(isNavTab);
  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => activateTab(tab.dataset.tab));
    // Arrow-key tablist navigation (WAI-ARIA tabs pattern).
    tab.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        const dir = e.key === "ArrowRight" ? 1 : -1;
        const next = tabs[(i + dir + tabs.length) % tabs.length];
        if (next) {
          next.focus();
          activateTab(next.dataset.tab);
        }
      }
    });
  });
}

function syncChromeMetrics() {
  /** Keep sticky tab offset aligned with real header height. */
  const header = $(".app-header");
  if (!header) return;
  const h = Math.ceil(header.getBoundingClientRect().height);
  document.documentElement.style.setProperty("--app-header-h", `${h}px`);
}

function activateTab(name) {
  currentTab = name;
  closeMemoryPreview();
  document.body.classList.toggle("tab-dashboard", name === "dashboard");
  document.body.classList.toggle("tab-memories", name === "memories");
  $$(".tab").forEach((t) => {
    if (!isNavTab(t)) return;
    const active = t.dataset.tab === name;
    t.classList.toggle("tab--active", active);
    t.setAttribute("aria-selected", active ? "true" : "false");
  });
  $$(".panel").forEach((p) => {
    const active = p.id === `tab-${name}`;
    p.classList.toggle("panel--active", active);
  });
  const sidebar = $(".sidebar");
  if (sidebar) sidebar.classList.toggle("hidden", name !== "dashboard");
  document.title = `Memex — ${name.charAt(0).toUpperCase() + name.slice(1)}`;
  syncChromeMetrics();
  if (name === "dashboard") loadDashboard();
  if (name === "configure") loadConfigTab();
  if (name === "memories") loadMemories();
  if (name === "workspaces") loadWorkspacesTab();
  if (name === "tokens") {
    loadRegister();
    loadWebhooks();
  }
  if (name === "audit") loadAudit();
  if (name === "skill") loadSkillTab();
  if (name === "help") {
    const ex = $("#help-token-example");
    if (ex) {
      ex.textContent =
        `curl -H "Authorization: Bearer mem_…" \\\n  "http://${window.location.host}/api/memories?q=search"`;
    }
  }
  // Skill/Help are in the overflow menu on small screens (see reading-room.css @720px).
  const moreBtn = $("#tabs-more");
  const moreMenu = $("#tabs-more-menu");
  if (moreBtn) {
    const overflowActive = name === "skill" || name === "help";
    moreBtn.classList.toggle("tab--active", overflowActive);
    moreBtn.removeAttribute("aria-selected");
    moreBtn.setAttribute("aria-expanded", "false");
    const moreLabel = $("#tabs-more-label");
    if (moreLabel) {
      moreLabel.textContent = name === "skill" ? "Skill" : name === "help" ? "Help" : "More";
    }
  }
  if (moreMenu) moreMenu.hidden = true;
  updateMenuActive(name);
  // Keep the URL in sync (don't re-route when we're already handling a hash).
  // Memories writes its own full-state hash from loadMemories().
  if (!isRouting && name !== "memories") setRoute(name, null, {}, { replace: false });
}

// ── Skill prompt tab ─────────────────────────────────────────────────────
let skillPromptCache = "";

async function loadSkillTab() {
  const body = $("#skill-prompt-body");
  const summary = $("#skill-api-summary");
  const status = $("#skill-status");
  const base = window.location.origin;
  if ($("#skill-link-docs")) $("#skill-link-docs").href = `${base}/docs`;
  if ($("#skill-link-openapi")) $("#skill-link-openapi").href = `${base}/openapi.json`;
  if ($("#skill-link-guide")) $("#skill-link-guide").href = `${base}/api/guide`;
  if ($("#skill-link-prompt-raw")) {
    $("#skill-link-prompt-raw").href = `${base}/api/skill-prompt?format=text`;
  }
  if (body) body.textContent = "Loading…";
  if (status) {
    status.textContent = "";
    status.className = "sklv-status muted small";
  }

  const [promptRes, guideRes] = await Promise.all([
    api("/api/skill-prompt"),
    api("/api/guide"),
  ]);

  if (promptRes.ok && promptRes.data.prompt) {
    skillPromptCache = promptRes.data.prompt;
    if (body) body.textContent = skillPromptCache;
    const meta = $("#skill-prompt-meta");
    if (meta) {
      const lines = skillPromptCache.split("\n").length;
      meta.textContent = `${lines} lines · from /api/skill-prompt`;
    }
  } else {
    skillPromptCache = "";
    if (body) body.textContent = `Could not load prompt: ${promptRes.error || "error"}`;
    const meta = $("#skill-prompt-meta");
    if (meta) meta.textContent = "";
  }

  if (guideRes.ok && guideRes.data.guide) {
    renderSkillApiSummary(guideRes.data.guide);
  } else if (summary) {
    summary.innerHTML = `<p class="muted">${escapeHtml(guideRes.error || "Could not load API guide.")}</p>`;
  }
}

function skillEndpointLabel(method, path) {
  if (path === "/api/stats") return "Stats";
  if (method === "GET" && path === "/api/memories") return "Search";
  if (method === "GET") return "Get";
  if (method === "POST" && path.includes("bulk")) return "Bulk delete";
  if (method === "POST") return "Store";
  if (method === "PATCH") return "Update";
  if (method === "DELETE") return "Delete";
  return method;
}

function renderSkillApiSummary(guide) {
  const el = $("#skill-api-summary");
  if (!el) return;
  const base = guide.base_url || window.location.origin;
  const endpoints = (guide.endpoints || []).filter((e) => {
    const p = e.path || "";
    return p === "/api/stats" || p.startsWith("/api/memories");
  });
  const rows = endpoints
    .map((e) => {
      const label = skillEndpointLabel(e.method, e.path);
      const path = (e.path || "").replace("{id}", "…");
      return `<div class="sklv-ref-row">
        <dt>${escapeHtml(label)}</dt>
        <dd><code>${escapeHtml(e.method)} ${escapeHtml(path)}</code></dd>
      </div>`;
    })
    .join("");
  const guideUrl = `${base.replace(/\/$/, "")}/api/guide`;
  el.innerHTML = `
    <div class="sklv-meta">
      <span class="sklv-meta-item"><span class="sklv-meta-k">Base</span> <code class="sklv-meta-v">${escapeHtml(base)}</code></span>
    </div>
    <dl class="sklv-ref">${rows || `<div class="muted small">No memory endpoints listed.</div>`}</dl>
    <p class="sklv-hint muted small">Responses use <code>rows[]</code> for lists. Auth header: <code>Authorization: Bearer …</code></p>
    <div class="sklv-scopes" aria-label="Token scopes">
      <span class="sklv-scope">memory:read</span>
      <span class="sklv-scope">memory:write</span>
      <span class="sklv-scope">memory:delete</span>
    </div>
    <a class="sklv-more" href="${escapeHtml(guideUrl)}" target="_blank" rel="noopener">Full API guide →</a>`;
}

async function onCopySkillPrompt() {
  const text = skillPromptCache || ($("#skill-prompt-body") || {}).textContent || "";
  const status = $("#skill-status");
  if (!text || text === "Loading…") {
    if (status) {
      status.textContent = "Nothing to copy yet.";
      status.className = "sklv-status status-warn";
    }
    return;
  }
  const ok = await copyText(text);
  if (status) {
    status.textContent = ok ? "✓ Prompt copied — paste into your LLM or skill file." : "Could not copy.";
    status.className = ok ? "sklv-status status-ok" : "sklv-status status-err";
  }
  showToast(ok ? "Skill prompt copied" : "Copy failed", ok ? "ok" : "err");
}

async function onCopyGuideUrl() {
  const url = `${window.location.origin}/api/guide`;
  const ok = await copyText(url);
  const status = $("#skill-status");
  if (status) {
    status.textContent = ok ? `✓ Copied ${url}` : "Could not copy URL.";
    status.className = ok ? "sklv-status status-ok" : "sklv-status status-err";
  }
  showToast(ok ? "Guide URL copied" : "Copy failed", ok ? "ok" : "err");
}

// ── API Tokens tab ───────────────────────────────────────────────────────
function fmtTs(unix) {
  if (!unix) return "—";
  try {
    return new Date(unix * 1000).toLocaleString();
  } catch {
    return String(unix);
  }
}

function parseIpList(text) {
  return (text || "")
    .split(/[\n,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

const TOKEN_SECRET_CACHE_KEY = "memory.tokenSecrets";

function readTokenSecretCache() {
  try {
    const raw = localStorage.getItem(TOKEN_SECRET_CACHE_KEY);
    if (raw) return JSON.parse(raw);
    const legacy = sessionStorage.getItem(TOKEN_SECRET_CACHE_KEY);
    if (legacy) {
      localStorage.setItem(TOKEN_SECRET_CACHE_KEY, legacy);
      sessionStorage.removeItem(TOKEN_SECRET_CACHE_KEY);
      return JSON.parse(legacy);
    }
    return {};
  } catch {
    return {};
  }
}

function writeTokenSecretCache(map) {
  try {
    localStorage.setItem(TOKEN_SECRET_CACHE_KEY, JSON.stringify(map));
  } catch {
    /* quota / private mode */
  }
}

function cacheTokenSecret(id, plaintext) {
  if (!id || !plaintext) return;
  const map = readTokenSecretCache();
  map[id] = plaintext;
  writeTokenSecretCache(map);
}

function getCachedTokenSecret(id) {
  if (!id) return "";
  return readTokenSecretCache()[id] || "";
}

function removeCachedTokenSecret(id) {
  if (!id) return;
  const map = readTokenSecretCache();
  if (!map[id]) return;
  delete map[id];
  writeTokenSecretCache(map);
}

function tokenStatusLabel(status) {
  return status === "revoked" ? "paused" : status;
}

// ── Token presets / score preview / summary ─────────────────────────────
const TOK_PRESETS = [
  { id: "read", name: "Read only", desc: "search & read", scopes: ["memory:read"] },
  { id: "read_write", name: "Read + write", desc: "store & update", scopes: ["memory:read", "memory:write"] },
  { id: "full_memory", name: "Full memory", desc: "+ delete", scopes: ["memory:read", "memory:write", "memory:delete"] },
  { id: "claude", name: "Claude", desc: "read + write", icon: "✳", scopes: ["memory:read", "memory:write"] },
  { id: "cursor", name: "Cursor", desc: "read + write", icon: "▮", scopes: ["memory:read", "memory:write"] },
  { id: "codex", name: "Codex", desc: "read + write", icon: "◆", scopes: ["memory:read", "memory:write"] },
];
let tokSelectedPreset = "read_write";
let tokPage = 1;
const TOK_PAGE_SIZE = 10;
let tokCache = [];
let tokUsage = {};

function currentTokenScopes() {
  const custom = $("#tok-custom-toggle");
  if (custom && custom.checked) {
    return $$(".tok-scope-check").filter((c) => c.checked).map((c) => c.value);
  }
  const p = TOK_PRESETS.find((x) => x.id === tokSelectedPreset);
  return p ? p.scopes.slice() : [];
}

function renderTokenPresets() {
  const host = $("#tok-presets");
  if (!host) return;
  host.innerHTML = "";
  TOK_PRESETS.forEach((p) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "tokv-preset" + (p.id === tokSelectedPreset ? " tokv-preset--on" : "");
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", p.id === tokSelectedPreset ? "true" : "false");
    b.innerHTML =
      (p.icon ? `<span class="tokv-preset-icon" aria-hidden="true">${p.icon}</span>` : "") +
      `<span class="tokv-preset-name">${escapeHtml(p.name)}</span>` +
      `<span class="tokv-preset-desc">${escapeHtml(p.desc)}</span>`;
    b.addEventListener("click", () => {
      tokSelectedPreset = p.id;
      const custom = $("#tok-custom-toggle");
      if (custom) custom.checked = false;
      const cbox = $("#tok-custom");
      if (cbox) cbox.classList.add("hidden");
      renderTokenPresets();
      renderTokenScopePreview();
      renderTokenSummary();
    });
    host.appendChild(b);
  });
}

function renderTokenScopePreview() {
  const host = $("#tok-scope-preview");
  if (!host) return;
  const scopes = currentTokenScopes();
  host.innerHTML =
    `<span class="tokv-preview-label">Grants</span>` +
    (scopes.length
      ? scopes.map((s) => `<span class="tokv-scope">${escapeHtml(s)}</span>`).join(" ")
      : `<span class="tokv-scope tokv-scope--muted">no scopes</span>`);
}

function tokenExpiryLabel() {
  const exp = ($("#tok-expiry") || {}).value || "30";
  if (exp === "never") return "no expiry";
  if (exp === "custom") return `expires in ${($("#tok-expiry-days") || {}).value || "?"} days`;
  return `expires in ${exp} days`;
}

function renderTokenSummary() {
  const scopes = currentTokenScopes();
  const access = ($("#tok-access") || {}).value === "all" ? "all memories" : "own memories";
  const ss = $("#tok-sum-scopes");
  if (ss) ss.textContent = scopes.map((s) => s.replace("memory:", "")).join(" + ") || "none";
  const sa = $("#tok-sum-access");
  if (sa) sa.textContent = access;
  const se = $("#tok-sum-expiry");
  if (se) se.textContent = tokenExpiryLabel();
}

function tokenActionButtons(t, container) {
  const mk = (label, cls, fn) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = cls;
    b.textContent = label;
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      fn();
    });
    container.appendChild(b);
  };
  mk("Copy", "btn btn--ghost btn--xs", () => onCopyToken(t));
  mk("Rotate", "btn btn--ghost btn--xs", () => onRotateToken(t));
  mk("Edit", "btn btn--ghost btn--xs", () => onEditToken(t));
  if (t.status === "active") mk("Pause", "btn btn--ghost btn--xs", () => onPauseToken(t.id, t.name));
  else if (t.status === "revoked") mk("Resume", "btn btn--ghost btn--xs", () => onResumeToken(t.id, t.name));
  mk("Delete", "btn btn--danger btn--xs", () => onDeleteToken(t.id, t.name));
}

function tokenLastUsed(t) {
  return t.last_used_at
    ? `${fmtTs(t.last_used_at)}${t.last_used_ip ? ` @ ${t.last_used_ip}` : ""}`
    : "never";
}

function renderTokenStats(tokens) {
  const host = $("#tok-stats");
  if (!host) return;
  host.innerHTML = "";
  const active = tokens.filter((t) => t.status === "active").length;
  const paused = tokens.filter((t) => t.status === "revoked").length;
  const expired = tokens.filter((t) => t.status === "expired").length;
  const expiring = tokens.filter((t) => {
    if (t.status !== "active" || !t.expires_at) return false;
    const d = (t.expires_at * 1000 - Date.now()) / 86400000;
    return d >= 0 && d <= 7;
  }).length;
  const stat = (n, label, cls) => {
    if (n === 0 && label !== "active") return;
    const s = document.createElement("span");
    s.className = "users-stat-chip" + (cls ? ` ${cls}` : "");
    s.innerHTML = `<span class="users-stat-chip__n">${n}</span> ${escapeHtml(label)}`;
    host.appendChild(s);
  };
  stat(active, "Active", "users-stat-chip--ok");
  if (expiring) stat(expiring, "Expiring soon", "users-stat-chip--warn");
  if (paused) stat(paused, "Revoked", "users-stat-chip--muted");
  if (expired) stat(expired, "Expired", "users-stat-chip--muted");
  if (!host.childElementCount) {
    host.innerHTML = '<span class="users-stat-chip users-stat-chip--muted">No tokens</span>';
  }
}

// ── Users section (people + per-user tokens) ────────────────────────────
const REG_PAGE_SIZE = TOK_PAGE_SIZE;
const REG_STATUS_RANK = { pending: 0, active: 1, expiring: 2, disabled: 3, expired: 4, revoked: 5 };
let regUsers = [];
let regRequests = [];
let regUsersOk = true;
let usersSectionView = "people";
let sessionAdminUser = "admin";
let tokForUser = "__unassigned__";
let regPeopleStatus = "";
let regPeopleSearch = "";
let regPeoplePage = 1;
let regTokensStatus = "";
let regTokensSearch = "";
let regPage = 1;

function regDerivedStatus(e) {
  if (e.kind === "user") return e.disabled ? "disabled" : "active";
  if (e.status === "active" && e.expires_at) {
    const days = Math.round((e.expires_at * 1000 - Date.now()) / 86400000);
    if (days >= 0 && days <= 7) return "expiring";
  }
  return e.status || "active";
}

function regInitials(name) {
  return (name || "?")
    .split(/[-_ ]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join("");
}

function regFmtDate(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function regFmtLast(ts) {
  if (!ts) return "never";
  return fmtTs(ts);
}

function regRegisterRowHTML(e, no) {
  const isUser = e.kind === "user";
  const type = isUser
    ? '<span class="arv-stamp arv-stamp--user">user</span>'
    : '<span class="arv-stamp arv-stamp--key">key</span>';
  const standing = regDerivedStatus(e);
  const nameMain = isUser
    ? `${type} ${escapeHtml(e.username)}`
    : `${type} ${escapeHtml(e.name)} <code class="arv-prefix">${escapeHtml(e.token_prefix || "")}</code>`;
  const sub = isUser
    ? [e.full_name, e.email].filter(Boolean).map(escapeHtml).join(" · ")
    : "";
  const idCell = isUser
    ? `<button type="button" class="arv-id arv-id--btn" data-reg="details" data-name="${escapeHtml(e.username)}" title="Open ${escapeHtml(e.username)}’s record">${escapeHtml(regInitials(e.username))}</button>`
    : `<span class="arv-id" aria-hidden="true">${escapeHtml(regInitials(e.name))}</span>`;
  const acl = !isUser && e.scope_acl
    ? ' <span class="tokv-badge tokv-badge--acl">scope acl</span>'
    : "";
  const access = isUser
    ? `<span class="arv-role arv-role--${escapeHtml(e.role)}">${escapeHtml(e.role)}</span><span class="arv-access-sub">${escapeHtml(emailOrRoleNote(e))}</span>`
    : `<span class="arv-scope">${escapeHtml((e.scopes || []).map((s) => s.replace("memory:", "")).join(" · ") || "—")}</span><span class="arv-access-sub">${escapeHtml(e.memory_access === "own" ? "own memories" : "all memories")}${acl ? " · acl" : ""}</span>`;
  const standingHTML = `<span class="arv-status arv-status--${standing}${standing === "disabled" ? " arv-status--strike" : ""}">${standing}</span>`;
  const record = isUser
    ? `created ${regFmtDate(e.created_at)}<span class="arv-access-sub">sign-in ${escapeHtml(regFmtLast(e.last_login_at))}</span>`
    : `created ${regFmtDate(e.created_at)}<span class="arv-access-sub">used ${escapeHtml(tokenLastUsed(e))}</span>`;
  const actions = isUser
    ? `<select class="arv-select arv-select--xs" data-reg="role" data-name="${escapeHtml(e.username)}" aria-label="Role for ${escapeHtml(e.username)}">
        ${["viewer", "editor", "admin"].map((r) => `<option value="${r}"${r === e.role ? " selected" : ""}>${r}</option>`).join("")}
      </select>
      <button type="button" class="btn btn--ghost btn--xs" data-reg="details" data-name="${escapeHtml(e.username)}">Details</button>
      <button type="button" class="btn btn--ghost btn--xs" data-reg="toggle" data-name="${escapeHtml(e.username)}">${e.disabled ? "Enable" : "Disable"}</button>
      <button type="button" class="btn btn--danger btn--xs" data-reg="delete" data-name="${escapeHtml(e.username)}">Delete</button>`
    : `<span class="arv-actions-inline" data-reg="token-actions" data-id="${escapeHtml(e.id)}"></span>`;
  return `<tr class="arv-row${standing !== "active" && standing !== "expiring" ? " arv-row--quiet" : ""}" data-reg-kind="${isUser ? "user" : "key"}" data-reg-name="${escapeHtml(isUser ? e.username : e.name)}" data-reg-id="${escapeHtml(e.id || e.username)}">
    <td class="arv-td arv-td--no">${String(no).padStart(2, "0")}</td>
    <td class="arv-td"><div class="arv-entry">${idCell}<span class="arv-name-wrap"><span class="arv-name">${nameMain}${isUser ? "" : acl}</span>${sub ? `<span class="arv-access-sub">${sub}</span>` : ""}</span></div></td>
    <td class="arv-td">${access}</td>
    <td class="arv-td">${standingHTML}</td>
    <td class="arv-td arv-td--record">${record}</td>
    <td class="arv-td arv-td--actions"><div class="arv-actions">${actions}</div></td>
  </tr>`;
}

function emailOrRoleNote(e) {
  if (e.email) return e.email;
  return e.full_name || "web sign-in";
}

function regPeopleDisplayName(u) {
  const full = (u.full_name || "").trim();
  const cleaned = full.replace(/\s*\((viewer|editor|admin)\)\s*$/i, "").trim();
  if (cleaned) return cleaned;
  return (u.username || "").trim() || "user";
}

function regPeopleEmailLine(u) {
  return (u.email || "").trim();
}

const REG_PEOPLE_ROLE_HINT = {
  viewer: "Memories · read",
  editor: "Memories · read, write, delete",
  admin: "Full admin · Configure, Users, Audit",
};

function regPeopleRoleAssist(role) {
  const key = ["viewer", "editor", "admin"].includes(role) ? role : "viewer";
  const label = key.charAt(0).toUpperCase() + key.slice(1);
  const hint = REG_PEOPLE_ROLE_HINT[key];
  return `<span class="people-assist people-assist--${escapeHtml(key)}" title="${escapeHtml(hint)}">${escapeHtml(label)}</span>`;
}

function regPeopleRoleMenuItems(u) {
  return ["viewer", "editor", "admin"]
    .map(
      (r) =>
        `<button type="button" class="arv-menu-item${r === u.role ? " is-on" : ""}" role="menuitemradio" aria-checked="${r === u.role ? "true" : "false"}" data-reg="role-pick" data-name="${escapeHtml(u.username)}" data-role="${r}">${escapeHtml(r)}${r === u.role ? " ✓" : ""}</button>`
    )
    .join("");
}

function regPeopleRowHTML(u) {
  const standing = regDerivedStatus({ ...u, kind: "user" });
  const quiet = standing !== "active" && standing !== "expiring";
  const display = regPeopleDisplayName(u);
  const email = regPeopleEmailLine(u);
  const initials = escapeHtml(regInitials(display));
  const standingLabel = standing === "active" ? "Active" : standing === "disabled" ? "Disabled" : standing;
  const standingHTML = `<span class="people-status people-status--${standing}${standing === "disabled" ? " people-status--strike" : ""}">${escapeHtml(standingLabel)}</span>`;
  const signIn = u.last_login_at ? escapeHtml(regFmtLast(u.last_login_at)) : "Never signed in";
  const menu = `<div class="arv-menu-wrap">
    <button type="button" class="btn btn--ghost btn--xs arv-menu-btn people-item__menu" data-reg="menu" data-name="${escapeHtml(u.username)}" aria-haspopup="menu" aria-expanded="false" title="Actions for ${escapeHtml(u.username)}" aria-label="Actions for ${escapeHtml(u.username)}">⋯</button>
    <div class="arv-menu hidden" role="menu" aria-label="Actions for ${escapeHtml(u.username)}">
      <button type="button" class="arv-menu-item" role="menuitem" data-reg="details" data-name="${escapeHtml(u.username)}">Details</button>
      <div class="arv-menu-sep" role="separator"></div>
      <p class="arv-menu-label">Role</p>
      ${regPeopleRoleMenuItems(u)}
      <div class="arv-menu-sep" role="separator"></div>
      <button type="button" class="arv-menu-item" role="menuitem" data-reg="toggle" data-name="${escapeHtml(u.username)}">${u.disabled ? "Enable account" : "Disable account"}</button>
      <button type="button" class="arv-menu-item arv-menu-item--danger" role="menuitem" data-reg="delete" data-name="${escapeHtml(u.username)}">Delete</button>
    </div>
  </div>`;
  const roleLabel = ["viewer", "editor", "admin"].includes(u.role)
    ? u.role.charAt(0).toUpperCase() + u.role.slice(1)
    : "Viewer";
  return `<li class="people-item arv-row arv-row--person${quiet ? " arv-row--quiet" : ""}" role="listitem" data-reg-kind="user" data-reg-name="${escapeHtml(u.username)}" data-reg-id="${escapeHtml(u.username)}">
    <div class="people-item__identity">
      <span class="people-avatar" aria-hidden="true">${initials}</span>
      <div class="people-item__text">
        <span class="people-item__name">${escapeHtml(display)} <span class="people-item__role-inline">${escapeHtml(roleLabel)}</span></span>
        ${email ? `<span class="people-item__email">${escapeHtml(email)}</span>` : `<span class="people-item__email">@${escapeHtml(u.username)}</span>`}
      </div>
    </div>
    <div class="people-item__role">${regPeopleRoleAssist(u.role)}</div>
    <div class="people-item__standing">${standingHTML}</div>
    <div class="people-item__record">
      <span class="people-item__record-line">Joined ${regFmtDate(u.created_at)}</span>
      <span class="people-item__record-line people-item__record-line--sub">${signIn}</span>
    </div>
    <div class="people-item__actions">${menu}</div>
  </li>`;
}

function standingLabel(standing) {
  if (standing === "active") return "Active";
  if (standing === "disabled") return "Disabled";
  if (standing === "pending") return "Pending";
  if (standing === "expiring") return "Expiring";
  if (standing === "expired") return "Expired";
  if (standing === "revoked") return "Revoked";
  return standing;
}

function peopleRequestMatchesQuery(r, q) {
  if (!q) return true;
  const hay = `${r.username || ""} ${(r.email || "").toLowerCase()} ${(r.full_name || "").toLowerCase()} ${(r.note || "").toLowerCase()}`;
  return hay.includes(q);
}

function peopleRequestRowHTML(r) {
  const sub = [r.full_name, r.email].filter(Boolean).join(" · ");
  const note = (r.note || "").trim();
  const noteLine = note.length > 56 ? `${note.slice(0, 53)}…` : note;
  return `<li class="people-item people-item--request" role="listitem" data-req="${escapeHtml(r.id)}" data-reg-kind="request">
    <div class="people-item__identity">
      <span class="people-avatar" aria-hidden="true">${escapeHtml(regInitials(r.username))}</span>
      <div class="people-item__text">
        <span class="people-item__name">${escapeHtml(r.username)} <span class="people-status people-status--pending">Pending</span></span>
        ${sub ? `<span class="people-item__meta">${escapeHtml(sub)}</span>` : ""}
        ${noteLine ? `<span class="people-item__note">${escapeHtml(noteLine)}</span>` : ""}
        <span class="people-item__meta">Asked ${escapeHtml(regFmtDate(r.requested_at))}</span>
      </div>
    </div>
    <div class="people-item__role">
      <div class="people-chips people-chips--grant" role="group" aria-label="Grant role for ${escapeHtml(r.username)}">
        <button type="button" class="people-chip is-on" data-req-role-pick="${escapeHtml(r.id)}" data-role="viewer" aria-pressed="true">Viewer</button>
        <button type="button" class="people-chip" data-req-role-pick="${escapeHtml(r.id)}" data-role="editor" aria-pressed="false">Editor</button>
        <button type="button" class="people-chip" data-req-role-pick="${escapeHtml(r.id)}" data-role="admin" aria-pressed="false">Admin</button>
      </div>
      <input type="hidden" data-req-role="${escapeHtml(r.id)}" value="viewer" />
    </div>
    <div class="people-item__actions people-item__actions--req">
      <button type="button" class="btn btn--accent users-pager-btn" data-req-approve="${escapeHtml(r.id)}">Approve</button>
      <button type="button" class="btn btn--ghost users-pager-btn" data-req-deny="${escapeHtml(r.id)}">Deny</button>
    </div>
  </li>`;
}

function regTokenItemHTML(t) {
  const standing = regDerivedStatus({ ...t, kind: "key" });
  const quiet = standing !== "active" && standing !== "expiring";
  const scopes = (t.scopes || []).map((s) => s.replace("memory:", "")).join(" · ") || "—";
  const access = t.memory_access === "own" ? "Own memories" : "All memories";
  const acl = t.scope_acl ? " · ACL" : "";
  const last = t.last_used_at ? escapeHtml(tokenLastUsed(t)) : "Never used";
  const pauseLabel = t.status === "active" ? "Pause" : t.status === "revoked" ? "Resume" : "";
  const pauseAct = t.status === "active" ? "pause" : t.status === "revoked" ? "resume" : "";
  const menu = `<div class="arv-menu-wrap">
    <button type="button" class="btn btn--ghost btn--xs arv-menu-btn people-item__menu" data-reg="menu" data-id="${escapeHtml(t.id)}" aria-haspopup="menu" aria-expanded="false" title="Actions for ${escapeHtml(t.name)}" aria-label="Actions for ${escapeHtml(t.name)}">⋯</button>
    <div class="arv-menu hidden" role="menu" aria-label="Actions for ${escapeHtml(t.name)}">
      <button type="button" class="arv-menu-item" role="menuitem" data-reg="tok-act" data-id="${escapeHtml(t.id)}" data-tok-act="copy">Copy</button>
      <button type="button" class="arv-menu-item" role="menuitem" data-reg="tok-act" data-id="${escapeHtml(t.id)}" data-tok-act="rotate">Rotate</button>
      <button type="button" class="arv-menu-item" role="menuitem" data-reg="tok-act" data-id="${escapeHtml(t.id)}" data-tok-act="edit">Edit</button>
      ${pauseAct ? `<button type="button" class="arv-menu-item" role="menuitem" data-reg="tok-act" data-id="${escapeHtml(t.id)}" data-tok-act="${pauseAct}">${pauseLabel}</button>` : ""}
      <div class="arv-menu-sep" role="separator"></div>
      <button type="button" class="arv-menu-item arv-menu-item--danger" role="menuitem" data-reg="tok-act" data-id="${escapeHtml(t.id)}" data-tok-act="delete">Delete</button>
    </div>
  </div>`;
  return `<li class="people-item${quiet ? " arv-row--quiet" : ""}" role="listitem" data-reg-kind="key" data-reg-id="${escapeHtml(t.id)}" data-reg-name="${escapeHtml(t.name)}">
    <div class="people-item__identity">
      <span class="people-avatar" aria-hidden="true">${escapeHtml(regInitials(t.name))}</span>
      <div class="people-item__text">
        <span class="people-item__name">${escapeHtml(t.name)}</span>
        <span class="people-item__meta"><code class="arv-prefix">${escapeHtml(t.token_prefix || "")}</code></span>
      </div>
    </div>
    <div class="people-item__role">
      <span class="people-assist people-assist--viewer" title="${escapeHtml(scopes)}">${escapeHtml(access)}${acl}</span>
    </div>
    <div class="people-item__standing"><span class="people-status people-status--${standing}">${escapeHtml(standingLabel(standing))}</span></div>
    <div class="people-item__record">
      <span class="people-item__record-line">Created ${regFmtDate(t.created_at)}</span>
      <span class="people-item__record-line people-item__record-line--sub">${last}</span>
    </div>
    <div class="people-item__actions">${menu}</div>
  </li>`;
}

function syncPeopleStatusChips() {
  const status = regPeopleStatus || "";
  $$("#arv-people-status-chips .people-chip").forEach((btn) => {
    const v = btn.dataset.peopleStatus ?? "";
    btn.classList.toggle("is-on", v === status);
    btn.setAttribute("aria-pressed", v === status ? "true" : "false");
  });
  const sel = $("#arv-people-status");
  if (sel) sel.value = status;
}

function setPeopleStatusFilter(status) {
  regPeopleStatus = status || "";
  regPeoplePage = 1;
  syncPeopleStatusChips();
  renderPeopleRegister();
}

function syncTokensStatusChips() {
  const status = regTokensStatus || "";
  $$("#arv-tokens-status-chips .people-chip").forEach((btn) => {
    const v = btn.dataset.tokensStatus ?? "";
    btn.classList.toggle("is-on", v === status);
    btn.setAttribute("aria-pressed", v === status ? "true" : "false");
  });
  const sel = $("#arv-tokens-status");
  if (sel) sel.value = status;
}

function setTokensStatusFilter(status) {
  regTokensStatus = status || "";
  regPage = 1;
  syncTokensStatusChips();
  renderTokensRegister();
}

function setUsersSectionView(view) {
  usersSectionView = view === "tokens" ? "tokens" : "people";
  const people = $("#users-view-people");
  const tokens = $("#users-view-tokens");
  if (people) people.classList.toggle("hidden", usersSectionView !== "people");
  if (tokens) tokens.classList.toggle("hidden", usersSectionView !== "tokens");
  $$("#users-section-seg [data-users-view]").forEach((btn) => {
    const on = btn.dataset.usersView === usersSectionView;
    btn.classList.toggle("is-on", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  if (usersSectionView === "tokens") loadTokens();
}

function populateTokForUserPicker() {
  const sel = $("#tok-for-user");
  if (!sel) return;
  const prev = sel.value || tokForUser;
  const opts = [{ v: "__unassigned__", l: "Unassigned (legacy)" }];
  if (sessionAdminUser) {
    opts.push({ v: sessionAdminUser, l: `${sessionAdminUser} (env admin)` });
  }
  if (regUsersOk) {
    regUsers.forEach((u) => opts.push({ v: u.username, l: u.username }));
  }
  sel.innerHTML = opts.map((o) => `<option value="${escapeHtml(o.v)}">${escapeHtml(o.l)}</option>`).join("");
  const has = opts.some((o) => o.v === prev);
  sel.value = has ? prev : opts[0]?.v || "__unassigned__";
  tokForUser = sel.value;
}

function renderPeopleRegister() {
  const tbody = $("#arv-people-body");
  if (!tbody) return;
  const q = regPeopleSearch.trim().toLowerCase();
  const includePending = !regPeopleStatus || regPeopleStatus === "pending";
  const includeAccounts = !regPeopleStatus || regPeopleStatus !== "pending";
  const pending = regUsersOk && includePending
    ? regRequests.filter((r) => peopleRequestMatchesQuery(r, q))
    : [];
  let accounts = includeAccounts && regUsersOk ? regUsers.slice() : [];
  accounts = accounts
    .filter((u) => !regPeopleStatus || regDerivedStatus({ ...u, kind: "user" }) === regPeopleStatus)
    .filter((u) => {
      if (!q) return true;
      const hay = `${u.username} ${(u.email || "").toLowerCase()} ${(u.full_name || "").toLowerCase()}`;
      return hay.includes(q);
    })
    .sort(
      (a, b) =>
        (REG_STATUS_RANK[regDerivedStatus({ ...a, kind: "user" })] ?? 9) -
        (REG_STATUS_RANK[regDerivedStatus({ ...b, kind: "user" })] ?? 9)
    );
  const filtered = [
    ...pending.map((r) => ({ kind: "request", row: r })),
    ...accounts.map((u) => ({ kind: "user", row: u })),
  ];
  const pages = Math.max(1, Math.ceil(filtered.length / REG_PAGE_SIZE));
  if (regPeoplePage > pages) regPeoplePage = pages;
  const page = filtered.slice((regPeoplePage - 1) * REG_PAGE_SIZE, regPeoplePage * REG_PAGE_SIZE);
  tbody.innerHTML = page
    .map((item) => (item.kind === "request" ? peopleRequestRowHTML(item.row) : regPeopleRowHTML(item.row)))
    .join("");
  const count = $("#arv-people-count");
  if (count) {
    const nUsers = regUsersOk ? regUsers.length : 0;
    const nReq = regUsersOk ? regRequests.length : 0;
    const acc = `${nUsers} account${nUsers === 1 ? "" : "s"}`;
    count.textContent = nReq ? `${acc} · ${nReq} pending` : acc;
  }
  const listCount = $("#arv-people-list-count");
  if (listCount) {
    const start = filtered.length ? (regPeoplePage - 1) * REG_PAGE_SIZE + 1 : 0;
    listCount.textContent = filtered.length
      ? `${start}–${start + page.length - 1} of ${filtered.length}`
      : "0 of 0";
  }
  const prev = $("#arv-people-page-prev");
  const next = $("#arv-people-page-next");
  if (prev) prev.disabled = regPeoplePage <= 1;
  if (next) next.disabled = regPeoplePage >= pages;
  const empty = $("#arv-people-empty");
  if (empty) {
    empty.classList.toggle("hidden", filtered.length > 0);
    if (!filtered.length) {
      empty.textContent = regPeopleStatus === "pending"
        ? "No pending requests."
        : "No people match this filter.";
    }
  }
  const createBtn = $("#user-create-open");
  if (createBtn) createBtn.disabled = !regUsersOk;
  syncPeopleStatusChips();
}

function renderTokensRegister() {
  const tbody = $("#arv-tokens-body");
  if (!tbody) return;
  const q = regTokensSearch.trim().toLowerCase();
  const filtered = tokCache
    .map((t) => ({ ...t, kind: "key" }))
    .filter((e) => !regTokensStatus || regDerivedStatus(e) === regTokensStatus)
    .filter((e) => {
      if (!q) return true;
      const hay = `${e.name || ""} ${(e.token_prefix || "").toLowerCase()} ${(e.scopes || []).join(" ").toLowerCase()}`;
      return hay.includes(q);
    })
    .sort((a, b) => (REG_STATUS_RANK[regDerivedStatus(a)] ?? 9) - (REG_STATUS_RANK[regDerivedStatus(b)] ?? 9));
  const pages = Math.max(1, Math.ceil(filtered.length / REG_PAGE_SIZE));
  if (regPage > pages) regPage = pages;
  const page = filtered.slice((regPage - 1) * REG_PAGE_SIZE, regPage * REG_PAGE_SIZE);
  tbody.innerHTML = page.map((e) => regTokenItemHTML(e)).join("");
  const count = $("#arv-tokens-count");
  if (count) count.textContent = filtered.length;
  const listCount = $("#tok-list-count");
  if (listCount) {
    const start = filtered.length ? (regPage - 1) * REG_PAGE_SIZE + 1 : 0;
    listCount.textContent = filtered.length
      ? `${start}–${start + page.length - 1} of ${filtered.length}`
      : "0 of 0";
  }
  const prev = $("#tok-page-prev");
  const next = $("#tok-page-next");
  if (prev) prev.disabled = regPage <= 1;
  if (next) next.disabled = regPage >= pages;
  const empty = $("#arv-tokens-empty");
  if (empty) empty.classList.toggle("hidden", filtered.length > 0);
  syncTokensStatusChips();
}

function renderRegister() {
  renderPeopleRegister();
  renderTokensRegister();
}

function renderRequests() {
  renderPeopleRegister();
}

async function loadRequests() {
  const { ok, data } = await api("/api/signup-requests");
  regRequests = ok ? data.requests || [] : [];
  renderRequests();
}

async function loadTokens() {
  const host = window.location.host || "HOST:8080";
  const example = $("#tok-usage-example");
  if (example) {
    example.textContent =
      `curl -H "Authorization: Bearer mem_…" \\\n  "http://${host}/api/memories?q=search"`;
  }
  const fu = encodeURIComponent(tokForUser || "__unassigned__");
  const { ok, data, error } = await api(`/api/tokens?for_user=${fu}`);
  if (!ok) {
    const body = $("#arv-tokens-body");
    if (body) {
      body.innerHTML = `<li class="people-item"><p class="status-err small">✗ ${escapeHtml(error || "Failed to load")}</p></li>`;
    }
    return;
  }
  tokCache = data.tokens || [];
  tokUsage = data.usage || {};
  renderTokenStats(tokCache);
  renderTokensRegister();
}

// ── Webhooks ─────────────────────────────────────────────────────────────
function setWhStatus(text, kind = "muted") {
  const el = $("#wh-managed-status");
  if (el) {
    el.textContent = text;
    el.className = `mem-status small ${kind}`;
  }
}

async function loadWebhooks() {
  const st = $("#wh-status");
  const log = $("#wh-log");
  const managed = $("#wh-managed");
  if (!st) return;
  const { ok, data, error } = await api("/api/webhooks");
  if (!ok) {
    st.textContent = `✗ ${error || "Failed"}`;
    if (log) log.innerHTML = "";
    if (managed) managed.innerHTML = "";
    return;
  }
  const hooks = data.managed || [];
  const bits = [];
  bits.push(
    data.env_url_set
      ? "host URL on (MEMORY_WEBHOOK_URL)"
      : "no MEMORY_WEBHOOK_URL"
  );
  bits.push(`${hooks.filter((h) => h.enabled).length}/${hooks.length} managed active`);
  st.textContent = bits.join(" · ") + ".";
  if (managed) {
    managed.innerHTML = hooks.length
      ? hooks
          .map(
            (h) =>
              `<div class="tags-manage-item" data-wh-id="${escapeHtml(h.id)}">` +
              `<label class="chk" style="gap:6px;align-items:center;">` +
              `<input type="checkbox" data-wh-toggle ${h.enabled ? "checked" : ""} aria-label="Enabled" /> ` +
              `<code>${escapeHtml(h.url)}</code></label>` +
              `${h.secret_set ? `<span class="muted small" title="Sends X-Webhook-Secret">🔒</span>` : ""} ` +
              `<span class="muted small">${h.events && h.events.length ? escapeHtml(h.events.join(", ")) : "all events"}</span> ` +
              `<button type="button" class="btn btn--ghost btn--xs" data-wh-test>Test</button> ` +
              `<button type="button" class="btn btn--ghost btn--xs danger" data-wh-del>Delete</button>` +
              `</div>`
          )
          .join("")
      : `<p class="muted small">No managed webhooks — add one below, or set MEMORY_WEBHOOK_URL on the host.</p>`;
  }
  const rows = data.recent || [];
  if (log) {
    log.innerHTML = rows.length
      ? rows
          .map(
            (e) =>
              `<div class="wh-row"><code>${escapeHtml(e.event)}</code> ` +
              `<span class="${e.ok ? "wh-ok" : "wh-fail"}">${e.ok ? "✓ delivered" : e.skipped ? "skipped" : "✗ failed"}</span> ` +
              `${e.webhook_id ? `<span class="muted small">${escapeHtml(e.webhook_id)}</span> ` : ""}` +
              `<span class="muted small">${escapeHtml(fmtTs(e.ts))}</span></div>`
          )
          .join("")
      : `<p class="muted small">No deliveries yet.</p>`;
  }
}

async function onAddWebhook() {
  const url = ($("#wh-new-url")?.value || "").trim();
  const events = ($("#wh-new-events")?.value || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const secret = ($("#wh-new-secret")?.value || "").trim();
  if (!url) return setWhStatus("URL is required", "warn");
  const { ok, data, error } = await api("/api/webhooks", {
    method: "POST",
    body: JSON.stringify({ url, events, ...(secret ? { secret } : {}) }),
  });
  if (!ok) return setWhStatus(`✗ ${error || "Failed"}`, "warn");
  $("#wh-new-url").value = "";
  $("#wh-new-events").value = "";
  $("#wh-new-secret").value = "";
  setWhStatus(`Added ${data.webhook.id}`, "ok");
  loadWebhooks();
}

async function onWebhooksPanelClick(e) {
  const btn = e.target.closest("button[data-wh-test], button[data-wh-del]");
  if (!btn) return;
  const item = btn.closest("[data-wh-id]");
  const id = item?.dataset.whId;
  if (!id) return;
  if (btn.hasAttribute("data-wh-del")) {
    if (!confirm("Delete this webhook?")) return;
    const { ok, error } = await api(`/api/webhooks/${id}`, { method: "DELETE" });
    if (!ok) return setWhStatus(`✗ ${error || "Failed"}`, "warn");
    setWhStatus("Deleted", "ok");
  } else {
    const { ok, data, error } = await api(`/api/webhooks/${id}/test`, { method: "POST" });
    if (!ok) return setWhStatus(`✗ ${error || "Failed"}`, "warn");
    const d = (data.deliveries || [])[0] || {};
    showToast(d.ok ? "Test delivered" : "Test failed", d.ok ? "ok" : "warn");
  }
  loadWebhooks();
}

async function onWebhookToggle(e) {
  const item = e.target.closest("[data-wh-id]");
  const id = item?.dataset.whId;
  if (!id) return;
  const { ok, error } = await api(`/api/webhooks/${id}`, {
    method: "PATCH",
    body: JSON.stringify({ enabled: e.target.checked }),
  });
  if (!ok) {
    e.target.checked = !e.target.checked;
    return setWhStatus(`✗ ${error || "Failed"}`, "warn");
  }
  setWhStatus(e.target.checked ? "Enabled" : "Disabled", "ok");
  loadWebhooks();
}

async function onTestWebhook() {
  const st = $("#wh-status");
  if (st) st.textContent = "Sending…";
  const { ok, data, error } = await api("/api/webhooks/test", { method: "POST" });
  if (!ok) {
    if (st) st.textContent = `✗ ${error || "Failed"}`;
    return;
  }
  const results = data.deliveries || [];
  const good = results.filter((d) => d.ok).length;
  if (!results.length || results[0].skipped) {
    showToast("No webhook targets configured", "warn");
  } else {
    showToast(`${good}/${results.length} delivered`, good ? "ok" : "warn");
  }
  loadWebhooks();
}

// ── Users (access register) ──────────────────────────────────────────────
function setUsersStatus(text, kind = "muted") {
  const el = $("#user-create-status") || $("#users-status");
  if (el) {
    el.textContent = text;
    el.className = `mem-status small ${kind}`;
  }
}

function generateArvPassword() {
  const words = ["tense", "vqlk", "4mu7", "rd", "92fw", "kilo", "meant", "plank"];
  const pick = () => words[Math.floor(Math.random() * words.length)];
  return `${pick()}-${pick()}-${pick()}-${pick()}`;
}

const USER_CREATE_ROLE_HINTS = {
  viewer: "Read and search memories only.",
  editor: "Store, edit, and delete memories.",
  admin: "Full UI access — Configure, Users, Audit, and all memories.",
};

function syncUserCreateRoleHint() {
  const checked = document.querySelector(
    '#arv-create-user-form input[name="user-create-role"]:checked'
  );
  const hint = $("#user-create-role-hint");
  if (!hint) return;
  const key = checked && checked.value ? checked.value : "viewer";
  hint.textContent = USER_CREATE_ROLE_HINTS[key] || USER_CREATE_ROLE_HINTS.viewer;
  syncCreateUserWorkspaceRole();
}

function syncCreateUserWorkspaceRole() {
  const role = document.querySelector('#arv-create-user-form input[name="user-create-role"]:checked')?.value || "viewer";
  const mode = $("#user-create-workspace-access");
  if (!mode) return;
  if (role === "admin") mode.value = "all";
  mode.disabled = role === "admin";
  updateWorkspaceAccessPreview("user-create-workspace-access", "user-create-workspaces", "user-create-workspace-preview");
}

function openCreateUserModal() {
  if (!regUsersOk) {
    showToast("User accounts are not available", "warn");
    return;
  }
  const form = $("#arv-create-user-form");
  if (form) form.reset();
  syncWorkspaceGrantControls();
  syncUserCreateRoleHint();
  setUsersStatus("", "muted");
  const pw = $("#user-create-pw");
  if (pw) pw.value = generateArvPassword();
  arvOpenModal("arv-create-user");
  const user = $("#user-create-user");
  if (user) user.focus({ preventScroll: true });
}

// ── arv modals (confirm / person / reset / credentials / signup) ─────────
function arvOpenModal(id) {
  const m = document.getElementById(id);
  if (!m) return;
  m.classList.remove("hidden");
  const f = m.querySelector("input, select, button");
  if (f) f.focus({ preventScroll: true });
}

function arvCloseModals() {
  $$(".arv-scrim").forEach((s) => s.classList.add("hidden"));
}

function openConfirmModal({ kind = "confirm", title = "", body = "", goLabel = "Confirm", onGo }) {
  const kindEl = $("#arv-confirm-kind");
  const titleEl = $("#arv-confirm-title");
  const bodyEl = $("#arv-confirm-body");
  const goEl = $("#arv-confirm-go");
  if (!goEl) return;
  if (kindEl) kindEl.textContent = kind;
  if (titleEl) titleEl.textContent = title;
  if (bodyEl) bodyEl.textContent = body;
  goEl.textContent = goLabel;
  goEl.onclick = () => {
    arvCloseModals();
    if (onGo) onGo();
  };
  arvOpenModal("arv-confirm");
}

let regPerson = null;
function openPersonModal(username) {
  const u = regUsers.find((x) => x.username === username);
  if (!u) return;
  regPerson = u;
  const set = (id, v) => {
    const el = document.getElementById(id);
    if (el) el.textContent = v || "—";
  };
  const title = $("#arv-person-title");
  if (title) title.textContent = u.username;
  set("arv-person-name", u.full_name);
  set("arv-person-email", u.email);
  set("arv-person-note", u.note);
  set("arv-person-role", u.role);
  set("arv-person-last", u.last_login_at ? fmtTs(u.last_login_at) : "never");
  set("arv-person-created", regFmtDate(u.created_at));
  const noteInput = $("#arv-person-note-input");
  if (noteInput) noteInput.value = u.note || "";
  $("#arv-person-workspace-manage").checked = (u.permissions || []).includes("workspace:manage");
  $("#arv-person-tag-manage").checked = (u.permissions || []).includes("tag:manage");
  $("#arv-person-workspace-access").value = u.workspace_access || (u.role === "admin" ? "all" : "selected");
  populateWorkspaceGrantSelect("arv-person-workspaces", u.allowed_workspaces || []);
  $("#arv-person-workspace-access").disabled = u.role === "admin";
  updateWorkspaceAccessPreview("arv-person-workspace-access", "arv-person-workspaces", "arv-person-workspace-preview");
  arvOpenModal("arv-person");
}

async function savePersonOrganizationAccess() {
  if (!regPerson) return;
  const role = regPerson.role || "viewer";
  const workspaceAccess = role === "admin" ? "all" : $("#arv-person-workspace-access").value;
  const permissions = [];
  if ($("#arv-person-workspace-manage").checked) permissions.push("workspace:manage");
  if ($("#arv-person-tag-manage").checked) permissions.push("tag:manage");
  const body = {
    permissions,
    workspace_access: workspaceAccess,
    allowed_workspaces: workspaceAccess === "all" ? [] : organizationSelectedValues("arv-person-workspaces"),
  };
  const { ok, data, error } = await api(`/api/users/${encodeURIComponent(regPerson.username)}`, { method: "PATCH", body });
  if (!ok) { showToast(error || "Could not save organization access", "err"); return; }
  Object.assign(regPerson, data.user || body);
  showToast("Organization access saved", "ok");
  renderRegister();
}

async function onSaveUserNote() {
  if (!regPerson) return;
  const note = (($("#arv-person-note-input") || {}).value || "").trim();
  const { ok, error } = await api(
    `/api/users/${encodeURIComponent(regPerson.username)}`,
    { method: "PATCH", body: { note } }
  );
  if (!ok) {
    showToast(error || "Could not save note", "err");
    return;
  }
  regPerson.note = note;
  arvCloseModals();
  showToast("Note saved", "ok");
  renderRegister();
}

async function onResetUserPassword(username, password) {
  const { ok, error } = await api(
    `/api/users/${encodeURIComponent(username)}`,
    { method: "PATCH", body: { password } }
  );
  if (!ok) {
    setUsersStatus(`✗ ${error}`, "status-err");
    showToast(error || "Reset failed", "err");
    return;
  }
  arvCloseModals();
  setUsersStatus(`✓ Password set for ${username}.`, "status-ok");
  showToast(`Password set for ${username}`, "ok");
}

async function loadUsers() {
  const { ok, data } = await api("/api/users");
  regUsersOk = ok;
  regUsers = ok ? data.users || [] : [];
  populateTokForUserPicker();
  renderPeopleRegister();
}

async function loadRegister() {
  const me = await api("/api/me");
  if (me.ok && me.data && me.data.username) sessionAdminUser = me.data.username;
  await Promise.all([loadUsers(), loadRequests()]);
  if (usersSectionView === "tokens") await loadTokens();
}

async function onAddUser(e) {
  if (e) e.preventDefault();
  const username = (($("#user-create-user") || {}).value || "").trim();
  const fullName = (($("#user-create-name") || {}).value || "").trim();
  const email = (($("#user-create-email") || {}).value || "").trim();
  const note = (($("#user-create-note") || {}).value || "").trim();
  const pw = ($("#user-create-pw") || {}).value || "";
  const roleChecked = document.querySelector(
    '#arv-create-user-form input[name="user-create-role"]:checked'
  );
  const role = (roleChecked && roleChecked.value ? roleChecked.value : "viewer").trim() || "viewer";
  if (!username || !pw) {
    setUsersStatus("Username and password are required.", "status-err");
    return;
  }
  setUsersStatus("Creating…", "muted");
  const body = { username, password: pw, role, email, full_name: fullName, note };
  if (organizationUI.enabled) {
    body.permissions = $$(".user-create-permission").filter((control) => control.checked).map((control) => control.value);
    body.workspace_access = role === "admin" ? "all" : $("#user-create-workspace-access")?.value || "selected";
    body.allowed_workspaces = body.workspace_access === "all" ? [] : organizationSelectedValues("user-create-workspaces");
  }
  const { ok, error } = await api("/api/users", {
    method: "POST",
    body,
  });
  if (!ok) {
    setUsersStatus(`✗ ${error}`, "status-err");
    return;
  }
  arvCloseModals();
  const set = (id, v) => {
    const el = document.getElementById(id);
    if (el) el.textContent = v || "—";
  };
  set("arv-cred-user", username);
  set("arv-cred-email", email || "—");
  const pwEl = $("#arv-cred-pw");
  if (pwEl) pwEl.textContent = pw;
  await loadUsers();
  showToast(`Created ${username}`, "ok");
  arvOpenModal("arv-cred");
}

async function onUpdateUserRole(username, role) {
  const { ok, error } = await api(`/api/users/${encodeURIComponent(username)}`, {
    method: "PATCH",
    body: { role },
  });
  if (!ok) {
    setUsersStatus(`✗ ${error}`, "status-err");
    showToast(error || "Role update failed", "err");
    return;
  }
  setUsersStatus(`✓ ${username} → ${role}.`, "status-ok");
  showToast(`${username} → ${role}`, "ok");
  loadUsers();
}

async function onSetUserDisabled(username, disabled) {
  openConfirmModal({
    kind: disabled ? "disable" : "enable",
    title: `${disabled ? "Disable" : "Enable"} ${username}?`,
    body: disabled
      ? "Their sign-in stops working at once. The entry stays in the register and can be re-enabled."
      : "They can sign in again with their existing password.",
    goLabel: disabled ? "Disable" : "Enable",
    onGo: async () => {
      const { ok, error } = await api(
        `/api/users/${encodeURIComponent(username)}`,
        { method: "PATCH", body: { disabled } }
      );
      if (!ok) {
        setUsersStatus(`✗ ${error}`, "status-err");
        return;
      }
      setUsersStatus(`✓ Updated ${username}.`, "status-ok");
      showToast(`${username} ${disabled ? "disabled" : "enabled"}`, "ok");
      loadUsers();
    },
  });
}

async function onDeleteUser(username) {
  openConfirmModal({
    kind: "delete",
    title: `Delete ${username}?`,
    body: "The entry leaves the register for good. Anything they signed is unaffected.",
    goLabel: "Delete",
    onGo: async () => {
      const { ok, error } = await api(
        `/api/users/${encodeURIComponent(username)}`,
        { method: "DELETE" }
      );
      if (!ok) {
        setUsersStatus(`✗ ${error}`, "status-err");
        return;
      }
      setUsersStatus(`✓ Deleted ${username}.`, "status-ok");
      showToast(`Deleted ${username}`, "ok");
      loadUsers();
    },
  });
}

function closeArvPeopleMenus() {
  $$("#tab-tokens .arv-menu").forEach((m) => m.classList.add("hidden"));
  $$("#tab-tokens .arv-menu-btn").forEach((b) => b.setAttribute("aria-expanded", "false"));
}

function toggleArvPeopleMenu(btn) {
  const wrap = btn.closest(".arv-menu-wrap");
  const menu = wrap ? wrap.querySelector(".arv-menu") : null;
  if (!menu) return;
  const willOpen = menu.classList.contains("hidden");
  closeArvPeopleMenus();
  if (willOpen) {
    menu.classList.remove("hidden");
    btn.setAttribute("aria-expanded", "true");
  }
}

function onRegisterPanelClick(ev) {
  const btn = ev.target.closest("[data-reg]");
  if (!btn) return;
  const kind = btn.dataset.reg;
  if (kind === "token-actions") return; // token buttons stop their own events
  const row = btn.closest("[data-reg-name]");
  const name = btn.dataset.name || (row ? row.dataset.regName : "");
  if (kind === "menu") {
    ev.stopPropagation();
    toggleArvPeopleMenu(btn);
    return;
  }
  if (kind === "role-pick") {
    ev.stopPropagation();
    closeArvPeopleMenus();
    if (btn.dataset.role) onUpdateUserRole(name, btn.dataset.role);
    return;
  }
  if (kind === "tok-act") {
    ev.stopPropagation();
    closeArvPeopleMenus();
    const t = tokCache.find((tk) => tk.id === btn.dataset.id);
    if (!t) return;
    const act = btn.dataset.tokAct;
    if (act === "copy") onCopyToken(t);
    else if (act === "rotate") onRotateToken(t);
    else if (act === "edit") onEditToken(t);
    else if (act === "pause") onPauseToken(t.id, t.name);
    else if (act === "resume") onResumeToken(t.id, t.name);
    else if (act === "delete") onDeleteToken(t.id, t.name);
    return;
  }
  closeArvPeopleMenus();
  if (kind === "details") {
    openPersonModal(name);
  } else if (kind === "toggle") {
    const u = regUsers.find((x) => x.username === name);
    if (u) onSetUserDisabled(name, !u.disabled);
  } else if (kind === "delete") {
    onDeleteUser(name);
  }
}

function onRegisterRoleChange(ev) {
  const sel = ev.target.closest("[data-reg='role']");
  if (!sel) return;
  onUpdateUserRole(sel.dataset.name, sel.value);
}

async function onRequestsPanelClick(ev) {
  const rolePick = ev.target.closest("[data-req-role-pick]");
  if (rolePick) {
    const rid = rolePick.dataset.reqRolePick;
    const wrap = rolePick.closest(".people-item");
    if (wrap) {
      wrap.querySelectorAll("[data-req-role-pick]").forEach((b) => {
        const on = b === rolePick;
        b.classList.toggle("is-on", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      const hid = wrap.querySelector(`[data-req-role="${rid}"]`);
      if (hid) hid.value = rolePick.dataset.role || "viewer";
    }
    return;
  }
  const approveId = ev.target.closest("[data-req-approve]");
  const denyId = ev.target.closest("[data-req-deny]");
  if (approveId) {
    const rid = approveId.dataset.reqApprove;
    const sel = $(`[data-req-role="${rid}"]`);
    const role = sel ? sel.value : "viewer";
    const { ok, error } = await api(
      `/api/signup-requests/${encodeURIComponent(rid)}/approve`,
      { method: "POST", body: { role } }
    );
    if (!ok) {
      showToast(error || "Approve failed", "err");
      return;
    }
    showToast(`Approved — entry added to the register as ${role}`, "ok");
    loadRegister();
  } else if (denyId) {
    const rid = denyId.dataset.reqDeny;
    openConfirmModal({
      kind: "deny",
      title: "Deny this request?",
      body: "The request leaves the queue and they cannot sign in.",
      goLabel: "Deny",
      onGo: async () => {
        const { ok, error } = await api(
          `/api/signup-requests/${encodeURIComponent(rid)}/deny`,
          { method: "POST" }
        );
        if (!ok) {
          showToast(error || "Deny failed", "err");
          return;
        }
        showToast("Request denied", "ok");
        loadRegister();
      },
    });
  }
}

// ── Public signup (landing) ──────────────────────────────────────────────
function openSignupModal() {
  const form = $("#arv-signup-form");
  const done = $("#arv-signup-done");
  const actions = $("#arv-signup-actions");
  if (form) {
    form.reset();
    form.classList.remove("hidden");
  }
  if (done) done.classList.add("hidden");
  if (actions) actions.classList.add("hidden");
  arvOpenModal("arv-signup");
}

async function onSignupSubmit(e) {
  e.preventDefault();
  const val = (id) => ((document.getElementById(id) || {}).value || "").trim();
  const body = {
    username: val("arv-su-user"),
    password: ($("#arv-su-pw") || {}).value || "",
    full_name: val("arv-su-name"),
    email: val("arv-su-email"),
    note: val("arv-su-note"),
  };
  const { ok, error } = await api("/api/signup", { method: "POST", body });
  const form = $("#arv-signup-form");
  if (!ok) {
    const errEl = $("#arv-signup-done");
    if (errEl) {
      errEl.textContent = `✗ ${error || "Request failed"}`;
      errEl.classList.remove("hidden");
    }
    return;
  }
  if (form) form.classList.add("hidden");
  const done = $("#arv-signup-done");
  if (done) {
    done.textContent = "✓ Request sent. An admin will approve it from the access register — you can sign in once approved.";
    done.classList.remove("hidden");
  }
  const actions = $("#arv-signup-actions");
  if (actions) actions.classList.remove("hidden");
}

async function onCreateToken(e) {
  e.preventDefault();
  const status = $("#tok-form-status");
  const name = ($("#tok-name").value || "").trim();
  const expVal = $("#tok-expiry").value;
  const ips = parseIpList($("#tok-ips").value);
  if (!name) {
    status.textContent = "Name is required.";
    status.className = "mem-status status-err";
    return;
  }
  const body = { name, allowed_ips: ips };
  const custom = $("#tok-custom-toggle");
  if (custom && custom.checked) {
    const scopes = currentTokenScopes();
    if (!scopes.length) {
      status.textContent = "Select at least one scope.";
      status.className = "mem-status status-err";
      return;
    }
    body.scopes = scopes;
  } else {
    body.preset = tokSelectedPreset;
  }
  const access = $("#tok-access") ? $("#tok-access").value : "own";
  if (access) body.memory_access = access;
  if (organizationUI.enabled) {
    body.workspace_access = $("#tok-workspace-access")?.value || "selected";
    body.allowed_workspaces = body.workspace_access === "all" ? [] : organizationSelectedValues("tok-allowed-workspaces");
  }
  const projects = parseNameList(($("#tok-projects") || {}).value);
  const tags = parseNameList(($("#tok-tags") || {}).value);
  const memScopes = parseNameList(($("#tok-mem-scopes") || {}).value);
  if (projects.length) body.allowed_projects = projects;
  if (tags.length) body.allowed_tags = tags;
  if (memScopes.length) body.allowed_memory_scopes = memScopes;
  if ($("#tok-scope-acl")?.checked) body.scope_acl = true;
  if (ORG.ui) {
    body.workspace_access = ($("#tok-workspace-access") || {}).value || "all";
    const allowed = parseNameList(( $("#tok-allowed-workspaces") || {}).value);
    if (body.workspace_access === "selected") body.allowed_workspaces = allowed;
  }
  if (expVal === "custom") {
    const d = parseInt(($("#tok-expiry-days") || {}).value || "30", 10);
    if (d > 0) body.expires_in_days = d;
  } else if (expVal !== "never") {
    body.expires_in_days = parseInt(expVal, 10);
  }
  status.textContent = "Creating…";
  status.className = "mem-status muted";
  if (tokForUser && tokForUser !== "__unassigned__") body.for_user = tokForUser;
  const { ok, data, error } = await api("/api/tokens", { method: "POST", body });
  if (!ok) {
    status.textContent = `✗ ${error}`;
    status.className = "mem-status status-err";
    return;
  }
  status.textContent = "✓ Token created — copy the secret now.";
  status.className = "mem-status status-ok";
  showToast("Token created — copy the secret now", "ok");
  $("#tok-name").value = "";
  $("#tok-ips").value = "";
  if ($("#tok-projects")) $("#tok-projects").value = "";
  if ($("#tok-tags")) $("#tok-tags").value = "";
  if ($("#tok-workspace-access")) $("#tok-workspace-access").value = "selected";
  if ($("#tok-allowed-workspaces")) Array.from($("#tok-allowed-workspaces").options).forEach((option) => { option.selected = false; });
  syncWorkspaceGrantControls();
  if ($("#tok-mem-scopes")) $("#tok-mem-scopes").value = "";
  cacheTokenSecret(data.token.id, data.token.token);
  showTokenSecret(data.token.token, data.token.id);
  tokPage = 1;
  loadTokens();
}

function parseNameList(raw) {
  return String(raw || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function tokenSnippets(token) {
  const base = (window.location.origin || `http://${window.location.host}`).replace(/\/$/, "");
  const mcp =
    `{\n  "memory": {\n    "url": "${base}",\n    "headers": { "Authorization": "Bearer ${token}" }\n  }\n}`;
  const curl = `curl -H "Authorization: Bearer ${token}" \\\n  "${base}/api/memories?limit=5"`;
  return { mcp, curl };
}

function showTokenSecret(plaintext, tokenId) {
  const modal = $("#tok-secret-modal");
  const val = $("#tok-secret-value");
  const st = $("#tok-secret-status");
  if (!modal || !val) return;
  const text = plaintext || (tokenId ? getCachedTokenSecret(tokenId) : "");
  val.textContent = text || "";
  const { mcp, curl } = tokenSnippets(text || "mem_tok_…");
  const mcpEl = $("#tok-snippet-mcp");
  if (mcpEl) mcpEl.textContent = mcp;
  const curlEl = $("#tok-snippet-curl");
  if (curlEl) curlEl.textContent = curl;
  if (tokenId) modal.dataset.tokenId = tokenId;
  else delete modal.dataset.tokenId;
  if (st) st.textContent = "";
  modal.classList.remove("hidden");
}

function closeTokenSecret() {
  const modal = $("#tok-secret-modal");
  if (modal) modal.classList.add("hidden");
  const val = $("#tok-secret-value");
  if (val) val.textContent = "";
}

async function copyTokenSecretToClipboard(statusEl) {
  const modal = $("#tok-secret-modal");
  let text = ($("#tok-secret-value") || {}).textContent || "";
  if (!text && modal?.dataset?.tokenId) {
    text = getCachedTokenSecret(modal.dataset.tokenId);
    if (text && $("#tok-secret-value")) $("#tok-secret-value").textContent = text;
  }
  if (!text) return false;
  const ok = await copyText(text);
  if (statusEl) {
    statusEl.textContent = ok ? "Copied to clipboard." : "Could not copy — select and copy manually.";
    statusEl.className = ok ? "mem-status status-ok" : "mem-status status-warn";
  }
  showToast(ok ? "Token copied" : "Copy failed", ok ? "ok" : "err");
  return ok;
}

async function onCopyTokenSecret() {
  await copyTokenSecretToClipboard($("#tok-secret-status"));
}

async function onCopyTokenSecretAgain() {
  await copyTokenSecretToClipboard($("#tok-secret-status"));
}

async function onCopyCachedTokenSecret(id, name) {
  const text = getCachedTokenSecret(id);
  if (!text) {
    showToast("Secret not in this browser — use Copy to rotate", "warn");
    return;
  }
  const ok = await copyText(text);
  showToast(ok ? `Copied ${name}` : "Copy failed", ok ? "ok" : "err");
}

async function onRotateToken(t) {
  if (
    !confirm(
      `Rotate “${t.name}”? A new secret is generated and the previous one stops working immediately.`
    )
  ) {
    return;
  }
  const { ok, data, error } = await api(`/api/tokens/${encodeURIComponent(t.id)}/rotate`, {
    method: "POST",
    body: {},
  });
  if (!ok) {
    showToast(error || "Could not rotate token", "err");
    return;
  }
  const plaintext = data.token?.token || "";
  cacheTokenSecret(t.id, plaintext);
  showTokenSecret(plaintext, t.id);
  showToast("New secret ready — copy from the dialog", "ok");
  loadTokens();
}

async function onCopyToken(t) {
  const cached = getCachedTokenSecret(t.id);
  if (cached) {
    await onCopyCachedTokenSecret(t.id, t.name);
    return;
  }
  if (
    !confirm(
      `No secret stored for “${t.name}”. Rotate to generate a new bearer token? The previous secret will stop working immediately.`
    )
  ) {
    return;
  }
  await onRotateToken(t);
}

// ── Edit token ──────────────────────────────────────────────────────────
let tokEditId = null;

function openEditToken(t) {
  tokEditId = t.id;
  const set = (sel, v) => { const el = $(sel); if (el) el.value = v; };
  set("#tok-edit-name", t.name || "");
  set("#tok-edit-access", t.memory_access === "all" ? "all" : "own");
  set("#tok-edit-workspace-access", t.workspace_access || "all");
  populateWorkspaceGrantSelect("tok-edit-allowed-workspaces", t.allowed_workspaces || []);
  updateWorkspaceAccessPreview("tok-edit-workspace-access", "tok-edit-allowed-workspaces", "tok-edit-workspace-preview");
  set("#tok-edit-expiry", "keep");
  set("#tok-edit-ips", (t.allowed_ips || []).join("\n"));
  set("#tok-edit-projects", (t.allowed_projects || []).join(", "));
  set("#tok-edit-tags", (t.allowed_tags || []).join(", "));
  set("#tok-edit-mem-scopes", (t.allowed_memory_scopes || []).join(", "));
  const scopeAcl = $("#tok-edit-scope-acl");
  if (scopeAcl) scopeAcl.checked = !!t.scope_acl;
  const scopes = new Set((t.scopes || []).filter((s) => s !== "admin"));
  $$(".tok-edit-scope").forEach((c) => { c.checked = scopes.has(c.value); });
  const st = $("#tok-edit-status");
  if (st) st.textContent = "";
  $("#tok-edit-modal")?.classList.remove("hidden");
}

async function onEditToken(t) {
  openEditToken(t);
}

async function onSaveEditToken() {
  if (!tokEditId) return;
  const st = $("#tok-edit-status");
  const name = ($("#tok-edit-name").value || "").trim();
  const access = ($("#tok-edit-access") || {}).value;
  const expSel = ($("#tok-edit-expiry") || {}).value || "keep";
  const ips = parseIpList($("#tok-edit-ips").value);
  const scopes = $$(".tok-edit-scope").filter((c) => c.checked).map((c) => c.value);
  const body = {
    name,
    memory_access: access,
    scope_acl: ($("#tok-edit-scope-acl")?.checked || false),
    allowed_ips: ips,
    allowed_projects: parseNameList(($("#tok-edit-projects") || {}).value),
    allowed_tags: parseNameList(($("#tok-edit-tags") || {}).value),
    allowed_memory_scopes: parseNameList(($("#tok-edit-mem-scopes") || {}).value),
  };
  if (organizationUI.enabled) {
    body.workspace_access = $("#tok-edit-workspace-access")?.value || "all";
    body.allowed_workspaces = body.workspace_access === "all" ? [] : organizationSelectedValues("tok-edit-allowed-workspaces");
  }
  if (scopes.length) body.scopes = scopes;
  if (expSel === "never") body.clear_expiry = true;
  else if (expSel !== "keep") {
    body.expires_at = Math.floor(Date.now() / 1000) + parseInt(expSel, 10) * 86400;
  }
  if (st) { st.textContent = "Saving…"; st.className = "mem-status muted"; }
  const { ok, error } = await api(`/api/tokens/${encodeURIComponent(tokEditId)}`, {
    method: "PATCH",
    body,
  });
  if (!ok) {
    if (st) { st.textContent = `✗ ${error}`; st.className = "mem-status status-err"; }
    showToast(error || "Update failed", "err");
    return;
  }
  showToast("Token updated", "ok");
  $("#tok-edit-modal")?.classList.add("hidden");
  loadTokens();
}

async function onPauseToken(id, name) {
  if (!confirm(`Pause token “${name}”? API requests using it will be rejected until you resume.`)) return;
  const { ok, error } = await api(`/api/tokens/${encodeURIComponent(id)}/pause`, {
    method: "POST",
    body: {},
  });
  const status = $("#tok-form-status");
  if (status) {
    status.textContent = ok ? `✓ Paused ${name}` : `✗ ${error}`;
    status.className = ok ? "mem-status status-ok" : "mem-status status-err";
  }
  showToast(ok ? `Paused ${name}` : error || "Pause failed", ok ? "ok" : "err");
  loadTokens();
}

async function onResumeToken(id, name) {
  const { ok, error } = await api(`/api/tokens/${encodeURIComponent(id)}/resume`, {
    method: "POST",
    body: {},
  });
  const status = $("#tok-form-status");
  if (status) {
    status.textContent = ok ? `✓ Resumed ${name}` : `✗ ${error}`;
    status.className = ok ? "mem-status status-ok" : "mem-status status-err";
  }
  showToast(ok ? `Resumed ${name}` : error || "Resume failed", ok ? "ok" : "err");
  loadTokens();
}

async function onDeleteToken(id, name) {
  openConfirmModal({
    kind: "delete",
    title: `Permanently delete token “${name}”?`,
    body: "Bearer strings stop working at once. The entry leaves the register for good.",
    goLabel: "Delete",
    onGo: async () => {
      const { ok, error } = await api(`/api/tokens/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
      const status = $("#tok-form-status");
      if (status) {
        status.textContent = ok ? `✓ Deleted ${name}` : `✗ ${error}`;
        status.className = ok ? "mem-status status-ok" : "mem-status status-err";
      }
      if (ok) removeCachedTokenSecret(id);
      showToast(ok ? `Deleted ${name}` : error || "Delete failed", ok ? "ok" : "err");
      loadTokens();
    },
  });
}

// ── Audit log tab ────────────────────────────────────────────────────────
const AUDIT_PAGE_SIZE = 50;
let auditLoadGen = 0;

function readAuditFilters() {
  const sel = $("#audit-user");
  // Prefer the live select value; fall back to last known filter when the
  // select is mid-rebuild (empty options) so the name filter is not lost.
  const fromSel = sel && sel.options && sel.options.length ? sel.value : "";
  const user = fromSel || auditUser || "";
  const action = ($("#audit-action") || {}).value || "";
  const days = ($("#audit-days") || {}).value || "30";
  return { user, action, days };
}

function auditWindowLabel(days) {
  const d = String(days || "30");
  if (d === "1") return "24h";
  if (d === "7") return "7 days";
  return "30 days";
}

function auditRowMeta(r) {
  const details = r.details || {};
  const detailText = Object.entries(details)
    .map(([k, v]) => `${k}=${Array.isArray(v) ? v.join(",") : String(v ?? "")}`)
    .join(" · ");
  const parts = [];
  if (r.ts) parts.push(r.ts);
  if (r.ip) parts.push(`IP ${r.ip}`);
  if (detailText) parts.push(detailText);
  return parts.join(" · ");
}

async function loadAudit() {
  if (currentTab !== "audit") return;
  const tbody = $("#audit-tbody");
  const status = $("#audit-status");
  if (!tbody) return;
  const gen = ++auditLoadGen;
  tbody.innerHTML = `<tr><td colspan="5" class="audv-empty muted">Loading…</td></tr>`;
  if (status) status.textContent = "";

  const { user, action, days } = readAuditFilters();
  auditUser = user;
  auditAction = action;
  const params = new URLSearchParams({ days, limit: String(AUDIT_PAGE_SIZE), page: String(auditPage) });
  if (user) params.set("user", user);
  if (action) params.set("action", action);

  const [listRes, actorsRes] = await Promise.all([
    api(`/api/audit?${params}`),
    api(`/api/audit/actors?days=${encodeURIComponent(days)}`),
  ]);
  if (gen !== auditLoadGen) return; // stale response

  if (!listRes.ok) {
    tbody.innerHTML = `<tr><td colspan="5" class="audv-empty status-err">✗ ${escapeHtml(listRes.error)}</td></tr>`;
    renderAuditActors(actorsRes, []);
    updateAuditPager();
    return;
  }
  const data = listRes.data;
  if (data.enabled === false) {
    tbody.innerHTML =
      `<tr><td colspan="5" class="audv-empty muted">${escapeHtml(data.message || "Audit unavailable — storage not configured.")}</td></tr>`;
    auditTotal = 0;
    updateAuditPager();
    renderAuditActors(actorsRes, []);
    if (status) status.textContent = "Audit unavailable";
    return;
  }

  auditTotal = data.total || 0;
  const rows = data.rows || [];
  renderAuditActors(actorsRes, rows);
  if (!rows.length) {
    tbody.innerHTML =
      `<tr><td colspan="5" class="audv-empty muted">No audit events in this window.</td></tr>`;
  } else {
    tbody.innerHTML = "";
    rows.forEach((r) => {
      const tr = document.createElement("tr");
      const meta = auditRowMeta(r);
      if (meta) tr.title = meta;
      tr.innerHTML = auditRowHtml(r);
      tbody.appendChild(tr);
    });
  }
  updateAuditPager();
  if (status) {
    const pages = auditTotal === 0 ? 1 : Math.max(1, Math.ceil(auditTotal / AUDIT_PAGE_SIZE));
    const windowLabel = auditWindowLabel(days);
    status.textContent =
      auditTotal === 0
        ? `No events in the last ${windowLabel}.`
        : `${auditTotal} event${auditTotal === 1 ? "" : "s"} · page ${auditPage} of ${pages} · ${windowLabel}`;
  }
}

function auditRowHtml(r) {
  const resource = r.resource_type
    ? `${r.resource_type}${r.resource_id ? "/" + String(r.resource_id).slice(0, 16) : ""}`
    : "—";
  const kind = r.actor_kind === "token" ? "token" : r.actor_kind === "admin" ? "admin" : "system";
  const kindClass =
    kind === "token" ? "audv-kind--token" : kind === "admin" ? "audv-kind--admin" : "audv-kind--system";
  const failed = r.outcome === "failure";
  const outcomeClass = failed ? "audv-outcome--fail" : "audv-outcome--ok";
  const outcomeLabel = failed ? "failed" : "success";
  const outcomeTitle = failed ? "failed" : "success";
  return `
    <td class="audv-time">${escapeHtml(relativeTime(r.ts))}</td>
    <td class="audv-actor"><span class="audv-kind ${kindClass}">${escapeHtml(kind)}</span> ${escapeHtml(r.actor_name || "—")}</td>
    <td class="audv-action-cell"><code class="audv-action">${escapeHtml(r.action || "—")}</code></td>
    <td class="audv-resource muted small">${escapeHtml(resource)}</td>
    <td class="audv-outcome-cell"><span class="audv-outcome ${outcomeClass}" title="${escapeHtml(outcomeTitle)}">${escapeHtml(outcomeLabel)}</span></td>`;
}

const AUDIT_ACTOR_CHIP_LIMIT = 8;

function normalizeAuditActorDisplay(name) {
  let n = String(name ?? "").trim();
  if (
    n.length >= 2 &&
    ((n[0] === "'" && n[n.length - 1] === "'") || (n[0] === '"' && n[n.length - 1] === '"'))
  ) {
    n = n.slice(1, -1).trim();
  }
  if (/^admin$/i.test(n)) return "admin";
  return n || "?";
}

function mergeAuditActors(actors) {
  const map = new Map();
  (actors || []).forEach((a) => {
    const display = normalizeAuditActorDisplay(a.actor_name);
    const kind = a.actor_kind || "";
    const key = `${kind}\t${display.toLowerCase()}`;
    const prev = map.get(key);
    const n = Number(a.count) || 0;
    const rawName = a.actor_name == null ? "" : String(a.actor_name);
    if (prev) {
      prev.count += n;
      if (n >= (prev._peak || 0)) {
        prev._peak = n;
        prev.filter_name = rawName || display;
      }
    } else {
      map.set(key, {
        actor_name: display,
        actor_kind: kind,
        count: n,
        filter_name: rawName || display,
        _peak: n,
      });
    }
  });
  return Array.from(map.values())
    .map(({ _peak, ...rest }) => rest)
    .sort((a, b) => b.count - a.count);
}

function renderAuditActors(res, listRows = []) {
  const host = $("#audit-chips");
  const sel = $("#audit-user");
  if (!host || !sel) return;

  let actors =
    res && res.ok && res.data && res.data.enabled !== false
      ? res.data.actors || []
      : [];

  // Fallback: derive names from the current page if /actors failed or is empty.
  if (!actors.length && Array.isArray(listRows) && listRows.length) {
    const counts = new Map();
    listRows.forEach((r) => {
      const n = (r && r.actor_name) || "";
      if (!n) return;
      const prev = counts.get(n) || { actor_name: n, actor_kind: r.actor_kind, count: 0 };
      prev.count += 1;
      counts.set(n, prev);
    });
    actors = Array.from(counts.values()).sort((a, b) => b.count - a.count);
  }

  const mergedActors = mergeAuditActors(actors);
  const dropdownActors = [...actors].sort((a, b) => (Number(b.count) || 0) - (Number(a.count) || 0));

  // Keep the active name filter even if that actor fell out of the summary.
  const cur = auditUser || sel.value || "";
  if (cur && !dropdownActors.some((a) => String(a.actor_name) === cur)) {
    dropdownActors.unshift({ actor_name: cur, actor_kind: "", count: "?" });
  }

  // Rebuild with DOM APIs so option values are exact (no HTML-entity mismatches).
  sel.innerHTML = "";
  const allOpt = document.createElement("option");
  allOpt.value = "";
  allOpt.textContent = "All actors";
  sel.appendChild(allOpt);
  dropdownActors.forEach((a) => {
    const name = a.actor_name == null ? "" : String(a.actor_name);
    if (!name) return;
    const o = document.createElement("option");
    o.value = name;
    o.textContent = normalizeAuditActorDisplay(name);
    if (name === cur) o.selected = true;
    sel.appendChild(o);
  });
  // Explicit restore (selected attribute alone is enough in most browsers).
  sel.value = cur;

  host.innerHTML = "";
  const allBtn = document.createElement("button");
  allBtn.type = "button";
  allBtn.className = "audv-actor-chip" + (cur ? "" : " is-active");
  allBtn.textContent = "All";
  allBtn.addEventListener("click", () => {
    auditUser = "";
    sel.value = "";
    auditPage = 1;
    loadAudit();
  });
  host.appendChild(allBtn);

  const chipActors = mergedActors.slice(0, AUDIT_ACTOR_CHIP_LIMIT);
  const extra = Math.max(0, mergedActors.length - chipActors.length);

  chipActors.forEach((a) => {
    const name = a.actor_name == null ? "" : String(a.actor_name);
    const filterName = a.filter_name || name;
    if (!name) return;
    const el = document.createElement("button");
    el.type = "button";
    const active =
      cur === filterName || cur === name || normalizeAuditActorDisplay(cur) === name;
    el.className = "audv-actor-chip" + (active ? " is-active" : "");
    el.innerHTML = `${escapeHtml(name)} <span class="audv-actor-count">${escapeHtml(String(a.count))}</span>`;
    el.title = `Filter to ${name}`;
    el.addEventListener("click", () => {
      const on = auditUser === filterName || auditUser === name;
      auditUser = on ? "" : filterName;
      sel.value = auditUser;
      auditPage = 1;
      loadAudit();
    });
    host.appendChild(el);
  });

  if (extra > 0) {
    const more = document.createElement("button");
    more.type = "button";
    more.className = "audv-actor-chip audv-actor-chip--more";
    more.textContent = `${extra} more…`;
    more.title = "Open the full actor list";
    more.addEventListener("click", () => {
      sel.focus();
      try {
        sel.showPicker();
      } catch {
        /* showPicker unsupported */
      }
    });
    host.appendChild(more);
  }

  if (mergedActors.length) {
    const hint = document.createElement("p");
    hint.className = "audv-actors-hint muted small";
    hint.textContent =
      extra > 0
        ? `${mergedActors.length} actors · Actor menu has the rest.`
        : "Quick filter by actor in this window.";
    host.appendChild(hint);
  }
}

function updateAuditPager() {
  const info = $("#audit-page-info");
  const prev = $("#audit-page-prev");
  const next = $("#audit-page-next");
  const pages = auditTotal === 0 ? 1 : Math.max(1, Math.ceil(auditTotal / AUDIT_PAGE_SIZE));
  if (info) {
    info.textContent = auditTotal === 0 ? "No results" : `Page ${auditPage} of ${pages}`;
  }
  if (prev) prev.disabled = auditPage <= 1;
  if (next) next.disabled = auditPage >= pages || auditTotal === 0;
}

// ── Status log (Configure tab) ───────────────────────────────────────────
function setStatus(text, kind = "info", append = false) {
  const log = $("#status-log");
  if (!log) return;
  if (!append) log.innerHTML = "";
  const p = document.createElement("p");
  p.className = `status-line status-${kind}`;
  p.textContent = text;
  log.appendChild(p);
  log.scrollTop = log.scrollHeight;
}

// ── Clipboard ────────────────────────────────────────────────────────────
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch {}
    ta.remove();
    return ok;
  }
}

// ── Configure tab: credential fields ─────────────────────────────────────
const CFG_SECTION_META = {
  MongoDB: { title: "MongoDB Atlas", desc: "Full-text search index", test: "mongo" },
  "Cloudflare R2": { title: "Cloudflare R2", desc: "Markdown content store", test: "r2" },
  "Semantic search": { title: "Semantic search", desc: "Cloudflare Workers AI embeddings", test: null },
  "Telegram capture": {
    title: "Telegram capture",
    desc: "Bot via telegram-gateway — paste mem_tok_… from the Tokens tab",
    test: null,
  },
  "API limits": { title: "API limits", desc: "Rate limit and /metrics scrape token", test: null },
};
const CFG_ADVANCED_R2 = new Set(["r2_endpoint", "r2_public_base", "r2_presign_ttl"]);

function createCfgInput(f) {
  const input = document.createElement("input");
  input.id = `f-${f.attr}`;
  input.className = "cfgv-input";
  input.type = f.secret ? "password" : "text";
  input.dataset.attr = f.attr;
  input.dataset.secret = f.secret ? "1" : "0";
  if (f.secret) input.classList.add("cfgv-secret");
  if (f.attr === "r2_presign_ttl" || f.attr === "rate_limit_per_min") {
    input.inputMode = "numeric";
    input.pattern = "[0-9]*";
    input.addEventListener("input", () => {
      if (input.value && !/^\d+$/.test(input.value)) input.value = input.value.replace(/\D/g, "");
    });
  }
  if (f.attr === "r2_endpoint") input.placeholder = "Auto: https://<account>.r2.cloudflarestorage.com";
  if (f.attr === "r2_public_base") input.placeholder = "Leave blank for private bucket";
  if (f.attr === "telegram_gateway_url") input.placeholder = "https://tg.dev4help.in";
  if (f.attr === "telegram_gateway_token") input.placeholder = "tgw_…";
  if (f.attr === "telegram_allow_chat_ids") input.placeholder = "123456789";
  if (f.attr === "memory_api_base") input.placeholder = "https://llmcontext.duckdns.org";
  if (f.attr === "memory_api_token") input.placeholder = "mem_tok_… from Tokens tab";
  if (f.attr === "rate_limit_per_min") input.placeholder = "0";
  return input;
}

function createCfgField(f) {
  const field = document.createElement("label");
  field.className = "cfgv-field";
  if (f.attr === "r2_presign_ttl" || f.attr === "rate_limit_per_min") field.classList.add("cfgv-field--narrow");
  field.dataset.attr = f.attr;

  const lbl = document.createElement("span");
  lbl.className = "cfgv-label";
  const labelText = f.label.replace(/\s*\*$/, "");
  lbl.textContent = labelText;
  if (f.label.includes("*")) {
    const req = document.createElement("span");
    req.className = "req";
    req.textContent = " *";
    lbl.appendChild(req);
  }

  let input = createCfgInput(f);
  if (f.secret) {
    const wrap = document.createElement("div");
    wrap.className = "cfgv-input-wrap";
    const reveal = document.createElement("button");
    reveal.type = "button";
    reveal.className = "cfgv-reveal";
    reveal.setAttribute("aria-label", "Show value");
    reveal.textContent = "Show";
    reveal.addEventListener("click", () => toggleRowSecret(input, reveal));
    wrap.append(input, reveal);
    field.append(lbl, wrap);
  } else {
    field.append(lbl, input);
  }

  if (f.help) {
    const hint = document.createElement("span");
    hint.className = "cfgv-field-hint muted small";
    hint.textContent = f.help;
    field.appendChild(hint);
  }
  if (f.attr === "r2_endpoint") {
    const endpointHint = document.createElement("span");
    endpointHint.id = "endpoint-hint";
    endpointHint.className = "cfgv-field-hint muted small";
    field.appendChild(endpointHint);
  }
  return field;
}

function buildCfgCard(section, fields, testTarget) {
  const meta = CFG_SECTION_META[section] || { title: section, desc: "", test: null };
  const card = document.createElement("section");
  card.className = "cfgv-card";
  const cardId = `cfgv-card-${testTarget || section.replace(/\s+/g, "-").toLowerCase()}`;
  card.setAttribute("aria-labelledby", cardId);

  const head = document.createElement("div");
  head.className = "cfgv-card-head";
  head.innerHTML = `<h3 class="cfgv-card-title" id="${cardId}">${escapeHtml(meta.title)}</h3>
    <span class="cfgv-card-desc muted small">${escapeHtml(meta.desc)}</span>`;
  card.appendChild(head);

  if (section === "MongoDB") {
    const uri = fields.find((x) => x.attr === "mongodb_uri");
    if (uri) card.appendChild(createCfgField(uri));
    const row = document.createElement("div");
    row.className = "cfgv-field-row";
    const db = fields.find((x) => x.attr === "mongodb_db");
    const coll = fields.find((x) => x.attr === "memory_collection");
    if (db) row.appendChild(createCfgField(db));
    if (coll) row.appendChild(createCfgField(coll));
    if (row.children.length) card.appendChild(row);
  } else {
    fields.forEach((f) => card.appendChild(createCfgField(f)));
  }

  if (testTarget) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "cfgv-test btn btn--ghost btn--xs";
    btn.dataset.test = testTarget;
    btn.textContent = testTarget === "mongo" ? "Test MongoDB" : "Test R2";
    card.appendChild(btn);
  }
  if (section === "Semantic search") {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "cfgv-test btn btn--ghost btn--xs";
    btn.id = "from-wrangler";
    btn.textContent = "Use Wrangler login";
    btn.title = "Fill Workers AI account from wrangler login. Ignores CF_API_TOKEN (R2 dashboard tokens hijack Wrangler).";
    card.appendChild(btn);
  }
  return card;
}

function buildFields() {
  const container = $("#creds-fields");
  if (!container) return;
  container.innerHTML = "";

  const grid = document.createElement("div");
  grid.className = "cfgv-grid";

  const sections = {};
  SCHEMA.fields.forEach((f) => {
    (sections[f.section] ||= []).push(f);
  });

  const advancedFields = [];
  Object.entries(sections).forEach(([section, fields]) => {
    if (section === "Cloudflare R2") {
      const main = fields.filter((f) => !CFG_ADVANCED_R2.has(f.attr));
      advancedFields.push(...fields.filter((f) => CFG_ADVANCED_R2.has(f.attr)));
      grid.appendChild(buildCfgCard(section, main, "r2"));
      return;
    }
    grid.appendChild(buildCfgCard(section, fields, section === "MongoDB" ? "mongo" : null));
  });
  container.appendChild(grid);

  if (advancedFields.length) {
    const advanced = document.createElement("details");
    advanced.className = "cfgv-advanced";
    advanced.innerHTML = `<summary class="cfgv-advanced-summary">Advanced R2 settings</summary>`;
    const body = document.createElement("div");
    body.className = "cfgv-advanced-body";
    advancedFields.forEach((f) => body.appendChild(createCfgField(f)));
    advanced.appendChild(body);
    container.appendChild(advanced);
  }
}

function toggleRowSecret(input, btn) {
  const showing = input.type === "text";
  input.type = showing ? "password" : "text";
  btn.textContent = showing ? "Show" : "Hide";
}

function setAllSecrets(show) {
  $$('input[data-secret="1"]').forEach((input) => {
    input.type = show ? "text" : "password";
    const eye = input.closest(".cfgv-input-wrap")?.querySelector(".cfgv-reveal");
    if (eye) eye.textContent = show ? "Hide" : "Show";
  });
}

function getFieldValue(attr) {
  return ($(`#f-${attr}`) || {}).value || "";
}

function collectValues() {
  const v = {};
  SCHEMA.fields.forEach((f) => { v[f.attr] = getFieldValue(f.attr).trim(); });
  return v;
}

function markRequired(missingAttrs) {
  $$(".cfgv-field").forEach((row) => row.classList.remove("invalid"));
  const envToAttr = {
    MONGODB_URI: "mongodb_uri",
    R2_ACCOUNT_ID: "r2_account_id",
    R2_ACCESS_KEY_ID: "r2_access_key_id",
    R2_SECRET_ACCESS_KEY: "r2_secret_access_key",
  };
  (missingAttrs || []).forEach((env) => {
    const attr = envToAttr[env];
    if (attr) {
      const row = $(`.cfgv-field[data-attr="${attr}"]`);
      if (row) row.classList.add("invalid");
    }
  });
}

function updateEndpointHint() {
  const accountId = getFieldValue("r2_account_id");
  const endpoint = getFieldValue("r2_endpoint");
  const hint = $("#endpoint-hint");
  // The hint element is optional; without this guard boot() threw for admin
  // sessions before routeFromHash(), breaking bookmarked deep links.
  if (!hint) return;
  if (endpoint.trim()) {
    hint.textContent = `Resolved endpoint: ${endpoint.trim().replace(/\/+$/, "")}`;
  } else if (accountId.trim()) {
    hint.textContent = `Resolved endpoint: https://${accountId.trim()}.r2.cloudflarestorage.com`;
  } else {
    hint.textContent = "";
  }
}

function updateCompleteness(cfg) {
  if (!cfg) return;
  const comp = $("#completeness-text");
  if (comp) comp.textContent = cfg.status_line || "";
  const gs = $("#global-status");
  if (!gs) return;
  const label = gs.querySelector(".hchip-label");
  const text = cfg.complete ? "configured" : "incomplete";
  if (label) label.textContent = text;
  else gs.textContent = text;
  gs.className = `hchip ${cfg.complete ? "hchip--ok" : "hchip--fail"}`;
  gs.title = cfg.status_line || (cfg.complete ? "Backends configured" : "Configuration incomplete");
  // Persistent status banner: surface the base URL + backend readiness.
  const warn = $("#config-warning");
  const warnText = $("#config-warning-text");
  if (warn && warnText) {
    const base = window.location.origin;
    if (cfg.complete) {
      warn.classList.add("hidden");
      warnText.textContent = "";
    } else {
      warn.classList.remove("hidden");
      warnText.textContent =
        `Backends not configured — memories/search unavailable. Server: ${base}. ` +
        "Open the Configure tab to connect MongoDB Atlas + Cloudflare R2.";
    }
  }
  updateSetupGuide(cfg);
}

function updateSetupGuide(cfg) {
  if (!cfg) return;
  const guide = $("#setup-guide");
  if (!guide) return;
  const setStep = (step, done) => {
    const el = guide.querySelector(`[data-step="${step}"]`);
    if (el) el.classList.toggle("done", !!done);
  };
  setStep("mongo", cfg.mongo_configured);
  setStep("r2", cfg.r2_configured);
  setStep("test", cfg.complete);
}

async function loadCredsValues() {
  if (!isAdminSession()) return;
  const { ok, data, error } = await api("/api/config/raw");
  if (!ok) {
    setStatus(`Could not load current values: ${error}`, "warn");
    return;
  }
  SCHEMA.fields.forEach((f) => {
    const input = $(`#f-${f.attr}`);
    if (input && data.values && data.values[f.attr] != null) {
      input.value = data.values[f.attr];
    }
  });
  updateEndpointHint();
  refreshConfigSummary();
}

async function refreshConfigSummary() {
  const { ok, data } = await api("/api/config");
  if (ok) updateCompleteness(data);
}

async function saveFormValues() {
  /** Persist the form to disk. Returns {ok, data, error}. */
  const body = collectValues();
  return api("/api/config", { method: "POST", body });
}

async function onSave(e) {
  e.preventDefault();
  const { ok, data, error } = await saveFormValues();
  if (!ok) {
    if (data && data.missing) markRequired(data.missing);
    setStatus(`✗ ${error}`, "err");
    showToast(error || "Save failed", "err");
    return;
  }
  const missing = (data.missing || []).join(", ");
  const next = data.complete
    ? "\n\nNext: register the MCP server in your LLM tool (see references/mcp-registration.md)."
    : `\n\nStill incomplete (optional for now): ${missing}. You can Test Mongo / Test R2 for fields you filled.`;
  setStatus(`✓ Saved to ${data.path} (chmod 0600)${next}`, "ok");
  showToast(data.complete ? "Config saved" : "Partial config saved", "ok");
  invalidateDashConfigCache();
  if (data) dashConfigCache = data;
  refreshConfigSummary();
}

async function onSaveAndTest() {
  const save = await saveFormValues();
  if (!save.ok) {
    if (save.data && save.data.missing) markRequired(save.data.missing);
    setStatus(`✗ ${save.error}`, "err");
    return;
  }
  setStatus(`✓ Saved to ${save.data.path}\n\nNow running Test All…`, "ok");
  runTest("all", { alreadySaved: true });
}

async function onTestEmbeddings() {
  const save = await saveFormValues();
  if (!save.ok) {
    if (save.data && save.data.missing) markRequired(save.data.missing);
    setStatus(`✗ ${save.error}`, "err");
    return;
  }
  setStatus(`✓ Saved to ${save.data.path}\n\nTesting embeddings…`, "ok");
  runTest("embedding", { alreadySaved: true });
}

async function onFromWrangler() {
  setStatus("Discovering Cloudflare login via Wrangler…", "info");
  const { ok, data, error } = await api("/api/config/from-wrangler", { method: "POST", body: {} });
  if (!ok) {
    setStatus(`✗ Wrangler: ${error}`, "err");
    showToast(error || "Wrangler discovery failed", "err");
    return;
  }
  const w = data.wrangler || {};
  const lines = [
    `✓ Workers AI account ${data.cf_account_id || "(none)"} from Wrangler (${w.email || "logged in"}).`,
    `embedding_provider=${data.embedding_provider}`,
  ];
  if ((w.env_overrides || []).length) {
    lines.push(`Ignored ${w.env_overrides.join(", ")} so discovery uses wrangler login, not an R2 dashboard token.`);
  }
  (w.accounts || []).forEach((a) => {
    const ai = a.ai_status + (a.ai_dims ? ` ${a.ai_dims}d` : "");
    lines.push(`${a.name || a.id}: AI=${ai} · R2=${a.r2_status}`);
  });
  lines.push("OAuth token not saved — embeddings call `wrangler auth token` at runtime.");
  setStatus(lines.join("\n"), "ok");
  showToast("Filled Workers AI from Wrangler", "ok");
  await loadCredsValues();
}

async function onCopyField(attr) {
  const value = getFieldValue(attr);
  if (!value) { setStatus(`${attr} is empty — nothing to copy.`, "warn"); return; }
  const ok = await copyText(value);
  setStatus(ok ? `Copied ${attr} to clipboard.` : `Could not copy ${attr}.`, ok ? "ok" : "warn");
}

async function onCopyConfigPath() {
  const { ok, data, error } = await api("/api/config/path");
  if (!ok) { setStatus(`✗ ${error}`, "err"); return; }
  const done = await copyText(data.path);
  setStatus(done ? `Copied config path:\n${data.path}` : `Could not copy.`, done ? "ok" : "warn");
}

async function onOpenConfig() {
  const { ok, data, error } = await api("/api/config/path");
  if (!ok) { setStatus(`✗ ${error}`, "err"); return; }
  if (!data.exists) {
    setStatus(`Config file not created yet — use Save first.\n${data.path}`, "warn");
    return;
  }
  setStatus(`Open this file in your editor:\n${data.path}`, "info");
}

// ── Connection tests ─────────────────────────────────────────────────────
function setChip(target, state) {
  const chip = $(`#chip-${target}`);
  if (!chip) return;
  const label = { mongo: "MongoDB", r2: "R2", embedding: "Embeddings" }[target] || target;
  const text = {
    idle: `${label} idle`,
    testing: `${label} testing…`,
    ok: `${label} connected`,
    fail: `${label} failed`,
  }[state];
  chip.textContent = text;
  chip.className = `cfgv-health-item chip chip-${state}`;
  chip.classList.toggle("cfgv-health-item--ok", state === "ok");
  chip.classList.toggle("cfgv-health-item--fail", state === "fail");
}

function setTestButtonsEnabled(enabled) {
  $$('[data-test]').forEach((b) => (b.disabled = !enabled));
  const sat = $("#save-and-test");
  if (sat) sat.disabled = !enabled;
}

async function runTest(target, opts = {}) {
  // Test reads saved config only — always flush the form first so typed
  // values (e.g. Mongo URI alone) are what get tested.
  if (!opts.alreadySaved) {
    const save = await saveFormValues();
    if (!save.ok) {
      if (save.data && save.data.missing) markRequired(save.data.missing);
      setStatus(`✗ Could not save before test: ${save.error}`, "err");
      return;
    }
  }

  setChip("mongo", target === "mongo" || target === "all" ? "testing" : "idle");
  setChip("r2", target === "r2" || target === "all" ? "testing" : "idle");
  setChip("embedding", target === "embedding" || target === "all" ? "testing" : "idle");
  $("#test-progress").classList.remove("hidden");
  setTestButtonsEnabled(false);
  setStatus(`Testing ${target === "all" ? "all backends" : target}…`, "info");

  const { ok, data, error } = await api("/api/test", { method: "POST", body: { target } });
  $("#test-progress").classList.add("hidden");
  setTestButtonsEnabled(true);

  if (!ok) {
    if (data && data.missing) markRequired(data.missing);
    setChip("mongo", "idle");
    setChip("r2", "idle");
    setChip("embedding", "idle");
    setStatus(`✗ ${error}`, "err");
    return;
  }

  let allOk = true;
  data.results.forEach((r) => {
    setChip(r.target, r.ok ? "ok" : "fail");
    setStatus(r.message, r.ok ? "ok" : "err", true);
    if (!r.ok) allOk = false;
  });
  const tested = new Set(data.results.map((r) => r.target));
  ["mongo", "r2", "embedding"].forEach((t) => {
    if (!tested.has(t)) setChip(t, "idle");
  });
  setStatus(
    allOk ? "All tested backends passed." : "Fix the failing backend(s) above, then re-test.",
    allOk ? "ok" : "err",
    true
  );
  refreshConfigSummary();
}

// ── Config tab (read-only resolved view) ─────────────────────────────────
async function loadConfigTab() {
  const rowsEl = $("#config-rows");
  const statusEl = $("#config-status");
  rowsEl.innerHTML = `<p class="muted">Loading…</p>`;
  statusEl.textContent = "";

  const [cfgRes, pathRes] = await Promise.all([
    api("/api/config"),
    api("/api/config/path"),
  ]);
  if (!cfgRes.ok) {
    rowsEl.innerHTML = `<p class="status-err">${escapeHtml(cfgRes.error)}</p>`;
    return;
  }
  const data = cfgRes.data.config || {};
  rowsEl.innerHTML = "";
  Object.entries(data).forEach(([k, v]) => {
    const row = document.createElement("div");
    row.className = "config-row";
    const kk = document.createElement("div");
    kk.className = "k";
    kk.textContent = k;
    const vv = document.createElement("div");
    vv.className = "v";
    vv.textContent = String(v);
    row.append(kk, vv);
    rowsEl.appendChild(row);
  });

  if (pathRes.ok) {
    const state = pathRes.data.exists ? "exists" : "not created yet — use Save";
    statusEl.textContent = `Config file: ${pathRes.data.path}  ·  ${state}`;
  }
}

// ── Dashboard ────────────────────────────────────────────────────────────
let dashConfigCache = null;
let dashStatusProbeTimer = null;

function invalidateDashConfigCache() {
  dashConfigCache = null;
}

function renderDashHealthFromStatus(statusRes) {
  const health = $("#dash-health");
  if (!health) return;
  if (statusRes.ok && statusRes.data.status) {
    const s = statusRes.data.status;
    const row = (name, ok, msg, meta = "") => {
      const text = meta || (ok ? "healthy" : "fail");
      const pill =
        text === "healthy"
          ? "dash-status-meta--ok"
          : ok
            ? ""
            : "dash-status-meta--fail";
      return `<li class="dash-status-row">
        <span class="dash-status-dot dash-status-dot--${ok ? "ok" : "fail"}"></span>
        <span class="dash-status-name">${escapeHtml(name)}</span>
        <span class="dash-status-meta ${pill}" title="${escapeHtml(msg || "")}">${escapeHtml(text)}</span>
      </li>`;
    };
    let html = row("Memory store", s.mongo && s.mongo.ok, s.mongo && s.mongo.message);
    html += row("Object store", s.r2 && s.r2.ok, s.r2 && s.r2.message);
    const sem = s.semantic || {};
    const semOk = Boolean(sem.configured && sem.effective_mode === "hybrid");
    const semMeta = sem.configured
      ? `${sem.effective_mode || "keyword"} · ${sem.current || 0}/${sem.total || 0} embedded` +
        (sem.stale ? ` · ${sem.stale} stale` : "")
      : "keyword only";
    const semMsg = `${sem.message || ""}${sem.configured ? " · backfill: memory embed-backfill" : ""}`;
    html += row("Semantic search", semOk, semMsg, semMeta);
    html += row("API", true, "", "healthy");
    if (s.public_base) {
      html += `<li class="dash-status-row"><span class="dash-status-dot dash-status-dot--ok"></span>
        <span class="dash-status-name">Public base</span>
        <a class="dash-status-meta dash-status-meta--link" href="${escapeHtml(s.public_base)}" target="_blank" rel="noopener">${escapeHtml(s.public_base.replace(/^https?:\/\//, ""))}</a></li>`;
    }
    if (s.webhook_configured) {
      html += row("Webhook", true, "", "on");
    }
    health.innerHTML = `<ul class="dash-status-list">${html}</ul>`;
  } else {
    health.innerHTML = `<span class="muted small">${escapeHtml(statusRes.error || "Status unavailable")}</span>`;
  }
}

async function loadDashboardStatus({ quick = true, scheduleFull = true } = {}) {
  const health = $("#dash-health");
  if (health && quick) {
    health.innerHTML = `<span class="muted small">Checking infrastructure…</span>`;
  }
  const statusRes = await api(quick ? "/api/status?quick=1" : "/api/status");
  renderDashHealthFromStatus(statusRes);
  if (quick && scheduleFull) {
    clearTimeout(dashStatusProbeTimer);
    dashStatusProbeTimer = setTimeout(() => {
      loadDashboardStatus({ quick: false, scheduleFull: false });
    }, 350);
  }
}

async function loadDashboard() {
  const isAdmin = isAdminSession();
  const cfgPromise =
    isAdmin && dashConfigCache
      ? Promise.resolve({ ok: true, data: dashConfigCache })
      : isAdmin
        ? api("/api/config").then((res) => {
            if (res.ok && res.data) dashConfigCache = res.data;
            return res;
          })
        : Promise.resolve({ ok: false, data: null, status: 403 });

  const dashboardWorkspace = organizationUI.enabled && organizationUI.workspace
    ? `&workspace=${encodeURIComponent(organizationUI.workspace)}`
    : "";
  const [statsRes, memRes, cfgRes] = await Promise.all([
    api(`/api/stats${dashboardWorkspace ? `?${dashboardWorkspace.slice(1)}` : ""}`),
    api(`/api/memories?limit=5${dashboardWorkspace}`),
    cfgPromise,
  ]);

  const cfgData = cfgRes.ok ? cfgRes.data : null;
  const statsData = statsRes.ok && statsRes.data ? statsRes.data.stats : null;
  if (cfgData) {
    renderDashConfigChips(cfgData);
    renderDashHeroSub(cfgData, statsData);
    updateCompleteness(cfgData);
  } else if (isAdmin) {
    renderDashConfigChips(null);
    const sub = $("#dash-sub");
    if (sub) sub.textContent = "Could not load configuration.";
  } else {
    // Token session: /api/config is admin-only; show the (owner-scoped) count.
    renderDashConfigChips(null);
    renderDashHeroSub(null, statsData);
  }

  loadDashboardStatus();

  renderDashboardStats(statsRes.ok ? statsRes.data.stats : null, statsRes.error);

  const wrap = $("#dash-memories");
  if (!memRes.ok) {
    wrap.innerHTML = `<div class="empty-state">
      <div class="empty-state-title">Could not load memories</div>
      <div class="empty-state-desc">${escapeHtml(memRes.error)}</div>
      <div class="empty-cta-row">
        <button type="button" class="btn" data-cta="configure">Configure</button>
        <button type="button" class="btn" data-cta="test">Test connections</button>
      </div>
    </div>`;
    wrap.querySelectorAll("[data-cta]").forEach((b) => {
      b.addEventListener("click", () => {
        activateTab("configure");
        if (b.getAttribute("data-cta") === "test") runTest("all");
      });
    });
  } else {
    renderDashboardMemories(memRes.data.rows || []);
    renderDashboardActivity(memRes.data.rows || []);
  }
}

function formatChartDay(iso) {
  const parts = String(iso || "").split("-");
  if (parts.length < 3) return iso || "";
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const month = months[Number(parts[1]) - 1] || parts[1];
  return `${Number(parts[2])} ${month}`;
}

function svgLine(points) {
  const total = (points || []).reduce((sum, p) => sum + (p.n || 0), 0);
  if (!points.length || !total) {
    return { html: `<p class="muted small">No memories created in the last 30 days.</p>`, sub: "" };
  }
  const W = 640;
  const H = 140;
  const padL = 8;
  const padR = 8;
  const padT = 8;
  const padB = 4;
  const max = Math.max(1, ...points.map((p) => p.n || 0));
  const innerW = W - padL - padR;
  const innerH = H - padT - padB;
  const coords = points.map((p, i) => {
    const x = padL + (points.length === 1 ? innerW / 2 : (i / (points.length - 1)) * innerW);
    const y = padT + innerH - ((p.n || 0) / max) * innerH;
    return { x, y };
  });
  const line = coords.map((c, i) => `${i ? "L" : "M"}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
  const last = coords[coords.length - 1];
  const base = (padT + innerH).toFixed(1);
  const area = `M${coords[0].x.toFixed(1)},${base} ${coords
    .map((c) => `L${c.x.toFixed(1)},${c.y.toFixed(1)}`)
    .join(" ")} L${last.x.toFixed(1)},${base} Z`;
  let peak = points[0];
  points.forEach((p) => {
    if ((p.n || 0) > (peak.n || 0)) peak = p;
  });
  const sub = `${total.toLocaleString()} memories · most on ${formatChartDay(peak.day)}`;
  return {
    html: `<svg class="dash-svg dash-svg--line" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Memories created over 30 days">
    <path class="dash-svg-area" d="${area}"/>
    <path class="dash-svg-line" d="${line}"/>
    <line class="dash-svg-base" x1="${padL}" y1="${base}" x2="${(W - padR).toFixed(1)}" y2="${base}"/>
  </svg>
  <div class="dash-svg-axis-row">
    <span>${escapeHtml(formatChartDay(points[0].day))}</span>
    <span>${escapeHtml(formatChartDay(points[points.length - 1].day))}</span>
  </div>`,
    sub,
  };
}

function dashBarList(rows) {
  if (!rows.length) return `<li class="muted small">No data yet.</li>`;
  const max = Math.max(1, ...rows.map((r) => r.n || 0));
  return rows
    .map((r) => {
      const pct = Math.max(4, Math.round(((r.n || 0) / max) * 100));
      const fill = r.fill || "";
      return `<li><span class="dash-bar-label">${escapeHtml(r.label)}</span>
      <div class="dash-bar-track"><div class="dash-bar-fill ${fill}" style="width:${pct}%"></div></div>
      <span class="dash-bar-num">${escapeHtml(String(r.n))}</span></li>`;
    })
    .join("");
}

function topStatRows(obj, n) {
  return Object.entries(obj || {})
    .filter(([k, v]) => k && k !== "null" && v)
    .sort((a, b) => b[1] - a[1])
    .slice(0, n)
    .map(([label, count]) => ({ label, n: count }));
}

function renderDashboardCharts(stats) {
  const act = $("#dash-chart-activity");
  const actSub = $("#dash-chart-activity-sub");
  const types = $("#dash-chart-types");
  const mix = $("#dash-chart-mix");
  if (!stats) {
    [act, types, mix].forEach((el) => {
      if (el) el.innerHTML = `<p class="muted small">No stats yet.</p>`;
    });
    if (actSub) actSub.textContent = "";
    return;
  }
  const drawn = svgLine(stats.created_by_day || []);
  if (act) act.innerHTML = drawn.html;
  if (actSub) actSub.textContent = drawn.sub;
  const order = ["task", "note", "fact", "reference", "decision", "code", "preference", "conversation"];
  const byType = stats.by_type || {};
  const typeRows = [];
  order.forEach((t) => {
    if (byType[t]) typeRows.push({ label: t, n: byType[t], fill: `dash-bar-fill--${t}` });
  });
  Object.keys(byType).forEach((t) => {
    if (!order.includes(t) && byType[t]) typeRows.push({ label: t, n: byType[t] });
  });
  if (types) types.innerHTML = dashBarList(typeRows);
  const combined = [
    ...topStatRows(stats.by_project, 5).map((r) => ({ ...r, fill: "dash-bar-fill--task" })),
    ...topStatRows(stats.by_agent, 5).map((r) => ({ ...r, fill: "dash-bar-fill--decision" })),
  ]
    .sort((a, b) => b.n - a.n)
    .slice(0, 5);
  if (mix) mix.innerHTML = dashBarList(combined);
}

function renderDashboardStats(stats, err) {
  const grid = $("#dash-stats");
  if (!grid) return;
  grid.innerHTML = "";
  const add = (value, label) => {
    const item = document.createElement("div");
    item.className = "dash-kpi-item stat-card";
    item.innerHTML = `<div class="dash-kpi-body">
        <span class="dash-kpi-value stat-value">${escapeHtml(String(value))}</span>
        <span class="dash-kpi-label stat-label">${escapeHtml(label)}</span>
      </div>`;
    grid.appendChild(item);
  };
  if (!stats) {
    add("—", err ? "Not configured" : "Total");
    renderDashboardCharts(null);
    return;
  }
  const active = Number(stats.active != null ? stats.active : stats.total) || 0;
  const archived = Number(stats.archived) || 0;
  add(active.toLocaleString(), "Active");
  add(archived.toLocaleString(), "Archived");
  add((active + archived).toLocaleString(), "Total");
  renderDashboardCharts(stats);
}

function memoryCardEl(r, { selected = false, bulk = true } = {}) {
  const useMemv = !!$("#mem-body")?.classList.contains("memv-pane");
  // A non-interactive list item: the checkbox, the open button and the menu
  // are sibling controls (never nested inside another button/option).
  const wrap = document.createElement("div");
  wrap.className = (useMemv ? "memv-row memv-row--" : "mem-card mem-card--") + (r.type || "note") +
    (selected ? (useMemv ? " memv-row--on" : " is-selected") : "");
  wrap.dataset.id = r.id || "";
  wrap.setAttribute("role", "listitem");
  if (organizationUI.enabled && r.id) {
    wrap.draggable = true;
    wrap.dataset.dragMemoryId = r.id;
    wrap.addEventListener("dragstart", (event) => {
      const ids = selectedMemIds.has(r.id) && selectedMemIds.size > 1
        ? Array.from(selectedMemIds)
        : [r.id];
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("application/x-memory-ids", JSON.stringify(ids));
      event.dataTransfer.setData("text/plain", ids.join(","));
      wrap.classList.add("is-dragging");
      document.body.classList.add("mem-dragging");
    });
    wrap.addEventListener("dragend", () => {
      wrap.classList.remove("is-dragging");
      document.body.classList.remove("mem-dragging");
    });
  }
  const current = selected ? ` aria-current="true"` : "";
  const type = r.type || "note";
  const title = r.title || r.snippet || "(untitled)";
  const snippet = r.snippet && r.title ? r.snippet : "";
  const when = relativeTime(r.updated_at || r.created_at);
  const tags = (r.tags || []).slice(0, 4);
  const checked = selectedMemIds.has(r.id) ? "checked" : "";
  const q = (($("#mem-query") || {}).value || "").trim();
  if (useMemv) {
    const tagStr = tags.length ? tags.join(", ") : "";
    const sub = [type, tagStr, r.scope].filter(Boolean).join(" · ");
    wrap.innerHTML = `
      ${bulk ? `<input type="checkbox" class="mem-card-check memv-check" data-id="${escapeHtml(r.id || "")}" ${checked} aria-label="Select" />` : ""}
      <button type="button" class="memv-row-open mem-row-open"${current}>
        <span class="memv-dot" aria-hidden="true"></span>
        <span class="memv-row-main">
          <span class="memv-row-title">${highlightEscaped(title, q)}</span>
          <span class="memv-row-sub muted small">${escapeHtml(sub)}</span>
        </span>
        <span class="memv-row-time muted small" title="${escapeHtml(r.updated_at || r.created_at || "")}">${escapeHtml(when)}</span>
      </button>
      <div class="mem-card-menu" role="menu" hidden>
        <button type="button" role="menuitem" data-action="copy-id">Copy ID</button>
        <button type="button" role="menuitem" data-action="copy-md">Copy content</button>
        <button type="button" role="menuitem" data-action="download">Download .md</button>
        <button type="button" role="menuitem" data-action="edit">Edit</button>
        <button type="button" role="menuitem" data-action="${r.archived_at ? "unarchive" : "archive"}">${r.archived_at ? "Restore" : "Archive"}</button>
        <button type="button" role="menuitem" data-action="delete" class="danger">Delete</button>
      </div>`;
  } else {
    wrap.innerHTML = `
    <div class="mem-card-top">
      <span style="display:inline-flex;align-items:center;gap:6px">
        ${bulk ? `<input type="checkbox" class="mem-card-check" data-id="${escapeHtml(r.id || "")}" ${checked} aria-label="Select" />` : ""}
        <span class="badge badge--${escapeHtml(type)}">${escapeHtml(type)}</span>
      </span>
      <span class="mem-card-right">
        <span class="muted small" title="${escapeHtml(r.updated_at || r.created_at || "")}">${escapeHtml(when)}</span>
        <button type="button" class="mem-card-menu-btn" aria-haspopup="menu" aria-label="Memory actions" title="Actions">⋯</button>
      </span>
    </div>
    <button type="button" class="mem-card-title mem-row-open"${current}>${highlightEscaped(title, q)}</button>
    ${snippet ? `<div class="mem-card-snippet">${highlightEscaped(snippet, q)}</div>` : ""}
    <div class="mem-card-meta">
      ${r.scope ? `<span class="chip chip-idle">${escapeHtml(r.scope)}</span>` : ""}
      ${r.agent ? `<span class="chip chip-idle">${escapeHtml(r.agent)}</span>` : ""}
      ${tags.map((t) => `<span class="chip chip-idle">#${escapeHtml(t)}</span>`).join("")}
    </div>
    <div class="mem-card-menu" role="menu" hidden>
      <button type="button" role="menuitem" data-action="copy-id">Copy ID</button>
      <button type="button" role="menuitem" data-action="copy-md">Copy content</button>
      <button type="button" role="menuitem" data-action="download">Download .md</button>
      <button type="button" role="menuitem" data-action="edit">Edit</button>
      <button type="button" role="menuitem" data-action="${r.archived_at ? "unarchive" : "archive"}">${r.archived_at ? "Restore" : "Archive"}</button>
      <button type="button" role="menuitem" data-action="delete" class="danger">Delete</button>
    </div>`;
  }
  const check = wrap.querySelector(".mem-card-check");
  if (check) {
    check.addEventListener("click", (e) => e.stopPropagation());
    check.addEventListener("change", () => {
      if (check.checked) selectedMemIds.add(r.id);
      else selectedMemIds.delete(r.id);
      updateBulkDeleteBtn();
    });
  }
  const menuBtn = wrap.querySelector(".mem-card-menu-btn");
  if (menuBtn) {
    menuBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const menu = wrap.querySelector(".mem-card-menu");
      const wasHidden = menu && menu.hidden;
      closeCardMenus();
      if (menu && wasHidden) menu.hidden = false;
    });
  }
  wrap.querySelectorAll(".mem-card-menu [data-action]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      closeCardMenus();
      runCardAction(r, btn.dataset.action);
    });
  });
  return wrap;
}

function closeCardMenus() {
  $$(".mem-card-menu").forEach((m) => { m.hidden = true; });
}

async function runCardAction(r, action) {
  const id = r.id;
  if (!id) return;
  if (action === "copy-id") {
    const ok = await copyText(id);
    showToast(ok ? "ID copied" : "Copy failed", ok ? "ok" : "err");
    return;
  }
  if (action === "copy-md") {
    const res = await api(`/api/memories/${encodeURIComponent(id)}`);
    if (!res.ok) { showToast(res.error || "Load failed", "err"); return; }
    const content = (res.data.memory || {}).content || "";
    const ok = await copyText(content);
    showToast(ok ? "Content copied" : "Copy failed", ok ? "ok" : "err");
    return;
  }
  if (action === "download") {
    const res = await api(`/api/memories/${encodeURIComponent(id)}/download`);
    if (!res.ok) { showToast(res.error || "Download failed", "err"); return; }
    const md = res.data.markdown || "";
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${id}.md`;
    a.click();
    URL.revokeObjectURL(a.href);
    showToast("Download started", "ok");
    return;
  }
  if (action === "archive" || action === "unarchive") {
    const res = await api(`/api/memories/${encodeURIComponent(id)}/${action}`, {
      method: "POST",
    });
    if (!res.ok) { showToast(res.error || "Action failed", "err"); return; }
    showToast(action === "archive" ? "Archived" : "Restored", "ok");
    loadMemories();
    loadDashboard();
    return;
  }
  if (action === "edit" || action === "delete") {
    await selectMemory(id);
    if (action === "edit") onEditMemory();
    else onDeleteMemory();
    return;
  }
}

function updateBulkDeleteBtn() {
  const btn = $("#mem-bulk-delete");
  const editBtn = $("#mem-bulk-edit");
  const n = selectedMemIds.size;
  if (btn) {
    btn.disabled = n === 0;
    btn.textContent = n ? `Delete selected (${n})` : "Delete selected";
  }
  if (editBtn) editBtn.disabled = n === 0;
  renderOrganizationBulkBar();
}

function renderOrganizationBulkBar() {
  const bar = $("#mem-org-bulkbar");
  if (!bar || !organizationUI.enabled) return;
  const count = selectedMemIds.size;
  bar.hidden = count === 0;
  const label = $("#mem-org-bulk-count");
  if (label) label.textContent = `${count} selected`;
  const retry = $("#mem-org-bulk-retry");
  if (retry) retry.hidden = !organizationUI.failedBulk;
  const status = readMemState().status;
  const archive = $("#mem-org-bulk-archive");
  const restore = $("#mem-org-bulk-unarchive");
  if (archive) archive.hidden = status === "archived";
  if (restore) restore.hidden = status === "active";
}

function renderDashboardMemories(rows) {
  const wrap = $("#dash-memories");
  if (!rows.length) {
    wrap.innerHTML = `<div class="empty-state">
      <div class="empty-state-title">No memories yet</div>
      <div class="empty-state-desc">Configure backends, then store your first memory.</div>
      <div class="empty-cta-row">
        <button type="button" class="btn" data-cta="configure">Configure</button>
        <button type="button" class="btn" data-cta="test">Test connections</button>
        <button type="button" class="btn btn--accent" data-cta="store">Store memory</button>
      </div>
    </div>`;
    wrap.querySelectorAll("[data-cta]").forEach((b) => {
      b.addEventListener("click", () => {
        const c = b.getAttribute("data-cta");
        if (c === "configure") activateTab("configure");
        if (c === "test") { activateTab("configure"); runTest("all"); }
        if (c === "store") openStoreModal();
      });
    });
    return;
  }
  wrap.innerHTML = "";
  rows.forEach((r) => {
    const type = r.type || "note";
    const title = r.title || r.snippet || "(untitled)";
    const tags = (r.tags || []).slice(0, 3).join(", ");
    const when = relativeTime(r.updated_at || r.created_at);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "dash-feed-item";
    btn.dataset.id = r.id || "";
    btn.innerHTML = `<span class="badge badge--${escapeHtml(type)}">${escapeHtml(type)}</span>
      <span class="dash-feed-body">
        <span class="dash-feed-title">${escapeHtml(title)}</span>
        <span class="dash-feed-meta muted small">${escapeHtml([tags, r.agent, when].filter(Boolean).join(" · "))}</span>
      </span>
      <span class="dash-feed-arrow" aria-hidden="true">→</span>`;
    btn.addEventListener("click", () => {
      activateTab("memories");
      selectMemory(r.id);
    });
    wrap.appendChild(btn);
  });
}

function renderDashboardActivity(rows) {
  const list = $("#dash-activity");
  if (!list) return;
  list.innerHTML = "";
  if (!rows.length) {
    list.innerHTML = `<p class="dash-timeline-empty muted small">No recent activity.</p>`;
    return;
  }
  const ol = document.createElement("ol");
  ol.className = "dash-timeline-list";
  rows.slice(0, 5).forEach((r) => {
    const type = r.type || "note";
    const title = r.title || r.snippet || "(untitled)";
    const when = shortRelativeTime(r.updated_at || r.created_at);
    const whenFull = relativeTime(r.updated_at || r.created_at);
    const verb = memoryActivityVerb(r);
    const metaParts = [
      `<span class="dash-timeline-verb">${escapeHtml(verb)}</span>`,
      `<span class="badge badge--${escapeHtml(type)} badge--xs">${escapeHtml(type)}</span>`,
    ];
    if (r.agent) metaParts.push(`<span class="dash-timeline-agent">${escapeHtml(r.agent)}</span>`);
    const tagStr = (r.tags || []).slice(0, 2).join(", ");
    if (tagStr) metaParts.push(`<span class="dash-timeline-tags">${escapeHtml(tagStr)}</span>`);
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `dash-timeline-item dash-timeline-item--${escapeHtml(type)}`;
    btn.dataset.id = r.id || "";
    btn.innerHTML = `<span class="dash-timeline-rail" aria-hidden="true">
        <span class="dash-timeline-time" title="${escapeHtml(whenFull)}">${escapeHtml(when)}</span>
        <span class="dash-timeline-dot"></span>
      </span>
      <span class="dash-timeline-body">
        <span class="dash-timeline-title">${escapeHtml(title)}</span>
        <span class="dash-timeline-meta">${metaParts.join("")}</span>
      </span>
      <span class="dash-timeline-chevron" aria-hidden="true">›</span>`;
    btn.addEventListener("click", () => {
      activateTab("memories");
      selectMemory(r.id);
    });
    li.appendChild(btn);
    ol.appendChild(li);
  });
  list.appendChild(ol);
}

// ── Workspace organization UI ────────────────────────────────────────────
function organizationCanManage(permission) {
  if (!organizationUI.enabled || !organizationUI.loaded || organizationUI.error) return false;
  return organizationUI.permissions.includes(permission) || isAdminSession();
}

function organizationOptionLabel(value) {
  if (!value) return "All workspaces";
  if (value === "__unassigned__") return "Unassigned";
  const rec = organizationUI.workspaces.find((w) => w.slug === value);
  return rec ? (rec.name || rec.slug) : value;
}

function syncOrganizationContextSelectors() {
  const current = currentTab === "memories" ? readMemState().workspace : organizationUI.workspace;
  organizationUI.workspace = current || "";
  const selectors = ["mem-org-context-select", "dash-org-context", "graph-org-context", "store-org-workspace"];
  selectors.forEach((id) => {
    const select = document.getElementById(id);
    if (!select) return;
    const frag = document.createDocumentFragment();
    const baseOptions = id === "store-org-workspace"
      ? [["", "Use workspace defaults"]]
      : [["", "All workspaces"], ["__unassigned__", "Unassigned"]];
    baseOptions.forEach(([value, label]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      frag.appendChild(option);
    });
    organizationUI.workspaces.forEach((workspace) => {
      const option = document.createElement("option");
      option.value = workspace.slug;
      option.textContent = workspace.name || workspace.slug;
      frag.appendChild(option);
    });
    select.replaceChildren(frag);
    setSelectValue(select, current, "");
  });
}

function organizationSelectedValues(id) {
  return Array.from(document.getElementById(id)?.selectedOptions || []).map((option) => option.value);
}

function populateWorkspaceGrantSelect(id, values = null) {
  const select = document.getElementById(id);
  if (!select) return;
  const selected = new Set(values || organizationSelectedValues(id));
  const options = [["__unassigned__", "Unassigned"], ...organizationUI.workspaces.map((workspace) => [workspace.slug, workspace.name || workspace.slug])];
  select.replaceChildren(...options.map(([slug, label]) => {
    const option = document.createElement("option");
    option.value = slug;
    option.textContent = label;
    option.selected = selected.has(slug);
    return option;
  }));
}

function updateWorkspaceAccessPreview(modeId, selectId, previewId) {
  const mode = document.getElementById(modeId)?.value || "selected";
  const select = document.getElementById(selectId);
  const preview = document.getElementById(previewId);
  if (select) select.disabled = mode === "all";
  if (!preview) return;
  const selected = organizationSelectedValues(selectId).map(organizationOptionLabel);
  preview.textContent = mode === "all"
    ? "Effective access: all current and future workspaces."
    : selected.length ? `Effective access: ${selected.join(", ")}.` : "Effective access: selected mode with no workspaces (no workspace memories).";
}

function syncWorkspaceGrantControls() {
  ["tok-allowed-workspaces", "tok-edit-allowed-workspaces", "user-create-workspaces", "arv-person-workspaces"].forEach((id) => populateWorkspaceGrantSelect(id));
  updateWorkspaceAccessPreview("tok-workspace-access", "tok-allowed-workspaces", "tok-workspace-preview");
  updateWorkspaceAccessPreview("tok-edit-workspace-access", "tok-edit-allowed-workspaces", "tok-edit-workspace-preview");
  updateWorkspaceAccessPreview("user-create-workspace-access", "user-create-workspaces", "user-create-workspace-preview");
  updateWorkspaceAccessPreview("arv-person-workspace-access", "arv-person-workspaces", "arv-person-workspace-preview");
}

function renderOrganizationLibrary() {
  const makeItem = ({ label, value, count, kind, icon }) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "mem-org-item";
    button.dataset.orgKind = kind;
    button.dataset.orgValue = value || "";
    if (kind === "workspace") {
      button.dataset.dropWorkspace = value || "";
      button.addEventListener("dragover", (event) => {
        if (!event.dataTransfer.types.includes("application/x-memory-ids")) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        button.classList.add("is-drop-target");
      });
      button.addEventListener("dragleave", () => button.classList.remove("is-drop-target"));
      button.addEventListener("drop", (event) => {
        button.classList.remove("is-drop-target");
        const raw = event.dataTransfer.getData("application/x-memory-ids");
        if (!raw) return;
        event.preventDefault();
        let ids = [];
        try { ids = JSON.parse(raw); } catch { ids = []; }
        if (Array.isArray(ids) && ids.length) moveMemoriesToWorkspace(ids, value || "");
      });
    }
    const selected = kind === "view" ? readMemState().view === value : readMemState().workspace === (value || "");
    if (selected) {
      button.setAttribute("aria-current", "page");
      button.classList.add("is-current");
    }
    if (icon) {
      const dot = document.createElement("span");
      dot.className = "mem-org-dot";
      dot.setAttribute("aria-hidden", "true");
      button.appendChild(dot);
    }
    const text = document.createElement("span");
    text.className = "mem-org-item-label";
    text.textContent = label;
    button.appendChild(text);
    if (count != null && Number.isFinite(Number(count))) {
      const countEl = document.createElement("span");
      countEl.className = "mem-org-count";
      countEl.textContent = Number(count).toLocaleString();
      button.appendChild(countEl);
    }
    return button;
  };
  const locations = $("#mem-org-locations");
  if (locations) locations.replaceChildren(
    makeItem({ label: "All memories", value: "", kind: "workspace" }),
    makeItem({ label: "Unassigned", value: "__unassigned__", kind: "workspace" })
  );
  const workspaces = $("#mem-org-workspaces");
  if (workspaces) {
    workspaces.replaceChildren(...organizationUI.workspaces.map((w) => makeItem({
      label: w.name || w.slug, value: w.slug, count: w.count, kind: "workspace", icon: true,
    })));
    if (!organizationUI.workspaces.length) {
      const empty = document.createElement("p");
      empty.className = "muted small";
      empty.textContent = "No accessible workspaces.";
      workspaces.appendChild(empty);
    }
  }
  const views = $("#mem-org-views");
  if (views) {
    views.replaceChildren(...organizationUI.views.map((view) => {
      const row = document.createElement("div");
      row.className = "mem-org-view-row";
      row.appendChild(makeItem({ label: view.name || "Saved view", value: view.id, kind: "view" }));
      const canEdit = view.visibility !== "workspace" || organizationCanManage("workspace:manage");
      if (canEdit) [["edit", "Edit saved view"], ["delete", "Delete saved view"]].forEach(([action, label]) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "mem-org-view-action";
        button.dataset.orgViewAction = action;
        button.dataset.viewId = view.id;
        button.setAttribute("aria-label", `${label}: ${view.name || "Saved view"}`);
        button.textContent = action === "edit" ? "Edit" : "×";
        row.appendChild(button);
      });
      return row;
    }));
    if (!organizationUI.views.length) {
      const empty = document.createElement("p");
      empty.className = "muted small";
      empty.textContent = "No saved views yet.";
      views.appendChild(empty);
    }
  }
  const tagHost = $("#mem-org-tags");
  if (tagHost) {
    const activeWorkspace = organizationUI.workspaces.find((w) => w.slug === readMemState().workspace);
    const pinned = new Set(activeWorkspace?.pinned_tags || []);
    const available = organizationUI.tags.filter((tag) => !pinned.size || pinned.has(tag.slug));
    const tags = available.length ? available : organizationUI.tags;
    tagHost.replaceChildren(...tags.slice(0, 20).map((tag) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "mem-org-tag";
      button.textContent = tag.label || tag.slug;
      button.dataset.orgTag = tag.slug;
      button.setAttribute("aria-pressed", String(readMemState().tags.includes(tag.slug)));
      return button;
    }));
    if (!tags.length) {
      const empty = document.createElement("span");
      empty.className = "muted small";
      empty.textContent = "No available tags.";
      tagHost.appendChild(empty);
    }
  }
  const canManage = organizationCanManage("workspace:manage");
  ["mem-org-workspace-create", "mem-org-manage"].forEach((id) => {
    const button = document.getElementById(id);
    if (button) button.disabled = !canManage;
  });
  const viewCreate = $("#mem-org-view-create");
  if (viewCreate) viewCreate.disabled = !organizationUI.permissions.includes("memory:read");
  const tagMatch = $("#mem-org-tag-match");
  if (tagMatch) {
    tagMatch.hidden = false;
    $$("[data-tag-match]", tagMatch).forEach((button) => {
      const selected = button.dataset.tagMatch === readMemState().tag_match;
      button.setAttribute("aria-pressed", String(selected));
    });
  }
  syncOrganizationContextSelectors();
  syncWorkspaceGrantControls();
}

async function loadOrganizationUI() {
  if (!organizationUI.enabled) return;
  const panel = $("#tab-memories");
  const library = $("#mem-library");
  if (!panel || !library) return;
  panel.classList.add("is-org-ui");
  library.hidden = false;
  const mobileLibrary = window.matchMedia("(max-width: 900px)").matches;
  library.setAttribute("aria-hidden", String(mobileLibrary));
  library.inert = mobileLibrary;
  $("#mem-org-context").hidden = false;
  $("#dash-org-context-wrap").hidden = false;
  $("#graph-org-context-wrap").hidden = false;
  $("#store-org-workspace-wrap").hidden = false;
  ["tok-org-access", "tok-edit-org-access", "user-create-org-access", "arv-person-org-access"].forEach((id) => {
    const section = document.getElementById(id);
    if (section) section.hidden = false;
  });
  const feedback = $("#mem-org-feedback");
  const status = $("#mem-org-status");
  const retry = $("#mem-org-retry");
  if (feedback) feedback.hidden = false;
  organizationUI.loaded = false;
  organizationUI.error = "";
  organizationUI.permissions = [];
  if (status) { status.replaceChildren(loadingSpinner("Loading organization data…", "sm")); }
  if (retry) retry.hidden = true;
  renderOrganizationLibrary();
  const result = await api("/api/organization");
  if (!result.ok) {
    organizationUI.error = result.error || "Organization data could not be loaded.";
    organizationUI.workspaces = [];
    organizationUI.tags = [];
    organizationUI.views = [];
    organizationUI.permissions = [];
    if (status) status.textContent = organizationUI.error;
    if (retry) retry.hidden = false;
    renderOrganizationLibrary();
    return;
  }
  organizationUI.loaded = true;
  organizationUI.error = "";
  organizationUI.workspaces = Array.isArray(result.data.workspaces) ? result.data.workspaces : [];
  organizationUI.tags = Array.isArray(result.data.tags) ? result.data.tags : [];
  organizationUI.views = Array.isArray(result.data.views) ? result.data.views : [];
  organizationUI.permissions = Array.isArray(result.data.permissions) ? result.data.permissions : [];
  organizationUI.workspaceAccess = result.data.workspace_access || "all";
  organizationUI.loaded = true;
  if (status) status.textContent = "";
  if (retry) retry.hidden = true;
  renderOrganizationLibrary();
}

function changeOrganizationWorkspace(workspace) {
  organizationUI.workspace = workspace || "";
  memRouteOnly.workspace = organizationUI.workspace;
  memRouteOnly.view = "";
  memPage = 1;
  syncOrganizationContextSelectors();
  renderOrganizationLibrary();
  if (currentTab === "memories") loadMemories();
  else if (currentTab === "dashboard") loadDashboard();
}

function setupOrganizationUI() {
  if (!organizationUI.enabled) return;
  const openButton = $("#mem-library-open");
  const library = $("#mem-library");
  const scrim = $("#mem-org-library-scrim");
  const closeLibrary = (restoreFocus = true) => {
    document.body.classList.remove("mem-org-library-open");
    const mobile = window.matchMedia("(max-width: 900px)").matches;
    library?.setAttribute("aria-hidden", String(mobile));
    if (library) library.inert = mobile;
    if (openButton) openButton.setAttribute("aria-expanded", "false");
    if (scrim) scrim.hidden = true;
    if (restoreFocus && openButton && mobile) openButton.focus();
  };
  const openLibrary = () => {
    document.body.classList.add("mem-org-library-open");
    if (library) { library.inert = false; library.setAttribute("aria-hidden", "false"); }
    if (openButton) openButton.setAttribute("aria-expanded", "true");
    if (scrim) scrim.hidden = false;
    $("#mem-library-close")?.focus();
  };
  openButton?.addEventListener("click", openLibrary);
  $("#mem-library-close")?.addEventListener("click", () => closeLibrary());
  scrim?.addEventListener("click", () => closeLibrary());
  document.addEventListener("keydown", (event) => {
    if (!document.body.classList.contains("mem-org-library-open")) return;
    if (event.key === "Escape") { closeLibrary(); return; }
    if (event.key !== "Tab" || !library) return;
    const focusable = [...library.querySelectorAll("a[href],button:not(:disabled),select:not(:disabled),input:not(:disabled),textarea:not(:disabled),[tabindex]:not([tabindex='-1'])")];
    if (!focusable.length) return;
    const first = focusable[0], last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });
  window.matchMedia("(max-width: 900px)").addEventListener("change", (event) => {
    if (!library) return;
    library.inert = event.matches && !document.body.classList.contains("mem-org-library-open");
    if (!event.matches) closeLibrary(false);
  });
  $("#mem-org-locations")?.addEventListener("click", (event) => {
    const item = event.target.closest("[data-org-kind]");
    if (!item) return;
    changeOrganizationWorkspace(item.dataset.orgValue || "");
    closeLibrary();
  });
  $("#mem-org-workspaces")?.addEventListener("click", (event) => {
    const item = event.target.closest("[data-org-kind='workspace']");
    if (!item) return;
    changeOrganizationWorkspace(item.dataset.orgValue || "");
    closeLibrary();
  });
  $("#mem-org-views")?.addEventListener("click", (event) => {
    const action = event.target.closest("[data-org-view-action]");
    if (action) {
      const view = organizationUI.views.find((entry) => entry.id === action.dataset.viewId);
      if (view && action.dataset.orgViewAction === "edit") openOrganizationViewDialog(view);
      if (view && action.dataset.orgViewAction === "delete") openOrganizationViewDeleteDialog(view);
      return;
    }
    const item = event.target.closest("[data-org-kind='view']");
    if (!item) return;
    const view = organizationUI.views.find((entry) => entry.id === item.dataset.orgValue);
    if (!view) return;
    applyMemState({ ...RouteState.normalize(view.filters || {}), view: view.id, page: 1 });
    renderOrganizationLibrary();
    syncMemRoute();
    loadMemories();
    closeLibrary();
  });
  $("#mem-org-tags")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-org-tag]");
    if (!button) return;
    const state = readMemState();
    const slug = button.dataset.orgTag;
    const tags = state.tags.includes(slug) ? state.tags.filter((tag) => tag !== slug) : [...state.tags, slug];
    applyMemState({ ...state, tags, view: "", page: 1 });
    renderOrganizationLibrary();
    loadMemories();
  });
  $("#mem-org-tag-match")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-tag-match]");
    if (!button) return;
    applyMemState({ ...readMemState(), tag_match: button.dataset.tagMatch, view: "", page: 1 });
    renderOrganizationLibrary();
    loadMemories();
  });
  ["mem-org-context-select", "dash-org-context", "graph-org-context", "store-org-workspace"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", (event) => changeOrganizationWorkspace(event.target.value));
  });
  $("#mem-org-workspace-create")?.addEventListener("click", () => openOrganizationWorkspaceDialog());
  $("#mem-org-manage")?.addEventListener("click", () => activateTab("workspaces"));
  $("#mem-org-retry")?.addEventListener("click", loadOrganizationUI);
  $("#mem-org-view-create")?.addEventListener("click", () => openOrganizationViewDialog());
  $("#mem-org-workspaces")?.addEventListener("click", (event) => {
    const action = event.target.closest("[data-org-workspace-action]");
    if (!action) return;
    const workspace = organizationUI.workspaces.find((w) => w.slug === action.dataset.slug);
    if (workspace) openOrganizationWorkspaceDialog(workspace);
  });
  $("#mem-org-bulk-move")?.addEventListener("click", () => openOrganizationBulkDialog("move"));
  $("#mem-org-bulk-tags")?.addEventListener("click", () => openOrganizationBulkDialog("tags"));
  $("#mem-org-bulk-archive")?.addEventListener("click", () => applyOrganizationBulkAction("archive"));
  $("#mem-org-bulk-unarchive")?.addEventListener("click", () => applyOrganizationBulkAction("unarchive"));
  $("#mem-org-bulk-retry")?.addEventListener("click", retryOrganizationBulkAction);
  $("#mem-org-bulk-clear")?.addEventListener("click", () => {
    selectedMemIds.clear();
    organizationUI.failedBulk = null;
    updateBulkDeleteBtn();
    renderOrganizationBulkBar();
  });
  $("#mem-org-dialog-cancel")?.addEventListener("click", () => $("#mem-org-dialog")?.close());
  $("#mem-org-dialog-x")?.addEventListener("click", () => $("#mem-org-dialog")?.close());
  $("#mem-org-dialog-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = $("#mem-org-dialog-submit");
    if (typeof organizationUI.dialogSubmit !== "function" || submit?.disabled) return;
    if (submit) submit.disabled = true;
    try { await organizationUI.dialogSubmit(); }
    finally { if (submit && $("#mem-org-dialog")?.open) submit.disabled = false; }
  });
  $("#mem-org-dialog-content")?.addEventListener("click", (event) => {
    const control = event.target.closest("[data-org-workspace-action]");
    if (!control) return;
    const workspace = organizationUI.workspaces.find((w) => w.slug === control.dataset.slug);
    if (control.dataset.orgWorkspaceAction === "open" && workspace) {
      $("#mem-org-dialog").close();
      changeOrganizationWorkspace(workspace.slug);
      return;
    }
    if (control.dataset.orgWorkspaceAction === "edit" && workspace) openOrganizationWorkspaceDialog(workspace);
    if (control.dataset.orgWorkspaceAction === "merge" && workspace) openOrganizationMergeDialog(workspace, [workspace]);
    if (control.dataset.orgWorkspaceAction === "remove" && workspace) openOrganizationRemovalDialog(workspace);
    if (["archive", "unarchive"].includes(control.dataset.orgWorkspaceAction) && workspace) archiveOrganizationWorkspace(workspace);
  });
  ["tok-workspace-access", "tok-edit-workspace-access", "user-create-workspace-access", "arv-person-workspace-access", "tok-allowed-workspaces", "tok-edit-allowed-workspaces", "user-create-workspaces", "arv-person-workspaces"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", syncWorkspaceGrantControls);
  });
  $("#arv-person-org-save")?.addEventListener("click", savePersonOrganizationAccess);
}

function organizationDialogOpen(title, content, submitLabel, onSubmit) {
  const dialog = $("#mem-org-dialog");
  const titleEl = $("#mem-org-dialog-title");
  const contentEl = $("#mem-org-dialog-content");
  const status = $("#mem-org-dialog-status");
  const submit = $("#mem-org-dialog-submit");
  if (!dialog || !contentEl) return;
  if (titleEl) titleEl.textContent = title;
  contentEl.replaceChildren(content);
  setOrganizationDialogStatus("");
  if (submit) {
    submit.textContent = submitLabel || "Save";
    submit.hidden = !submitLabel;
    submit.disabled = false;
    submit.classList.toggle("btn--danger", /^(delete|remove|archive)/i.test(submitLabel || ""));
    submit.classList.toggle("btn--accent", !/^(delete|remove|archive)/i.test(submitLabel || ""));
  }
  organizationUI.dialogSubmit = onSubmit || (() => dialog.close());
  if (!dialog.open) dialog.showModal();
  contentEl.querySelector("input,select,textarea,button")?.focus({ preventScroll: true });
}

function organizationDialogField(labelText, control) {
  const label = document.createElement("label");
  label.className = "field";
  const text = document.createElement("span");
  text.className = "field-label";
  text.textContent = labelText;
  label.append(text, control);
  return label;
}

function loadingSpinner(label = "Loading…", size = "") {
  const wrap = document.createElement("div");
  wrap.className = "mem-loading" + (size ? ` mem-loading--${size}` : "");
  wrap.setAttribute("role", "status");
  wrap.setAttribute("aria-live", "polite");
  const spinner = document.createElement("span");
  spinner.className = "mem-spinner";
  spinner.setAttribute("aria-hidden", "true");
  const text = document.createElement("span");
  text.className = "mem-loading-text";
  text.textContent = label;
  wrap.append(spinner, text);
  return wrap;
}

function loadingSkeletonRows(count = 5) {
  const wrap = document.createElement("div");
  wrap.className = "mem-skeleton-list";
  wrap.setAttribute("aria-hidden", "true");
  for (let i = 0; i < count; i += 1) {
    const row = document.createElement("div");
    row.className = "mem-skeleton-row";
    const dot = document.createElement("span");
    dot.className = "mem-skeleton-dot";
    const lines = document.createElement("div");
    lines.className = "mem-skeleton-lines";
    const bar1 = document.createElement("span");
    bar1.className = "mem-skeleton-bar mem-skeleton-bar--title";
    const bar2 = document.createElement("span");
    bar2.className = "mem-skeleton-bar mem-skeleton-bar--meta";
    lines.append(bar1, bar2);
    const pill = document.createElement("span");
    pill.className = "mem-skeleton-pill";
    row.append(dot, lines, pill);
    wrap.appendChild(row);
  }
  return wrap;
}

function setButtonLoading(button, label) {
  if (!button) return () => {};
  const original = button.innerHTML;
  const wasDisabled = button.disabled;
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  const spinner = document.createElement("span");
  spinner.className = "mem-spinner mem-spinner--inline";
  spinner.setAttribute("aria-hidden", "true");
  button.replaceChildren(spinner, document.createTextNode(label || button.textContent.trim()));
  return () => {
    button.innerHTML = original;
    button.disabled = wasDisabled;
    button.removeAttribute("aria-busy");
  };
}

function setOrganizationDialogStatus(message, kind = "") {
  const status = $("#mem-org-dialog-status");
  if (!status) return;
  status.textContent = message || "";
  status.classList.toggle("is-error", kind === "error");
  status.classList.toggle("is-ok", kind === "ok");
}

function organizationInput(id, label, value = "", type = "text", placeholder = "") {
  const input = document.createElement("input");
  input.className = "input";
  input.id = id;
  input.name = id;
  input.type = type;
  input.value = value || "";
  if (placeholder) input.placeholder = placeholder;
  input.required = id === "org-workspace-name" || id === "org-workspace-slug" || id === "org-view-name";
  return organizationDialogField(label, input);
}

function organizationSelect(id, label, options, value = "") {
  const select = document.createElement("select");
  select.className = "select";
  select.id = id;
  select.name = id;
  options.forEach(([optionValue, optionLabel]) => {
    const option = document.createElement("option");
    option.value = optionValue;
    option.textContent = optionLabel;
    select.appendChild(option);
  });
  select.value = value;
  return organizationDialogField(label, select);
}

function openOrganizationWorkspaceDialog(workspace = null) {
  if (!organizationCanManage("workspace:manage")) return;
  const content = document.createElement("div");
  content.append(
    organizationInput("org-workspace-name", "Workspace name", workspace?.name || "", "text", "e.g. Product"),
    organizationInput("org-workspace-slug", "Workspace slug", workspace?.slug || "")
  );
  const slug = content.querySelector("#org-workspace-slug");
  if (workspace && slug) { slug.readOnly = true; slug.setAttribute("aria-describedby", "org-workspace-slug-help"); }
  const description = document.createElement("textarea");
  description.className = "input";
  description.id = "org-workspace-description";
  description.value = workspace?.description || "";
  content.append(organizationDialogField("Description", description));
  content.append(organizationSelect("org-workspace-scope", "Default scope", [
    ["", "No default"], ["global", "global"], ["project", "project"], ["agent", "agent"], ["user", "user"],
  ], workspace?.default_scope || ""));
  content.append(organizationInput("org-workspace-default-tags", "Default tags", (workspace?.default_tags || []).join(", "), "text", "e.g. triage, roadmap"));
  content.append(organizationInput("org-workspace-pinned-tags", "Pinned tags", (workspace?.pinned_tags || []).join(", "), "text", "e.g. pinned, important"));
  if (workspace && slug) {
    const help = document.createElement("p");
    help.id = "org-workspace-slug-help";
    help.className = "field-hint";
    help.textContent = "Workspace slugs cannot be changed after creation.";
    content.appendChild(help);
  }
  organizationDialogOpen(workspace ? "Edit workspace" : "Create workspace", content, workspace ? "Save changes" : "Create workspace", async () => {
    const body = {
      name: $("#org-workspace-name").value.trim(),
      description: $("#org-workspace-description").value.trim(),
      default_scope: $("#org-workspace-scope").value || null,
      default_tags: parseNameList($("#org-workspace-default-tags").value),
      pinned_tags: parseNameList($("#org-workspace-pinned-tags").value),
    };
    if (!workspace) body.slug = $("#org-workspace-slug").value.trim();
    const result = await api(workspace ? `/api/workspaces/${encodeURIComponent(workspace.slug)}` : "/api/workspaces", {
      method: workspace ? "PATCH" : "POST", body,
    });
    if (!result.ok) { setOrganizationDialogStatus(result.error || "Workspace save failed.", "error"); return; }
    $("#mem-org-dialog").close();
    await loadOrganizationUI();
  });
}

function buildOrganizationManager({ onOpenWorkspace = null } = {}) {
  const content = document.createElement("div");
  content.className = "mem-org-manager users-card";
  const toolbar = document.createElement("div");
  toolbar.className = "mem-org-manager-toolbar";
  const searchWrap = document.createElement("label");
  searchWrap.className = "people-search";
  const searchIcon = document.createElement("span");
  searchIcon.className = "people-search__icon";
  searchIcon.setAttribute("aria-hidden", "true");
  searchIcon.textContent = "⌕";
  const search = document.createElement("input");
  search.className = "people-search__input";
  search.type = "search";
  search.id = "org-manage-search";
  search.placeholder = "Search workspaces…";
  search.autocomplete = "off";
  search.setAttribute("aria-label", "Search workspaces");
  searchWrap.append(searchIcon, search);
  const create = document.createElement("button");
  create.type = "button";
  create.className = "btn btn--accent";
  create.id = "org-manage-create";
  create.textContent = "New workspace";
  create.disabled = !organizationCanManage("workspace:manage");
  toolbar.append(searchWrap, create);
  const tabs = document.createElement("div");
  tabs.className = "users-tabs mem-org-manager-tabs";
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "Workspace status");
  const filterRow = document.createElement("div");
  filterRow.className = "mem-org-manager-filters";
  const sizeFilter = document.createElement("label");
  sizeFilter.className = "mem-org-manager-filter-field";
  const sizeLabel = document.createElement("span");
  sizeLabel.className = "muted small";
  sizeLabel.textContent = "Memories";
  const sizeSelect = document.createElement("select");
  sizeSelect.className = "select select--sm mem-org-manager-size";
  sizeSelect.setAttribute("aria-label", "Filter by memory count");
  [["any", "Any size"], ["empty", "Empty (0)"], ["small", "1–9"], ["medium", "10–99"], ["large", "100+"]].forEach(([value, text]) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = text;
    sizeSelect.appendChild(option);
  });
  sizeFilter.append(sizeLabel, sizeSelect);
  const sortFilter = document.createElement("label");
  sortFilter.className = "mem-org-manager-filter-field";
  const sortLabel = document.createElement("span");
  sortLabel.className = "muted small";
  sortLabel.textContent = "Sort";
  const sortSelect = document.createElement("select");
  sortSelect.className = "select select--sm mem-org-manager-sort";
  sortSelect.setAttribute("aria-label", "Sort workspaces");
  [["name", "Name A–Z"], ["count-desc", "Most memories"], ["count-asc", "Fewest memories"]].forEach(([value, text]) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = text;
    sortSelect.appendChild(option);
  });
  sortFilter.append(sortLabel, sortSelect);
  filterRow.append(sizeFilter, sortFilter);

  const list = document.createElement("div");
  list.className = "people-list-panel mem-org-manager-list";
  list.setAttribute("role", "list");
  const summary = document.createElement("p");
  summary.className = "muted small mem-org-manager-summary";
  const bulkbar = document.createElement("div");
  bulkbar.className = "mem-org-manager-bulkbar";
  bulkbar.hidden = true;
  const bulkLabel = document.createElement("strong");
  bulkLabel.className = "mem-org-manager-bulk-label";
  const bulkMerge = document.createElement("button");
  bulkMerge.type = "button";
  bulkMerge.className = "btn btn--accent";
  bulkMerge.textContent = "Merge selected…";
  const bulkClear = document.createElement("button");
  bulkClear.type = "button";
  bulkClear.className = "btn btn--ghost";
  bulkClear.textContent = "Clear selection";
  bulkbar.append(bulkLabel, bulkMerge, bulkClear);

  const pager = document.createElement("nav");
  pager.className = "mem-org-manager-pager";
  pager.setAttribute("aria-label", "Workspace pages");
  const pagerPrev = document.createElement("button");
  pagerPrev.type = "button";
  pagerPrev.className = "btn btn--ghost btn--xs";
  pagerPrev.textContent = "« Prev";
  const pagerInfo = document.createElement("span");
  pagerInfo.className = "muted small mem-org-manager-page-info";
  pagerInfo.setAttribute("aria-live", "polite");
  const pagerNext = document.createElement("button");
  pagerNext.type = "button";
  pagerNext.className = "btn btn--ghost btn--xs";
  pagerNext.textContent = "Next »";
  const pageSizeLabel = document.createElement("label");
  pageSizeLabel.className = "mem-org-manager-filter-field";
  const pageSizeText = document.createElement("span");
  pageSizeText.className = "muted small";
  pageSizeText.textContent = "Per page";
  const pageSizeSelect = document.createElement("select");
  pageSizeSelect.className = "select select--sm mem-org-manager-pagesize";
  pageSizeSelect.setAttribute("aria-label", "Workspaces per page");
  ["10", "25", "50"].forEach((value) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value;
    pageSizeSelect.appendChild(option);
  });
  pageSizeSelect.value = "25";
  pageSizeLabel.append(pageSizeText, pageSizeSelect);
  pager.append(pagerPrev, pagerInfo, pagerNext, pageSizeLabel);
  content.append(toolbar, tabs, filterRow, summary, bulkbar, list, pager);

  const state = { filter: "active", query: "", size: "any", sort: "name", page: 1, pageSize: 25 };
  const selected = new Set();
  const canManage = organizationCanManage("workspace:manage");
  const all = organizationUI.workspaces;
  const counts = {
    active: all.filter((w) => (w.status || "active") === "active").length,
    archived: all.filter((w) => w.status === "archived").length,
  };

  const renderTabs = () => {
    tabs.replaceChildren(...[["active", "Active"], ["archived", "Archived"]].map(([key, label]) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "users-tab mem-org-manager-tab";
      button.dataset.filter = key;
      button.setAttribute("role", "tab");
      button.setAttribute("aria-selected", String(state.filter === key));
      button.classList.toggle("is-on", state.filter === key);
      button.textContent = `${label} (${counts[key]})`;
      return button;
    }));
  };

  const headerRow = document.createElement("div");
  headerRow.className = "mem-org-manager-head";
  const selectAll = document.createElement("input");
  selectAll.type = "checkbox";
  selectAll.className = "mem-org-manager-check";
  selectAll.setAttribute("aria-label", "Select all visible workspaces");
  const headerText = document.createElement("span");
  headerText.className = "muted small";
  headerText.textContent = "Workspace";
  headerRow.append(selectAll, headerText);

  const inSizeBucket = (n) => {
    const count = Number(n ?? 0);
    if (state.size === "empty") return count === 0;
    if (state.size === "small") return count >= 1 && count <= 9;
    if (state.size === "medium") return count >= 10 && count <= 99;
    if (state.size === "large") return count >= 100;
    return true;
  };
  const SIZE_LABELS = { any: "Any size", empty: "Empty (0)", small: "1–9", medium: "10–99", large: "100+" };

  const visibleRows = () => {
    const query = state.query.trim().toLowerCase();
    const rows = all
      .filter((w) => (w.status || "active") === state.filter)
      .filter((w) => !query || `${w.name || ""} ${w.slug || ""} ${w.description || ""}`.toLowerCase().includes(query))
      .filter((w) => inSizeBucket(w.count));
    if (state.sort === "count-desc") rows.sort((a, b) => Number(b.count ?? 0) - Number(a.count ?? 0) || String(a.name || a.slug).localeCompare(String(b.name || b.slug)));
    else if (state.sort === "count-asc") rows.sort((a, b) => Number(a.count ?? 0) - Number(b.count ?? 0) || String(a.name || a.slug).localeCompare(String(b.name || b.slug)));
    else rows.sort((a, b) => String(a.name || a.slug).localeCompare(String(b.name || b.slug)));
    return rows;
  };

  const pageRows = () => {
    const rows = visibleRows();
    const totalPages = Math.max(1, Math.ceil(rows.length / state.pageSize));
    if (state.page > totalPages) state.page = totalPages;
    if (state.page < 1) state.page = 1;
    return { rows, totalPages, page: state.page };
  };

  const renderBulkbar = () => {
    bulkbar.hidden = selected.size === 0;
    bulkLabel.textContent = `${selected.size} selected`;
    const { rows, page } = pageRows();
    const start = (page - 1) * state.pageSize;
    const visible = rows.slice(start, start + state.pageSize);
    const allVisible = visible.length > 0 && visible.every((w) => selected.has(w.slug));
    const someVisible = visible.some((w) => selected.has(w.slug));
    selectAll.checked = allVisible;
    selectAll.indeterminate = !allVisible && someVisible;
  };

  const renderList = () => {
    const query = state.query.trim().toLowerCase();
    const { rows, totalPages, page } = pageRows();
    const total = visibleRows().length;
    const sizeNote = state.size !== "any" ? ` · ${SIZE_LABELS[state.size]} memories` : "";
    summary.textContent = total
      ? `${total} ${total === 1 ? "workspace" : "workspaces"}${query ? ` matching “${state.query.trim()}”` : ""}${sizeNote}${totalPages > 1 ? ` · page ${page} of ${totalPages}` : ""}`
      : query ? `No workspaces match “${state.query.trim()}”.` : state.size !== "any" ? `No ${state.filter} workspaces with ${SIZE_LABELS[state.size]} memories.` : `No ${state.filter} workspaces.`;
    const start = (page - 1) * state.pageSize;
    const pageSlice = rows.slice(start, start + state.pageSize);
    pagerPrev.disabled = page <= 1;
    pagerNext.disabled = page >= totalPages;
    pagerInfo.textContent = total ? `${start + 1}–${Math.min(total, start + state.pageSize)} of ${total}` : "0 workspaces";
    list.replaceChildren(...pageSlice.map((workspace) => {
      const row = document.createElement("div");
      row.className = "mem-org-manage-row";
      row.setAttribute("role", "listitem");
      row.dataset.slug = workspace.slug;
      row.classList.toggle("is-selected", selected.has(workspace.slug));

      const check = document.createElement("input");
      check.type = "checkbox";
      check.className = "mem-org-manager-check";
      check.checked = selected.has(workspace.slug);
      check.setAttribute("aria-label", `Select ${workspace.name || workspace.slug}`);
      check.addEventListener("change", () => {
        if (check.checked) selected.add(workspace.slug);
        else selected.delete(workspace.slug);
        row.classList.toggle("is-selected", check.checked);
        renderBulkbar();
      });

      const dot = document.createElement("span");
      dot.className = "mem-org-color-dot";
      dot.setAttribute("aria-hidden", "true");
      if (workspace.color) dot.style.background = workspace.color;

      const body = document.createElement("div");
      body.className = "mem-org-manage-body";
      const title = document.createElement("strong");
      title.textContent = workspace.name || workspace.slug;
      const meta = document.createElement("span");
      meta.className = "muted small";
      const bits = [
        `${Number(workspace.count ?? 0).toLocaleString()} memories`,
        workspace.slug,
        workspace.default_scope ? `default: ${workspace.default_scope}` : "",
        (workspace.pinned_tags || []).length ? `${workspace.pinned_tags.length} pinned` : "",
      ].filter(Boolean);
      meta.textContent = bits.join(" · ");
      body.append(title, meta);
      if (workspace.description) {
        const desc = document.createElement("span");
        desc.className = "muted small mem-org-manage-desc";
        desc.textContent = workspace.description;
        body.appendChild(desc);
      }

      const actions = document.createElement("div");
      actions.className = "mem-org-manage-actions";
      const open = document.createElement("button");
      open.type = "button";
      open.className = "btn btn--ghost btn--xs";
      open.dataset.orgWorkspaceAction = "open";
      open.dataset.slug = workspace.slug;
      open.textContent = "Open";
      actions.appendChild(open);
      [["edit", "Edit"], ["merge", "Merge…"], [workspace.status === "archived" ? "unarchive" : "archive", workspace.status === "archived" ? "Unarchive" : "Archive"], ["remove", "Remove…"]].forEach(([action, label]) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "btn btn--ghost btn--xs";
        button.dataset.orgWorkspaceAction = action;
        button.dataset.slug = workspace.slug;
        button.textContent = label;
        button.disabled = !canManage;
        actions.appendChild(button);
      });
      row.append(check, dot, body, actions);
      return row;
    }));
    list.prepend(headerRow);
    renderBulkbar();
  };

  tabs.addEventListener("click", (event) => {
    const button = event.target.closest("[data-filter]");
    if (!button) return;
    state.filter = button.dataset.filter;
    state.page = 1;
    selected.clear();
    renderTabs();
    renderList();
  });
  sizeSelect.addEventListener("change", () => { state.size = sizeSelect.value; state.page = 1; renderList(); });
  sortSelect.addEventListener("change", () => { state.sort = sortSelect.value; state.page = 1; renderList(); });
  pageSizeSelect.addEventListener("change", () => { state.pageSize = Number(pageSizeSelect.value) || 25; state.page = 1; renderList(); });
  pagerPrev.addEventListener("click", () => { state.page -= 1; renderList(); });
  pagerNext.addEventListener("click", () => { state.page += 1; renderList(); });
  selectAll.addEventListener("change", () => {
    const { rows, page } = pageRows();
    const start = (page - 1) * state.pageSize;
    const visible = rows.slice(start, start + state.pageSize);
    if (selectAll.checked) visible.forEach((w) => selected.add(w.slug));
    else visible.forEach((w) => selected.delete(w.slug));
    renderList();
  });
  bulkClear.addEventListener("click", () => {
    selected.clear();
    renderList();
  });
  bulkMerge.addEventListener("click", () => {
    const sources = all.filter((w) => selected.has(w.slug));
    if (sources.length) openOrganizationMergeDialog(null, sources);
  });
  search.addEventListener("input", () => { state.query = search.value; state.page = 1; renderList(); });
  create.addEventListener("click", () => openOrganizationWorkspaceDialog());
  list.addEventListener("click", (event) => {
    const control = event.target.closest("[data-org-workspace-action]");
    if (!control) return;
    const workspace = all.find((w) => w.slug === control.dataset.slug);
    if (!workspace) return;
    const action = control.dataset.orgWorkspaceAction;
    if (action === "open") {
      if (onOpenWorkspace) onOpenWorkspace(workspace);
      else {
        $("#mem-org-dialog")?.close();
        changeOrganizationWorkspace(workspace.slug);
      }
      return;
    }
    if (action === "edit") openOrganizationWorkspaceDialog(workspace);
    if (action === "merge") openOrganizationMergeDialog(workspace, [workspace]);
    if (action === "remove") openOrganizationRemovalDialog(workspace);
    if (action === "archive" || action === "unarchive") archiveOrganizationWorkspace(workspace);
  });
  renderTabs();
  renderList();
  return content;
}

async function loadWorkspacesTab() {
  const body = $("#ws-page-body");
  if (!body) return;
  if (!organizationUI.enabled) {
    body.innerHTML = `<div class="empty-state">
      <div class="empty-state-title">Workspace organization is off</div>
      <div class="empty-state-desc">Start the server with MEMORY_ORG_API=1 and MEMORY_ORG_UI=1 to manage workspaces.</div>
    </div>`;
    return;
  }
  if (!organizationUI.loaded) {
    body.replaceChildren(loadingSpinner("Loading workspaces…"), loadingSkeletonRows(5));
    await loadOrganizationUI();
  }
  if (organizationUI.error) {
    body.innerHTML = `<div class="empty-state">
      <div class="empty-state-title">Could not load workspaces</div>
      <div class="empty-state-desc">${escapeHtml(organizationUI.error)}</div>
    </div>`;
    return;
  }
  body.replaceChildren(buildOrganizationManager({
    onOpenWorkspace: (workspace) => {
      changeOrganizationWorkspace(workspace.slug);
      activateTab("memories");
    },
  }));
  const create = $("#ws-page-create");
  if (create) create.disabled = !organizationCanManage("workspace:manage");
}

function syncWorkspacesTabVisibility() {
  const enabled = !!organizationUI.enabled;
  $$('[data-tab="workspaces"]').forEach((el) => el.classList.toggle("hidden", !enabled));
  const panel = $("#tab-workspaces");
  if (panel) panel.hidden = !enabled;
  if (!enabled && currentTab === "workspaces") activateTab("dashboard");
}

function setupWorkspacesTab() {
  $("#ws-page-refresh")?.addEventListener("click", async (event) => {
    const restore = setButtonLoading(event.currentTarget, "Refreshing…");
    try {
      await loadOrganizationUI();
      await loadWorkspacesTab();
    } finally {
      restore();
    }
  });
  $("#ws-page-create")?.addEventListener("click", () => openOrganizationWorkspaceDialog());
}

function openOrganizationManageDialog() {
  organizationDialogOpen("Manage workspaces", buildOrganizationManager(), "Done", () => $("#mem-org-dialog").close());
}

function archiveOrganizationWorkspace(workspace) {
  const archived = workspace.status === "archived";
  const action = archived ? "unarchive" : "archive";
  const verb = archived ? "Unarchive" : "Archive";
  const content = document.createElement("p");
  content.textContent = archived
    ? `Unarchive ${workspace.name || workspace.slug}? It will return to active workspace lists.`
    : `Archive ${workspace.name || workspace.slug}? Memories remain stored; the workspace is hidden from default lists.`;
  organizationDialogOpen(`${verb} workspace`, content, `${verb} workspace`, async () => {
    const result = await api(`/api/workspaces/${encodeURIComponent(workspace.slug)}/${action}`, { method: "POST" });
    if (!result.ok) { setOrganizationDialogStatus(result.error || "Could not archive workspace.", "error"); return; }
    $("#mem-org-dialog").close();
    await loadOrganizationUI();
  });
}

function organizationRemovalStorageKey(workspaceSlug) {
  return `memory-org-removal:${workspaceSlug}`;
}

function readPendingOrganizationRemoval(workspaceSlug) {
  try { return JSON.parse(sessionStorage.getItem(organizationRemovalStorageKey(workspaceSlug)) || "null"); }
  catch { return null; }
}

function savePendingOrganizationRemoval(removal) {
  try {
    sessionStorage.setItem(organizationRemovalStorageKey(removal.workspace.slug), JSON.stringify({
      action: removal.action, target: removal.target, key: removal.key,
    }));
  } catch { /* The visible dialog still permits an in-page retry. */ }
}

function clearPendingOrganizationRemoval(workspaceSlug) {
  try { sessionStorage.removeItem(organizationRemovalStorageKey(workspaceSlug)); }
  catch { /* A completed operation remains idempotent server-side. */ }
}

function openOrganizationRemovalDialog(workspace) {
  const content = document.createElement("div");
  const help = document.createElement("p");
  help.className = "muted small";
  const pending = readPendingOrganizationRemoval(workspace.slug);
  const removal = pending
    ? { workspace, action: pending.action, target: pending.target || null, key: pending.key, confirmed: true }
    : { workspace, action: "", target: null, key: "", confirmed: false };
  if (pending) {
    help.textContent = `A ${pending.action} operation for this workspace was interrupted. Continue with the same idempotency key to resume safely.`;
    content.appendChild(help);
  } else {
    content.append(
      organizationSelect("org-remove-action", "What should happen?", [
        ["archive", "Archive workspace definition (keep memories)"],
        ["reassign", "Move memories to another workspace"],
        ["unassign", "Move memories to Unassigned"],
      ], "archive"),
      organizationSelect("org-remove-target", "Destination workspace", organizationUI.workspaces
        .filter((item) => item.slug !== workspace.slug && (item.status || "active") === "active")
        .map((item) => [item.slug, item.name || item.slug]))
    );
    help.textContent = "First we’ll run a read-only impact check. Nothing changes until you confirm the summary.";
    content.appendChild(help);
    const targetField = content.querySelector("#org-remove-target")?.closest("label");
    if (targetField) targetField.hidden = true;
    content.querySelector("#org-remove-action")?.addEventListener("change", (event) => {
      if (targetField) targetField.hidden = event.target.value !== "reassign";
    });
  }
  organizationDialogOpen(pending ? `Resume removal · ${workspace.name || workspace.slug}` : `Remove ${workspace.name || workspace.slug}`, content, pending ? "Continue removal" : "Review impact", async () => {
    if (!removal.confirmed) {
      removal.action = $("#org-remove-action").value;
      removal.target = removal.action === "reassign" ? $("#org-remove-target").value : null;
      removal.key = `ui-${crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`}`;
      const body = { action: removal.action, target: removal.target, dry_run: true, idempotency_key: removal.key };
      const result = await api(`/api/workspaces/${encodeURIComponent(workspace.slug)}/remove`, { method: "POST", body });
      if (!result.ok) { setOrganizationDialogStatus(result.error || "Impact check failed.", "error"); return; }
      const summary = result.data.summary || {};
      const report = document.createElement("p");
      report.className = "mem-org-removal-summary";
      report.textContent = `${summary.memories || 0} memories · ${summary.shared_views || 0} shared views · ${Object.values(summary.grants_to_remove || {}).reduce((sum, n) => sum + Number(n || 0), 0)} access grants affected.`;
      content.replaceChildren(report, help);
      removal.confirmed = true;
      $("#mem-org-dialog-title").textContent = "Review impact before continuing";
      $("#mem-org-dialog-submit").textContent = `Confirm ${removal.action}`;
      setOrganizationDialogStatus("Dry-run complete; no data has changed.", "ok");
      return;
    }
    savePendingOrganizationRemoval(removal);
    const body = { action: removal.action, target: removal.target, dry_run: false, idempotency_key: removal.key };
    let result;
    do {
      result = await api(`/api/workspaces/${encodeURIComponent(workspace.slug)}/remove`, { method: "POST", body });
      if (!result.ok) {
        setOrganizationDialogStatus(result.error || "Removal failed; retry to resume the same operation.", "error");
        $("#mem-org-dialog-submit").textContent = "Retry operation";
        return;
      }
      const op = result.data.operation || result.data;
      const errors = Array.isArray(op.errors) ? op.errors : [];
      setOrganizationDialogStatus(`${op.processed || result.data.count || 0} memories processed${errors.length ? ` · ${errors.length} errors. ${errors[0].id}: ${errors[0].error}. Retry to resume.` : ""}`);
      if (errors.length) {
        $("#mem-org-dialog-submit").textContent = "Retry failed item";
        return;
      }
      if (!result.data.has_more) break;
    } while (true);
    clearPendingOrganizationRemoval(workspace.slug);
    $("#mem-org-dialog").close();
    await loadOrganizationUI();
    loadMemories();
  });
}

function openOrganizationMergeDialog(source, sources = null) {
  if (!organizationCanManage("workspace:manage")) return;
  const list = (sources && sources.length) ? sources : (source ? [source] : []);
  if (!list.length) return;
  const sourceSlugs = new Set(list.map((w) => w.slug));
  const primary = list[0];
  const targets = organizationUI.workspaces
    .filter((item) => !sourceSlugs.has(item.slug) && (item.status || "active") === "active");
  const titleFor = (n) => n === 1
    ? `Merge · ${primary.name || primary.slug}`
    : `Merge ${n} workspaces`;
  if (!targets.length) {
    organizationDialogOpen(titleFor(list.length), (() => {
      const note = document.createElement("p");
      note.className = "muted small";
      note.textContent = "There is no other active workspace to merge into. Create one first, then merge.";
      return note;
    })(), "Done", () => $("#mem-org-dialog").close());
    return;
  }
  const totalMemories = () => list.reduce((sum, w) => sum + Number(w.count ?? 0), 0);
  const fmt = (n) => Number(n || 0).toLocaleString();

  const content = document.createElement("div");
  content.className = "org-dialog-stack";

  // Sources
  const sourceSection = document.createElement("section");
  sourceSection.className = "org-dialog-section";
  const sourceHead = document.createElement("div");
  sourceHead.className = "org-dialog-section-head";
  const sourceTitle = document.createElement("h3");
  sourceTitle.textContent = list.length === 1 ? "Source workspace" : `Sources · ${list.length}`;
  const sourceMeta = document.createElement("span");
  sourceMeta.className = "muted small";
  sourceMeta.textContent = `${fmt(totalMemories())} memories`;
  sourceHead.append(sourceTitle, sourceMeta);
  const sourceList = document.createElement("ul");
  sourceList.className = "org-dialog-source-list";
  list.forEach((w) => {
    const item = document.createElement("li");
    const dot = document.createElement("span");
    dot.className = "mem-org-color-dot";
    dot.setAttribute("aria-hidden", "true");
    if (w.color) dot.style.background = w.color;
    const name = document.createElement("strong");
    name.textContent = w.name || w.slug;
    const count = document.createElement("span");
    count.className = "muted small";
    count.textContent = `${fmt(w.count)} memories`;
    item.append(dot, name, count);
    sourceList.appendChild(item);
  });
  sourceSection.append(sourceHead, sourceList);

  // Destination
  const destSection = document.createElement("section");
  destSection.className = "org-dialog-section";
  const destHead = document.createElement("div");
  destHead.className = "org-dialog-section-head";
  const destTitle = document.createElement("h3");
  destTitle.textContent = "Destination";
  destHead.appendChild(destTitle);
  const destField = organizationSelect("org-merge-target", "Destination workspace",
    targets.map((item) => [item.slug, `${item.name || item.slug} · ${fmt(item.count)} memories`]));
  const destLabel = destField.querySelector(".field-label");
  if (destLabel) destLabel.classList.add("sr-only");
  destSection.append(destHead, destField);

  // Impact (filled by dry-run)
  const impactBox = document.createElement("div");
  impactBox.className = "org-dialog-impact";
  impactBox.hidden = true;
  const impactGrid = document.createElement("div");
  impactGrid.className = "org-dialog-impact-grid";
  const impactCells = {};
  [["memories", "Memories"], ["views", "Shared views"], ["grants", "Access grants"]].forEach(([key, label]) => {
    const cell = document.createElement("div");
    cell.className = "org-dialog-impact-cell";
    const value = document.createElement("strong");
    value.textContent = "—";
    const caption = document.createElement("span");
    caption.textContent = label;
    cell.append(value, caption);
    impactGrid.appendChild(cell);
    impactCells[key] = value;
  });
  const impactNote = document.createElement("p");
  impactNote.className = "org-dialog-impact-note";
  impactNote.hidden = true;
  impactBox.append(impactGrid, impactNote);

  const warning = document.createElement("p");
  warning.className = "mem-org-remove-warning";
  warning.textContent = "Each source will be archived. Its memories and shared views move to the destination, and its slug stays as an alias so old links keep working. Nothing is deleted.";

  content.append(sourceSection, destSection, impactBox, warning);

  const merge = { confirmed: false, key: "", target: null, dry: null };
  const newKey = () => `ui-merge-${crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`}`;
  const runOne = async (src, dryRun) => api(`/api/workspaces/${encodeURIComponent(src.slug)}/remove`, {
    method: "POST",
    body: { action: "reassign", target: merge.target, dry_run: dryRun, idempotency_key: dryRun ? merge.key : merge.keys[src.slug] },
  });
  const applyConfirmView = (target) => {
    $("#mem-org-dialog-title").textContent = `Merge into ${target?.name || merge.target}?`;
    $("#mem-org-dialog-submit").textContent = "Confirm merge";
    const dest = $("#org-merge-target");
    if (dest) dest.disabled = true;
  };
  organizationDialogOpen(titleFor(list.length), content, "Review impact", async () => {
    const targetSlug = $("#org-merge-target").value;
    const target = organizationUI.workspaces.find((w) => w.slug === targetSlug);
    if (!merge.confirmed) {
      merge.target = targetSlug;
      merge.key = newKey();
      merge.keys = Object.fromEntries(list.map((w) => [w.slug, `${merge.key}-${w.slug}`]));
      const dry = [];
      for (const src of list) {
        const result = await runOne(src, true);
        if (!result.ok) { setOrganizationDialogStatus(result.error || `Impact check failed for ${src.name || src.slug}.`, "error"); return; }
        dry.push({ src, summary: result.data.summary || {} });
      }
      merge.dry = dry;
      const totM = dry.reduce((s, d) => s + Number(d.summary.memories || 0), 0);
      const totV = dry.reduce((s, d) => s + Number(d.summary.shared_views || 0), 0);
      const totG = dry.reduce((s, d) => s + Object.values(d.summary.grants_to_remove || {}).reduce((a, n) => a + Number(n || 0), 0), 0);
      const conflicts = dry.reduce((s, d) => s + (d.summary.view_conflicts || []).length, 0);
      impactCells.memories.textContent = fmt(totM);
      impactCells.views.textContent = fmt(totV);
      impactCells.grants.textContent = fmt(totG);
      impactBox.hidden = false;
      impactNote.hidden = !conflicts;
      if (conflicts) impactNote.textContent = `${conflicts} shared-view name conflict(s) — resolve those in the destination first.`;
      impactNote.classList.toggle("is-error", conflicts > 0);
      merge.confirmed = true;
      applyConfirmView(target);
      setOrganizationDialogStatus("Dry-run complete; no data has changed.", "ok");
      return;
    }
    for (const src of list) {
      let result;
      do {
        result = await runOne(src, false);
        if (!result.ok) {
          setOrganizationDialogStatus(result.error || `Merge failed for ${src.name || src.slug}; retry to resume.`, "error");
          $("#mem-org-dialog-submit").textContent = "Retry merge";
          return;
        }
        const op = result.data.operation || result.data;
        const errors = Array.isArray(op.errors) ? op.errors : [];
        setOrganizationDialogStatus(`${src.name || src.slug}: ${op.processed || 0} merged${errors.length ? ` · ${errors.length} errors. ${errors[0].id}: ${errors[0].error}. Retry to resume.` : ""}`, errors.length ? "error" : "");
        if (errors.length) {
          $("#mem-org-dialog-submit").textContent = "Retry failed item";
          return;
        }
        if (!result.data.has_more) break;
      } while (true);
    }
    $("#mem-org-dialog").close();
    showToast(`Merged ${list.length} into ${organizationOptionLabel(merge.target)}`, "ok");
    await loadOrganizationUI();
    if (currentTab === "workspaces") await loadWorkspacesTab();
    loadMemories();
    loadDashboard();
  });
}

function openOrganizationBulkDialog(kind) {
  const count = selectedMemIds.size;
  if (!count) return;
  const content = document.createElement("div");
  if (kind === "move") {
    content.append(organizationSelect("org-bulk-destination", "Destination", [
      ["__unassigned__", "Unassigned"],
      ...organizationUI.workspaces.filter((w) => (w.status || "active") === "active").map((w) => [w.slug, w.name || w.slug]),
    ]));
    const note = document.createElement("p");
    note.className = "muted small";
    note.textContent = `${count} selected memories will be moved. Unassign is an explicit separate action.`;
    content.appendChild(note);
  } else {
    content.append(
      organizationInput("org-bulk-add-tags", "Add tags (comma-separated)"),
      organizationInput("org-bulk-remove-tags", "Remove tags (comma-separated)")
    );
    const note = document.createElement("p");
    note.className = "muted small";
    note.textContent = `${count} selected memories will be updated.`;
    content.appendChild(note);
  }
  organizationDialogOpen(kind === "move" ? "Move selected memories" : "Edit selected tags", content, "Apply changes", async () => {
    const payload = kind === "move"
      ? { workspace: $("#org-bulk-destination").value }
      : { add_tags: parseNameList($("#org-bulk-add-tags").value), remove_tags: parseNameList($("#org-bulk-remove-tags").value) };
    if (kind === "tags" && !payload.add_tags.length && !payload.remove_tags.length) {
      setOrganizationDialogStatus("Enter at least one tag to add or remove.", "error");
      return;
    }
    $("#mem-org-dialog").close();
    await runOrganizationBulkAction(kind, payload);
  });
}

function applyOrganizationBulkAction(action) {
  const count = selectedMemIds.size;
  if (!count) return;
  const content = document.createElement("p");
  content.textContent = `${action === "archive" ? "Archive" : "Restore"} ${count} selected memories? This can be recovered later.`;
  organizationDialogOpen(action === "archive" ? "Archive memories" : "Restore memories", content, "Confirm", async () => {
    $("#mem-org-dialog").close();
    await runOrganizationBulkAction(action, {});
  });
}

async function runOrganizationBulkAction(action, payload = {}, retryIds = null) {
  const ids = retryIds || Array.from(selectedMemIds);
  if (!ids.length) return;
  const status = $("#mem-org-bulk-status");
  if (status) status.textContent = `Updating ${ids.length} memories…`;
  const isArchive = action === "archive" || action === "unarchive";
  const body = { ids, ...payload };
  if (action === "move" && body.workspace === "__unassigned__") {
    delete body.workspace;
    body.unassign_workspace = true;
  }
  const endpoint = isArchive ? `/api/memories/bulk-${action}` : "/api/memories/bulk-edit";
  const result = await api(endpoint, { method: "POST", body });
  if (!result.ok) {
    if (status) status.textContent = result.error || "Bulk update failed; your selection is preserved.";
    organizationUI.failedBulk = { action, payload, ids };
    renderOrganizationBulkBar();
    showToast(result.error || "Bulk update failed", "err");
    return;
  }
  const data = result.data || {};
  const succeeded = isArchive ? (action === "archive" ? data.archived || [] : data.unarchived || []) : data.updated || [];
  const errors = Array.isArray(data.errors) ? data.errors : [];
  succeeded.forEach((id) => selectedMemIds.delete(id));
  const failed = errors.map((item) => item.id).filter(Boolean);
  if (failed.length) {
    organizationUI.failedBulk = { action, payload, ids: failed };
    if (status) status.textContent = `${succeeded.length} updated; ${failed.length} need attention. ${errors[0]?.error || "Retry the failed items."}`;
    showToast(`${succeeded.length} updated; ${failed.length} failed`, "warn");
  } else {
    organizationUI.failedBulk = null;
    ids.forEach((id) => selectedMemIds.delete(id));
    if (status) status.textContent = `${succeeded.length} memories updated.`;
    showToast(`${succeeded.length} memories updated`, "ok");
  }
  renderOrganizationBulkBar();
  memSelectionContext = RouteState.contextKey(readMemState());
  updateBulkDeleteBtn();
  await loadMemories();
  loadDashboard();
}

async function retryOrganizationBulkAction() {
  const pending = organizationUI.failedBulk;
  if (!pending) return;
  await runOrganizationBulkAction(pending.action, pending.payload, pending.ids);
}

async function moveMemoriesToWorkspace(ids, workspace) {
  const list = (ids || []).filter(Boolean);
  if (!list.length) return;
  const target = workspace || "";
  const label = target ? organizationOptionLabel(target) : "Unassigned";
  const status = $("#mem-org-bulk-status");
  if (status) status.textContent = `Moving ${list.length} ${list.length === 1 ? "memory" : "memories"} to ${label}…`;
  const result = list.length === 1
    ? await api(`/api/memories/${encodeURIComponent(list[0])}`, {
        method: "PATCH",
        body: target ? { workspace: target } : { workspace: "__unassigned__" },
      })
    : await api("/api/memories/bulk-edit", {
        method: "POST",
        body: target ? { ids: list, workspace: target } : { ids: list, unassign_workspace: true },
      });
  if (!result.ok) {
    if (status) status.textContent = result.error || "Move failed.";
    showToast(result.error || "Move failed", "err");
    return;
  }
  const data = result.data || {};
  const errors = Array.isArray(data.errors) ? data.errors : [];
  const moved = list.length - errors.length;
  list.forEach((id) => selectedMemIds.delete(id));
  updateBulkDeleteBtn();
  renderOrganizationBulkBar();
  if (errors.length) {
    if (status) status.textContent = `${moved} moved; ${errors.length} failed. ${errors[0]?.error || ""}`;
    showToast(`${moved} moved; ${errors.length} failed`, "warn");
  } else {
    if (status) status.textContent = `${moved} ${moved === 1 ? "memory" : "memories"} moved to ${label}.`;
    showToast(`Moved to ${label}`, "ok");
  }
  await loadMemories();
  loadDashboard();
  await loadOrganizationUI();
}

function openOrganizationViewDeleteDialog(view) {
  const content = document.createElement("p");
  content.textContent = `Delete “${view.name || "Saved view"}”? This removes the saved view, not its memories.`;
  organizationDialogOpen("Delete saved view", content, "Delete view", async () => {
    const result = await api(`/api/views/${encodeURIComponent(view.id)}`, { method: "DELETE" });
    if (!result.ok) { setOrganizationDialogStatus(result.error || "Could not delete saved view.", "error"); return; }
    $("#mem-org-dialog").close();
    await loadOrganizationUI();
  });
}

function openOrganizationViewDialog(view = null) {
  const content = document.createElement("div");
  content.append(
    organizationInput("org-view-name", "View name", view?.name || ""),
    organizationSelect("org-view-visibility", "Visibility", [["private", "Private to me"], ["workspace", "Shared with workspace"]], view?.visibility || "private")
  );
  if (view) $("#org-view-visibility")?.setAttribute("disabled", "disabled");
  const note = document.createElement("p");
  note.className = "muted small";
  note.textContent = "The current filters are saved with this view.";
  content.appendChild(note);
  organizationDialogOpen(view ? "Edit saved view" : "Save current view", content, view ? "Save changes" : "Save view", async () => {
    const name = $("#org-view-name").value.trim();
    const visibility = $("#org-view-visibility").value;
    const workspace = readMemState().workspace;
    const body = { name, visibility, filters: { ...readMemState(), view: "" } };
    if (visibility === "workspace") {
      if (!organizationCanManage("workspace:manage")) { setOrganizationDialogStatus("Workspace management permission is required to share a view.", "error"); return; }
      if (!workspace || workspace === "__unassigned__") { setOrganizationDialogStatus("Choose an active workspace before sharing this view.", "error"); return; }
      body.workspace = view?.workspace_slug || workspace;
    }
    const result = await api(view ? `/api/views/${encodeURIComponent(view.id)}` : "/api/views", {
      method: view ? "PATCH" : "POST", body,
    });
    if (!result.ok) { setOrganizationDialogStatus(result.error || "Saved view could not be saved.", "error"); return; }
    $("#mem-org-dialog").close();
    await loadOrganizationUI();
  });
}

// ── Memories tab ─────────────────────────────────────────────────────────
function populateMemoryFilters() {
  const fill = (sel, values, defaultVal, keep = false) => {
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = "";
    const all = document.createElement("option");
    all.value = "all";
    all.textContent = "all";
    sel.appendChild(all);
    values.forEach((v) => {
      const o = document.createElement("option");
      o.value = v;
      o.textContent = v;
      sel.appendChild(o);
    });
    sel.value = defaultVal || "all";
    // Keep a route-applied filter if the schema still offers it.
    if (keep && prev && Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
  };
  fill($("#mem-type"), SCHEMA.types, "all", true);
  fill($("#mem-scope"), SCHEMA.scopes, "all", true);
  fill($("#store-type"), SCHEMA.types, "note");
  fill($("#store-scope"), SCHEMA.scopes, SCHEMA.defaults.default_scope || "global");
}

function syncMemStatusSeg() {
  const val = (($("#mem-status-filter") || {}).value || "active");
  $$("#mem-status-seg [data-status]").forEach((btn) => {
    btn.classList.toggle("is-on", btn.dataset.status === val);
  });
}

function updateFilterChips() {
  const host = $("#mem-filter-chips");
  if (!host) return;
  const query = ($("#mem-query") || {}).value || "";
  const type = ($("#mem-type") || {}).value || "all";
  const scope = ($("#mem-scope") || {}).value || "all";
  const chips = [];
  if (query.trim()) chips.push({ key: "q", label: `q: ${query.trim()}` });
  if (type && type !== "all") chips.push({ key: "type", label: `type: ${type}` });
  if (scope && scope !== "all") chips.push({ key: "scope", label: `scope: ${scope}` });
  // Route-only filters (from a bookmarked URL) stay visible and clearable.
  if (memRouteOnly.workspace) chips.push({ key: "workspace", label: `workspace: ${memRouteOnly.workspace}` });
  if (memRouteOnly.tags.length) {
    const joiner = memRouteOnly.tag_match === "all" ? " + " : " | ";
    chips.push({ key: "tags", label: `tags: ${memRouteOnly.tags.join(joiner)}` });
  }
  host.innerHTML = "";
  chips.forEach((c) => {
    const el = document.createElement("span");
    el.className = "filter-chip";
    el.innerHTML = `${escapeHtml(c.label)} <button type="button" aria-label="Clear ${escapeHtml(c.key)}">×</button>`;
    el.querySelector("button").addEventListener("click", () => {
      if (c.key === "q") $("#mem-query").value = "";
      if (c.key === "type") $("#mem-type").value = "all";
      if (c.key === "scope") $("#mem-scope").value = "all";
      if (c.key === "workspace") memRouteOnly.workspace = "";
      if (c.key === "tags") { memRouteOnly.tags = []; memRouteOnly.tag_match = "any"; }
      memPage = 1;
      loadMemories();
    });
    host.appendChild(el);
  });
}

function updatePager() {
  const info = $("#mem-page-info");
  const first = $("#mem-page-first");
  const prev = $("#mem-page-prev");
  const next = $("#mem-page-next");
  const last = $("#mem-page-last");
  const start = memTotal === 0 ? 0 : (memPage - 1) * memPageSize + 1;
  const end = Math.min(memPage * memPageSize, memTotal);
  if (info) {
    info.textContent =
      memTotal === 0
        ? "No results"
        : `Page ${memPage} of ${memTotalPages} · ${start}–${end} of ${memTotal}`;
  }
  const atStart = memPage <= 1;
  const atEnd = memPage >= memTotalPages || memTotal === 0;
  if (first) first.disabled = atStart;
  if (prev) prev.disabled = atStart;
  if (next) next.disabled = atEnd;
  if (last) last.disabled = atEnd;
}

function goMemPage(page) {
  const p = Math.max(1, Math.min(memTotalPages || 1, page));
  if (p === memPage && memoryRowsCache.length) {
    // still reload if empty cache
  }
  memPage = p;
  loadMemories();
}

async function loadMemories(opts = {}) {
  if (currentTab !== "memories") return;
  if (memPage < 1) memPage = 1;
  const state = readMemState();
  memPageSize = state.page_size;
  if (organizationUI.enabled && organizationUI.loaded) {
    organizationUI.workspace = state.workspace;
    renderOrganizationLibrary();
  }
  // Bulk selection is only valid for one result context. Any change of
  // workspace / filters / saved view / page (incl. back/forward) drops it;
  // a plain refresh or opening a memory keeps it.
  const ctx = RouteState.contextKey(state);
  if (memSelectionContext !== null && ctx !== memSelectionContext) {
    if (selectedMemIds.size) selectedMemIds.clear();
    organizationUI.failedBulk = null;
    updateBulkDeleteBtn();
  }
  memSelectionContext = ctx;
  syncMemRoute({ replace: !!opts.replace });

  $("#mem-progress").classList.remove("hidden");
  $("#mem-refresh").disabled = true;
  setMemStatus("Loading…", "dim");
  updateFilterChips();

  const list = $("#mem-list");
  if (list) {
    list.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>`;
  }

  const params = RouteState.toApiParams(state);
  const { ok, data, error } = await api(`/api/memories?${params}`);
  // A newer request (different context) superseded this one; drop it.
  if (RouteState.contextKey(readMemState()) !== ctx) return;
  $("#mem-progress").classList.add("hidden");
  $("#mem-refresh").disabled = false;

  if (!ok) {
    setMemStatus(error, "err");
    if (list) {
      list.innerHTML = `<div class="empty-state"><div class="empty-state-title">Could not load</div>
        <div class="empty-state-desc">${escapeHtml(error)}</div></div>`;
    }
    updatePager();
    return;
  }
  memoryRowsCache = data.rows || [];
  memTotal = data.total != null ? data.total : memoryRowsCache.length;
  const orgCount = $("#org-context-count");
  if (orgCount) orgCount.textContent = `${Number(memTotal).toLocaleString()} memories`;
  memPage = data.page || memPage;
  memPageSize = data.page_size || memPageSize;
  memTotalPages = data.total_pages || Math.max(1, Math.ceil(memTotal / memPageSize) || 1);

  // If filters shrank the result set past current page, jump back.
  if (memPage > memTotalPages && memTotalPages >= 1) {
    memPage = memTotalPages;
    if (memTotal > 0) {
      loadMemories({ ...opts, replace: true });
      return;
    }
  }
  if (memPage !== state.page) syncMemRoute({ replace: true });

  renderMemoryRows(memoryRowsCache);
  updatePager();
  const shown = memoryRowsCache.length;
  const chip = $("#mem-count-chip");
  if (chip) {
    chip.hidden = false;
    chip.textContent =
      memTotal === 0
        ? "0"
        : `${Number(memTotal).toLocaleString()} · page ${memPage}/${memTotalPages}`;
  }
  setMemStatus(
    memTotal === 0
      ? "No memories."
      : `Showing ${shown} of ${memTotal} · page ${memPage}/${memTotalPages}`,
    "info"
  );
  if (memoriesView === "graph") loadGraphPane();
}

function renderMemoryRows(rows) {
  const list = $("#mem-list");
  if (!list) return;
  list.innerHTML = "";
  if (!rows.length) {
    const q = (($("#mem-query") || {}).value || "").trim();
    const type = (($("#mem-type") || {}).value || "all");
    const scope = (($("#mem-scope") || {}).value || "all");
    const hasFilters = !!q || (type && type !== "all") || (scope && scope !== "all") ||
      !!memRouteOnly.workspace || memRouteOnly.tags.length > 0;
    list.innerHTML = `<div class="empty-state"><div class="empty-state-title">No memories found</div>
      <div class="empty-state-desc">${hasFilters ? "No results match your current filters." : "Store your first memory to get started."}</div>
      <div class="empty-cta-row">
        ${hasFilters ? `<button type="button" class="btn" id="mem-empty-clear">Clear filters</button>` : ""}
        <button type="button" class="btn btn--accent" id="mem-empty-store">Store memory</button>
      </div></div>`;
    const clear = $("#mem-empty-clear");
    if (clear) {
      clear.addEventListener("click", () => {
        const qEl = $("#mem-query"); if (qEl) qEl.value = "";
        const tEl = $("#mem-type"); if (tEl) tEl.value = "all";
        const sEl = $("#mem-scope"); if (sEl) sEl.value = "all";
        memRouteOnly = { ...memRouteOnly, workspace: "", tags: [], tag_match: "any" };
        memPage = 1;
        loadMemories();
      });
    }
    const b = $("#mem-empty-store");
    if (b) b.addEventListener("click", openStoreModal);
    updateBulkDeleteBtn();
    return;
  }
  rows.forEach((r) => {
    const card = memoryCardEl(r, { selected: r.id === selectedMemoryId });
    // Pointer: anywhere on the row opens it. Keyboard: Enter/Space on the
    // row's own open button (native button activation). Checkbox and menu
    // controls are siblings that never trigger the row.
    card.addEventListener("click", (e) => {
      const t = e.target;
      if (t && t.closest && t.closest(".mem-card-check, .mem-card-menu, .mem-card-menu-btn")) return;
      selectMemory(r.id);
    });
    list.appendChild(card);
  });
  updateBulkDeleteBtn();
}

async function selectMemory(id) {
  selectedMemoryId = id;
  selectedMemoryContent = "";
  selectedMemoryDoc = null;
  if (currentTab === "memories" && !isRouting) {
    syncMemRoute({ replace: false });
  }
  ["mem-delete", "mem-edit", "mem-download", "mem-view-md"].forEach((sid) => {
    const el = $(`#${sid}`);
    if (el) el.disabled = false;
  });

  $$(".mem-list .mem-card, .mem-list .memv-row").forEach((c) => {
    const on = c.dataset.id === id;
    c.classList.toggle("is-selected", on);
    c.classList.toggle("memv-row--on", on);
    const open = c.querySelector(".mem-row-open");
    if (open) {
      if (on) open.setAttribute("aria-current", "true");
      else open.removeAttribute("aria-current");
    }
  });

  const detail = $("#mem-detail");
  detail.classList.add("muted");
  detail.textContent = "Loading content…";
  setMemDetailHeader(null, { loading: true });
  const more = $(".mem-detail-more");
  if (more) more.removeAttribute("open");

  if (isMobilePreview()) openMemoryPreview();

  try {
    const { ok, data, error } = await api(`/api/memories/${encodeURIComponent(id)}`);
    if (!ok) {
      detail.textContent = `Could not load content: ${error}`;
      showToast(error || "Load failed", "err");
      return;
    }
    detail.classList.remove("muted");
    const doc = data.memory || {};
    selectedMemoryDoc = doc;
    selectedMemoryContent = doc.content || "";

    setMemDetailHeader(doc);

    previewMode = "rendered";
    const rawToggle = $("#mem-raw-toggle");
    if (rawToggle) {
      rawToggle.dataset.raw = "false";
      rawToggle.textContent = "Raw";
      rawToggle.classList.remove("memv-link--on");
      rawToggle.disabled = !doc.content;
    }
    const metaBtn = $("#mem-meta-toggle");
    if (metaBtn) {
      metaBtn.classList.toggle("memv-link--on", !metaCollapsed);
    }
    refreshDetailActions();
    renderMemoryDetail();
  } catch (err) {
    detail.textContent = `Could not render preview: ${err.message || err}`;
    showToast(err.message || "Render failed", "err");
    return;
  }
  loadRelated(id);
  if ($("#mem-link-input")) $("#mem-link-input").value = "";
  updateMemLinkAddBtn();
  loadMemoryLinks();
}

function memSidePanelOpen(host, key) {
  const panel = host?.querySelector(`details.mem-side-panel[data-panel="${key}"]`);
  return panel ? panel.open : false;
}

function buildMemSidePanel(title, key, count, bodyHtml, open) {
  const countHtml =
    count != null ? `<span class="mem-side-count muted">${escapeHtml(String(count))}</span>` : "";
  return `<details class="mem-side-panel" data-panel="${escapeHtml(key)}"${open ? " open" : ""}>
    <summary class="mem-related-title mem-side-summary">
      <span class="mem-side-chevron" aria-hidden="true"></span>
      <span class="mem-side-label">${escapeHtml(title)}</span>${countHtml}
    </summary>
    <div class="mem-side-panel-body">${bodyHtml}</div>
  </details>`;
}

async function loadRelated(id) {
  const host = $("#mem-related");
  if (!host) return;
  const doc = selectedMemoryDoc;
  if (!doc) { host.innerHTML = ""; return; }
  const tags = doc.tags || [];
  const scoped = doc.scope && doc.scope !== "global";
  if (!tags.length && !scoped) { host.innerHTML = ""; return; }
  const params = new URLSearchParams();
  if (tags.length) params.set("q", tags.slice(0, 2).join(" "));
  if (scoped) params.set("scope", doc.scope);
  params.set("limit", "6");
  const { ok, data } = await api(`/api/memories?${params}`);
  if (!ok) { host.innerHTML = ""; return; }
  const rows = (data.rows || []).filter((r) => r.id !== id).slice(0, 5);
  if (!rows.length) { host.innerHTML = ""; return; }
  const open = memSidePanelOpen(host, "related");
  const body = rows
    .map(
      (r) =>
        `<button type="button" class="mem-related-item" data-id="${escapeHtml(r.id)}" title="${escapeHtml(r.title || r.snippet || "")}">${escapeHtml(r.title || r.snippet || "(untitled)")}</button>`
    )
    .join("");
  host.innerHTML = buildMemSidePanel("Related", "related", rows.length, body, open);
  host.querySelectorAll(".mem-related-item").forEach((btn) => {
    btn.addEventListener("click", () => selectMemory(btn.dataset.id));
  });
}

function renderMemoryDetail() {
  const detail = $("#mem-detail");
  if (!detail) return;
  const doc = selectedMemoryDoc || {};
  const metaKeys = Object.entries(doc).filter(
    ([k, v]) => k !== "content" && v != null && v !== ""
  );
  let html = `<div class="md-meta-grid-wrap${metaCollapsed ? " collapsed" : ""}">` +
    `<div class="md-meta-grid">${metaKeys
      .map(
        ([k, v]) =>
          `<span class="k">${escapeHtml(k)}</span><span>${escapeHtml(formatVal(v))}</span>`
      )
      .join("")}</div></div>`;
  const metaBtn = $("#mem-meta-toggle");
  if (metaBtn) {
    metaBtn.setAttribute("aria-expanded", metaCollapsed ? "false" : "true");
    metaBtn.classList.toggle("memv-link--on", !metaCollapsed);
  }
  if (previewMode === "raw") {
    html += `<pre class="md-raw">${escapeHtml(doc.content || "")}</pre>`;
  } else if (doc.content) {
    html += renderMarkdown(doc.content);
  } else {
    html += `<p class="status-warn">(no content in R2)</p>`;
  }
  detail.innerHTML = html;
}

function toggleMemRaw() {
  const btn = $("#mem-raw-toggle");
  const detail = $("#mem-detail");
  if (!btn || !detail || !selectedMemoryDoc) return;
  previewMode = previewMode === "raw" ? "rendered" : "raw";
  btn.dataset.raw = previewMode === "raw" ? "true" : "false";
  btn.textContent = previewMode === "raw" ? "Rendered" : "Raw";
  btn.classList.toggle("memv-link--on", previewMode === "raw");
  renderMemoryDetail();
}

function setMemStatus(text, kind = "info") {
  const el = $("#mem-status");
  if (!el) return;
  el.textContent = text;
  el.className = `mem-status status-${kind}`;
}

async function onDeleteMemory() {
  if (!selectedMemoryId) return;
  const id = selectedMemoryId;
  // Capture the full memory so we can restore it on undo.
  const capRes = await api(`/api/memories/${encodeURIComponent(id)}`);
  const cap = capRes.ok ? (capRes.data.memory || {}) : null;
  setMemStatus("Deleting…", "dim");
  const { ok, error } = await api(`/api/memories/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!ok) {
    setMemStatus(error, "err");
    showToast(error || "Delete failed", "err");
    return;
  }
  setMemStatus(`Deleted ${id}.`, "ok");
  selectedMemoryId = null;
  selectedMemoryContent = "";
  $("#mem-delete").disabled = true;
  $("#mem-detail").textContent = "Select a memory to preview.";
  $("#mem-detail").classList.add("muted");
  setMemDetailHeader(null);
  closeMemoryPreview();
  loadMemories();
  loadDashboard();
  if (cap && cap.id) {
    showUndoToast("Memory deleted", () => restoreMemory(cap));
  } else {
    showToast("Memory deleted", "ok");
  }
}

async function restoreMemory(cap) {
  const body = {
    content: cap.content || "",
    title: cap.title || null,
    type: cap.type || "note",
    scope: cap.scope || "global",
    tags: cap.tags || [],
    agent: cap.agent || null,
    project: cap.project || null,
    memory_id: cap.id,
  };
  const { ok, error } = await api("/api/memories", { method: "POST", body });
  if (!ok) {
    showToast("Undo failed: " + (error || ""), "err");
    return;
  }
  showToast("Memory restored", "ok");
  loadMemories();
  loadDashboard();
}

function showUndoToast(message, onUndo) {
  const root = $("#toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = "toast toast--info toast--undo";
  el.setAttribute("role", "status");
  const text = document.createElement("span");
  text.textContent = message;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "toast-undo";
  btn.textContent = "Undo";
  btn.addEventListener("click", async () => {
    clearTimeout(t);
    el.remove();
    await onUndo();
  });
  el.append(text, btn);
  root.appendChild(el);
  const t = setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.2s";
    setTimeout(() => el.remove(), 200);
  }, 10000);
}

async function onCopyMemId() {
  if (!selectedMemoryId) return;
  const ok = await copyText(selectedMemoryId);
  setMemStatus(ok ? `Copied id ${selectedMemoryId}.` : "Could not copy.", ok ? "ok" : "err");
  showToast(ok ? "ID copied" : "Copy failed", ok ? "ok" : "err");
}

async function onCopyMemContent() {
  const text = selectedMemoryContent || ($("#mem-detail") || {}).innerText || "";
  if (!text.trim()) return;
  const ok = await copyText(text);
  setMemStatus(ok ? "Copied content to clipboard." : "Could not copy.", ok ? "ok" : "err");
  showToast(ok ? "Content copied" : "Copy failed", ok ? "ok" : "err");
}

// ── Store / Edit Memory modal ────────────────────────────────────────────
function openStoreModal(editDoc) {
  $("#store-error").classList.add("hidden");
  $("#store-form").reset();
  storeDirty = false;
  if ($("#store-edit-id")) $("#store-edit-id").value = "";
  const typeSel = $("#store-type");
  const scopeSel = $("#store-scope");
  if (typeSel && SCHEMA.types.includes("note")) typeSel.value = "note";
  if (scopeSel) scopeSel.value = SCHEMA.defaults.default_scope || "global";
  const orgStoreSelect = $("#store-org-workspace");
  if (orgStoreSelect && organizationUI.enabled) {
    orgStoreSelect.value = organizationUI.workspace && organizationUI.workspace !== "__unassigned__" ? organizationUI.workspace : "";
  }
  $("#store-modal-title").textContent = "Store New Memory";
  $("#store-submit").textContent = "Store";
  if ($("#store-preview")) {
    $("#store-preview").innerHTML = `<span class="muted">Start typing…</span>`;
  }
  if (editDoc && typeof editDoc === "object" && editDoc.id) {
    if ($("#store-edit-id")) $("#store-edit-id").value = editDoc.id || "";
    $("#store-title").value = editDoc.title || "";
    if (typeSel) typeSel.value = editDoc.type || "note";
    if (scopeSel) scopeSel.value = editDoc.scope || "global";
    if (orgStoreSelect) orgStoreSelect.value = editDoc.workspace_slug || editDoc.project || "";
    $("#store-tags").value = (editDoc.tags || []).join(", ");
    if ($("#store-agent")) $("#store-agent").value = editDoc.agent || "";
    $("#store-content").value = editDoc.content || "";
    $("#store-modal-title").textContent = "Edit Memory";
    $("#store-submit").textContent = "Save changes";
    updateStorePreview();
  }
  $("#store-modal").classList.remove("hidden");
  $("#store-title").focus();
}

function closeStoreModal() {
  if (storeDirty && !confirm("Discard unsaved changes?")) return;
  $("#store-modal").classList.add("hidden");
  if ($("#store-edit-id")) $("#store-edit-id").value = "";
  storeDirty = false;
}

function updateStorePreview() {
  const raw = ($("#store-content") || {}).value || "";
  const box = $("#store-preview");
  if (!box) return;
  if (!raw.trim()) {
    box.innerHTML = `<span class="muted">Start typing…</span>`;
    return;
  }
  box.innerHTML = renderMarkdown(raw);
}

async function onStoreSubmit(e) {
  e.preventDefault();
  const err = $("#store-error");
  err.classList.add("hidden");
  const content = $("#store-content").value.trim();
  if (!content) {
    err.textContent = "Content is required.";
    err.classList.remove("hidden");
    return;
  }
  const tags = $("#store-tags").value.split(",").map((s) => s.trim()).filter(Boolean);
  const editId = (($("#store-edit-id") || {}).value || "").trim();
  const body = {
    content,
    title: $("#store-title").value.trim() || null,
    type: $("#store-type").value,
    scope: $("#store-scope").value,
    agent: (($("#store-agent") || {}).value || "").trim() || null,
    tags,
  };
  const orgWorkspace = $("#store-org-workspace")?.value || "";
  if (organizationUI.enabled && orgWorkspace && orgWorkspace !== "__unassigned__") body.workspace = orgWorkspace;
  const submit = $("#store-submit");
  submit.disabled = true;
  const { ok, data, error } = editId
    ? await api(`/api/memories/${encodeURIComponent(editId)}`, { method: "PATCH", body })
    : await api("/api/memories", { method: "POST", body });
  submit.disabled = false;
  if (!ok) {
    mapStoreError(error);
    return;
  }
  storeDirty = false;
  closeStoreModal();
  setMemStatus(editId ? `Updated ${editId}.` : `Stored memory ${(data.memory || {}).id || ""}.`, "ok");
  showToast(editId ? "Memory updated" : "Memory stored", "ok");
  activateTab("memories");
  loadDashboard();
  loadMemories();
  if (editId) selectMemory(editId);
}

function mapStoreError(error) {
  const err = $("#store-error");
  if (!err) return;
  err.textContent = error || "Save failed.";
  err.classList.remove("hidden");
  // Highlight the offending field for known store-validation errors.
  const fieldMap = [
    { re: /invalid type/i, sel: "#store-type" },
    { re: /invalid scope/i, sel: "#store-scope" },
    { re: /already exists|invalid memory id|memory_id/i, sel: "#store-title" },
    { re: /content (is )?required|content cannot be empty/i, sel: "#store-content" },
  ];
  for (const f of fieldMap) {
    if (f.re.test(String(error || ""))) {
      const el = $(f.sel);
      if (el) {
        el.focus();
        el.classList.add("field-error");
        setTimeout(() => el.classList.remove("field-error"), 2000);
      }
      break;
    }
  }
}

async function onEditMemory() {
  if (!selectedMemoryId) return;
  let doc = selectedMemoryDoc;
  if (!doc || doc.content == null) {
    const res = await api(`/api/memories/${encodeURIComponent(selectedMemoryId)}`);
    if (!res.ok) {
      showToast(res.error || "Load failed", "err");
      return;
    }
    doc = res.data.memory;
    selectedMemoryDoc = doc;
    selectedMemoryContent = doc.content || "";
  }
  startInlineEdit();
}

function startInlineEdit() {
  const wrap = $("#mem-inline-edit-wrap");
  const ta = $("#mem-inline-textarea");
  const scroll = $("#mem-detail-scroll");
  const toolbar = $(".mem-detail-toolbar");
  if (!wrap || !ta || !selectedMemoryDoc) return;
  ta.value = selectedMemoryDoc.content || "";
  wrap.classList.remove("hidden");
  if (scroll) scroll.classList.add("hidden");
  if (toolbar) toolbar.classList.add("hidden");
  ["mem-copy-id", "mem-copy-content", "mem-raw-toggle", "mem-view-md", "mem-download", "mem-delete"].forEach((id) => {
    const el = $(`#${id}`);
    if (el) el.disabled = true;
  });
  ta.focus();
}

function cancelInlineEdit() {
  const wrap = $("#mem-inline-edit-wrap");
  const scroll = $("#mem-detail-scroll");
  const toolbar = $(".mem-detail-toolbar");
  if (wrap) wrap.classList.add("hidden");
  if (scroll) scroll.classList.remove("hidden");
  if (toolbar) toolbar.classList.remove("hidden");
  refreshDetailActions();
}

async function saveInlineEdit() {
  if (!selectedMemoryId) return;
  const ta = $("#mem-inline-textarea");
  const content = ta ? ta.value.trim() : "";
  if (!content) { showToast("Content cannot be empty", "err"); return; }
  const doc = selectedMemoryDoc || {};
  const body = {
    content,
    title: doc.title || null,
    type: doc.type || "note",
    scope: doc.scope || "global",
    tags: doc.tags || [],
    agent: doc.agent || null,
  };
  const { ok, error } = await api(`/api/memories/${encodeURIComponent(selectedMemoryId)}`, { method: "PATCH", body });
  if (!ok) { showToast(error || "Save failed", "err"); return; }
  selectedMemoryContent = content;
  if (selectedMemoryDoc) selectedMemoryDoc.content = content;
  cancelInlineEdit();
  renderMemoryDetail();
  showToast("Memory updated", "ok");
  loadMemories();
  loadDashboard();
}

function refreshDetailActions() {
  const has = !!selectedMemoryDoc;
  ["mem-copy-id", "mem-copy-content"].forEach((id) => {
    const el = $(`#${id}`);
    if (el) el.disabled = !has;
  });
  ["mem-raw-toggle", "mem-view-md", "mem-download"].forEach((id) => {
    const el = $(`#${id}`);
    if (el) el.disabled = !(has && selectedMemoryDoc.content);
  });
  const del = $("#mem-delete");
  if (del) del.disabled = !has;
  const arch = $("#mem-archive");
  if (arch) {
    arch.disabled = !has;
    arch.textContent = has && selectedMemoryDoc.archived_at ? "Restore" : "Archive";
  }
  const hist = $("#mem-history");
  if (hist) hist.disabled = !has;
}

async function onToggleArchiveMemory() {
  if (!selectedMemoryId) return;
  const id = selectedMemoryId;
  const archived = !!(selectedMemoryDoc && selectedMemoryDoc.archived_at);
  const action = archived ? "unarchive" : "archive";
  setMemStatus(archived ? "Restoring…" : "Archiving…", "dim");
  const { ok, error } = await api(
    `/api/memories/${encodeURIComponent(id)}/${action}`,
    { method: "POST" }
  );
  if (!ok) {
    setMemStatus(error, "err");
    showToast(error || "Action failed", "err");
    return;
  }
  setMemStatus(archived ? `Restored ${id}.` : `Archived ${id}.`, "ok");
  showToast(archived ? "Restored" : "Archived", "ok");
  await selectMemory(id); // refresh detail so the button flips Archive ⇄ Restore
  loadMemories();
  loadDashboard();
}

async function onDownloadMemory() {
  if (!selectedMemoryId) return;
  const { ok, data, error } = await api(
    `/api/memories/${encodeURIComponent(selectedMemoryId)}/download`
  );
  if (!ok) {
    showToast(error || "Download failed", "err");
    return;
  }
  downloadMarkdown(selectedMemoryId, data.markdown || "");
  showToast("Download started", "ok");
}

function downloadMarkdown(id, md) {
  const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${id}.md`;
  a.click();
  URL.revokeObjectURL(a.href);
}

async function openMemoryMarkdown() {
  if (!selectedMemoryId) return;
  const modal = $("#mem-md-modal");
  const body = $("#mem-md-body");
  const title = $("#mem-md-title");
  if (!modal || !body) return;
  if (title) title.textContent = `${selectedMemoryId}.md`;
  body.textContent = "Loading…";
  modal.classList.remove("hidden");
  const { ok, data, error } = await api(
    `/api/memories/${encodeURIComponent(selectedMemoryId)}/download`
  );
  body.textContent = ok ? (data.markdown || "") : (error || "Could not load the markdown file.");
  body.focus();
}

async function onBulkDelete() {
  const ids = Array.from(selectedMemIds);
  if (!ids.length) return;
  if (!confirm(`Delete ${ids.length} memories from MongoDB and R2?`)) return;
  const { ok, data, error } = await api("/api/memories/bulk-delete", {
    method: "POST",
    body: { ids },
  });
  if (!ok) {
    showToast(error || "Bulk delete failed", "err");
    return;
  }
  selectedMemIds.clear();
  showToast(`Deleted ${data.count || 0}`, "ok");
  loadMemories();
  loadDashboard();
}

// ── Tag management ───────────────────────────────────────────────────────
function setTagsStatus(text, kind = "muted") {
  const el = $("#tags-status");
  if (el) {
    el.textContent = text;
    el.className = `mem-status ${kind}`;
  }
}

async function loadTagsList() {
  const host = $("#tags-list");
  if (!host) return;
  host.innerHTML = `<p class="muted small">Loading…</p>`;
  const { ok, data, error } = await api("/api/tags");
  if (!ok) {
    host.innerHTML = `<p class="status-err small">✗ ${escapeHtml(error || "Failed")}</p>`;
    return;
  }
  const tags = data.tags || [];
  if (!tags.length) {
    host.innerHTML = `<p class="muted small">No tags yet.</p>`;
    return;
  }
  host.innerHTML = "";
  tags.forEach((t) => {
    const row = document.createElement("div");
    row.className = "tags-manage-row";
    row.innerHTML =
      `<span class="tag-pill">#${escapeHtml(t.tag)} <span class="muted">${t.count}</span></span>` +
      `<span class="tags-manage-actions"></span>`;
    const actions = row.querySelector(".tags-manage-actions");
    const ren = document.createElement("button");
    ren.type = "button";
    ren.className = "btn btn--ghost btn--xs";
    ren.textContent = "Rename";
    ren.addEventListener("click", () => onRenameTag(t.tag));
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn btn--danger btn--xs";
    del.textContent = "Delete";
    del.addEventListener("click", () => onDeleteTag(t.tag));
    actions.appendChild(ren);
    actions.appendChild(del);
    host.appendChild(row);
  });
}

function openTagsModal() {
  $("#tags-modal")?.classList.remove("hidden");
  setTagsStatus("");
  loadTagsList();
}

async function onRenameTag(tag) {
  const to = prompt(`Rename tag “${tag}” to:`, tag);
  if (to === null) return;
  const next = to.trim();
  if (!next || next === tag) return;
  setTagsStatus("Renaming…", "muted");
  const { ok, data, error } = await api("/api/tags/rename", {
    method: "POST",
    body: { from_tag: tag, to_tag: next },
  });
  if (!ok) {
    setTagsStatus(`✗ ${error}`, "status-err");
    return;
  }
  setTagsStatus(`Renamed in ${data.count} memor${data.count === 1 ? "y" : "ies"}.`, "status-ok");
  showToast(`Renamed tag → ${next}`, "ok");
  loadTagsList();
  loadMemories();
}

async function onDeleteTag(tag) {
  if (!confirm(`Remove tag “${tag}” from all memories?`)) return;
  setTagsStatus("Deleting…", "muted");
  const { ok, data, error } = await api("/api/tags/delete", {
    method: "POST",
    body: { tag },
  });
  if (!ok) {
    setTagsStatus(`✗ ${error}`, "status-err");
    return;
  }
  setTagsStatus(`Removed from ${data.count} memor${data.count === 1 ? "y" : "ies"}.`, "status-ok");
  showToast(`Deleted tag #${tag}`, "ok");
  loadTagsList();
  loadMemories();
}

// ── Duplicates / merge ───────────────────────────────────────────────────
async function openDuplicatesModal() {
  $("#dupes-modal")?.classList.remove("hidden");
  const list = $("#dupes-list");
  const status = $("#dupes-status");
  if (list) list.innerHTML = '<p class="muted small">Scanning…</p>';
  if (status) status.textContent = "";
  const { ok, data, error } = await api("/api/memories/duplicates");
  if (!ok) {
    if (list) list.innerHTML = `<p class="muted small">${error || "Scan failed"}</p>`;
    return;
  }
  const groups = data.groups || [];
  if (!list) return;
  if (!groups.length) {
    list.innerHTML =
      '<p class="muted small">No duplicates found. Semantic search must be configured and memories embedded (Configure → Semantic search, then backfill).</p>';
    return;
  }
  list.innerHTML = groups
    .map((g, i) => {
      const keep = g.ids[0];
      const rest = g.ids.slice(1);
      const rows = g.ids
        .map(
          (id, j) =>
            `<li>${g.titles[j] || "(untitled)"} <span class="muted small">${id}</span>${j === 0 ? ' <span class="muted small">(keep)</span>' : ""}</li>`
        )
        .join("");
      return `<div class="dupe-group" style="margin-bottom:12px;">
        <div class="muted small">Group ${i + 1} · ${g.ids.length} memories</div>
        <ul style="margin:6px 0;">${rows}</ul>
        <button type="button" class="btn btn--sm" data-keep="${keep}" data-merge="${rest.join(",")}">Merge ${rest.length} into first</button>
      </div>`;
    })
    .join("");
  list.querySelectorAll("[data-keep]").forEach((btn) =>
    btn.addEventListener("click", () => onMergeDuplicates(btn))
  );
}

async function onMergeDuplicates(btn) {
  const keep = btn.dataset.keep;
  const merge = (btn.dataset.merge || "").split(",").filter(Boolean);
  if (!keep || !merge.length) return;
  if (!confirm(`Archive ${merge.length} duplicate(s) and merge their tags/links into ${keep}?`)) return;
  btn.disabled = true;
  const { ok, data, error } = await api("/api/memories/merge", {
    method: "POST",
    body: { keep_id: keep, merge_ids: merge },
  });
  if (!ok) {
    showToast(error || "Merge failed", "err");
    btn.disabled = false;
    return;
  }
  showToast(`Merged ${data.count} into ${keep}`, "ok");
  btn.closest(".dupe-group")?.remove();
  setDupesStatus(`Merged ${data.count} into ${keep}.`, "status-ok");
  loadMemories();
  loadDashboard();
}

function setDupesStatus(text, cls = "muted") {
  const el = $("#dupes-status");
  if (!el) return;
  el.className = `mem-status ${cls}`;
  el.textContent = text || "";
}

// ── Organization UI (Phase 8) ────────────────────────────────────────────
function orgWorkspaceQuery() {
  return (memRouteOnly.workspace || "").trim();
}

function orgCan(scope) {
  if (AUTH.kind === "admin" || AUTH.role === "admin") return true;
  return !!(ORG.caps && ORG.caps[scope]);
}

function orgPrincipalKey() {
  return `${AUTH.kind || "anon"}:${AUTH.username || "local"}`;
}

function applyOrganizationFlags(data) {
  ORG.api = !!(data && data.organization_api);
  ORG.ui = !!(data && data.organization_ui && data.organization_api);
  ORG.caps = (data && data.capabilities) || {};
  document.body.classList.toggle("org-ui-on", ORG.ui);
  $$(".org-ui").forEach((el) => {
    if (el.id === "org-bulk-bar" || el.id === "org-dialog") return;
    el.hidden = !ORG.ui;
  });
}

async function applyMeFlags() {
  const { ok, data } = await api("/api/me");
  if (ok && data) {
    AUTH.capabilities = data.capabilities || AUTH.capabilities;
    AUTH.kind = data.kind || AUTH.kind;
    applyOrganizationFlags(data);
  }
}

function orgDotClass(i) {
  const key = ORG_DOTS[i % ORG_DOTS.length];
  return key ? `org-color-dot org-color-dot--${key}` : "org-color-dot";
}

function fillOrgWorkspaceSelects() {
  const spaces = ORG.bootstrap.workspaces || [];
  const current = memRouteOnly.workspace || "";
  $$(".org-workspace-select").forEach((sel) => {
    const keepEmpty = sel.id === "store-workspace" || sel.id === "bulk-workspace";
    const first = keepEmpty
      ? (sel.id === "bulk-workspace" ? "Keep unchanged" : "Unassigned")
      : "All workspaces";
    const opts = [`<option value="">${first}</option>`];
    if (sel.id !== "store-workspace" && sel.id !== "bulk-workspace") {
      opts.push(`<option value="__unassigned__">Unassigned</option>`);
    }
    spaces.forEach((ws) => {
      opts.push(`<option value="${escapeHtml(ws.slug)}">${escapeHtml(ws.name || ws.slug)}</option>`);
    });
    sel.innerHTML = opts.join("");
    const want = sel.id === "store-workspace" || sel.id === "bulk-workspace" ? "" : current;
    setSelectValue(sel, want, "");
  });
}

function syncOrgWorkspaceControls() {
  const current = memRouteOnly.workspace || "";
  $$("#org-current-workspace, #org-dashboard-workspace, #org-graph-workspace").forEach((sel) => {
    if (sel) setSelectValue(sel, current, "");
  });
  $$("#org-nav-locations .org-nav-item, #org-nav-workspaces .org-nav-item").forEach((btn) => {
    const active = (btn.dataset.workspace || "") === current;
    btn.classList.toggle("is-active", active);
    btn.classList.toggle("is-current", active && current && current !== "__unassigned__");
    if (active) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  });
}

function syncOrgTagMatch() {
  const mode = memRouteOnly.tag_match === "all" ? "all" : "any";
  $$("[data-tag-match]").forEach((btn) => {
    const on = btn.dataset.tagMatch === mode;
    btn.classList.toggle("is-selected", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function renderOrgLibrary() {
  if (!ORG.ui) return;
  const boot = ORG.bootstrap;
  const loc = $("#org-nav-locations");
  if (loc) {
    loc.innerHTML =
      `<button type="button" class="org-nav-item" data-workspace=""><span aria-hidden="true">▦</span> All memories <span class="org-nav-count">${Number(boot.all_count || 0).toLocaleString()}</span></button>` +
      `<button type="button" class="org-nav-item" data-workspace="__unassigned__"><span aria-hidden="true">○</span> Unassigned <span class="org-nav-count">${Number(boot.unassigned_count || 0).toLocaleString()}</span></button>`;
  }
  const nav = $("#org-nav-workspaces");
  if (nav) {
    nav.innerHTML = (boot.workspaces || []).map((ws, i) =>
      `<button type="button" class="org-nav-item" data-workspace="${escapeHtml(ws.slug)}"><span class="${orgDotClass(i)}"></span> ${escapeHtml(ws.name || ws.slug)} <span class="org-nav-count">${Number(ws.count || 0).toLocaleString()}</span></button>`
    ).join("") || `<p class="muted small">No workspaces yet</p>`;
  }
  const views = $("#org-nav-views");
  if (views) {
    views.innerHTML = (boot.views || []).map((v) =>
      `<button type="button" class="org-nav-item" data-view-id="${escapeHtml(v.id)}"><span aria-hidden="true">◷</span> ${escapeHtml(v.name || v.id)}</button>`
    ).join("") || `<p class="muted small">No saved views</p>`;
  }
  const pins = $("#org-pinned-tags");
  if (pins) {
    const pinned = [];
    (boot.workspaces || []).forEach((ws) => (ws.pinned_tags || []).forEach((t) => {
      if (!pinned.includes(t)) pinned.push(t);
    }));
    pins.innerHTML = pinned.map((t) =>
      `<button type="button" class="org-tag" data-org-tag="${escapeHtml(t)}">${escapeHtml(t)}</button>`
    ).join("");
  }
  const canWs = orgCan("workspace:manage");
  ["#org-workspace-create", "#org-workspace-manage", "#org-view-create"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.disabled = id === "#org-view-create" ? false : !canWs;
    if (id !== "#org-view-create") el.title = canWs ? "" : "You can view this workspace but cannot manage it";
  });
  fillOrgWorkspaceSelects();
  syncOrgWorkspaceControls();
  syncOrgTagMatch();
  updateOrgPreviewCopy();
}

function updateOrgPreviewCopy() {
  const tok = $("#tok-org-preview");
  if (tok) {
    const access = ($("#tok-workspace-access") || {}).value || "all";
    const manage = $$(".tok-scope-check").filter((c) => c.checked && (c.value === "workspace:manage" || c.value === "tag:manage")).map((c) => c.value);
    tok.textContent = `Effective: ${access} workspaces${manage.length ? ", " + manage.join(" + ") : ", no management scopes"}.`;
  }
  const user = $("#user-create-org-preview");
  if (user) {
    const access = ($("#user-create-workspace-access") || {}).value || "all";
    const bits = [];
    if ($("#user-create-workspace-manage")?.checked) bits.push("workspace:manage");
    if ($("#user-create-tag-manage")?.checked) bits.push("tag:manage");
    user.textContent = `Effective: ${access} workspaces${bits.length ? ", " + bits.join(" + ") : ""}.`;
  }
}

function rememberOrgWorkspace(slug) {
  try { sessionStorage.setItem(ORG_LAST_WS_PREFIX + orgPrincipalKey(), slug || ""); } catch (_) {}
}

function restoreOrgWorkspaceFallback() {
  if (memRouteOnly.workspace) return;
  let saved = "";
  try { saved = sessionStorage.getItem(ORG_LAST_WS_PREFIX + orgPrincipalKey()) || ""; } catch (_) {}
  if (!saved) return;
  const known = (ORG.bootstrap.workspaces || []).some((ws) => ws.slug === saved);
  if (saved === "__unassigned__" || known) memRouteOnly.workspace = saved;
}

function setOrgWorkspace(slug, { load = true } = {}) {
  memRouteOnly.workspace = slug || "";
  memRouteOnly.view = "";
  rememberOrgWorkspace(memRouteOnly.workspace);
  memPage = 1;
  syncOrgWorkspaceControls();
  if (load) {
    loadMemories();
    if (currentTab === "dashboard") loadDashboard();
    if (memoriesView === "graph") loadGraphPane();
  }
}

function applyOrgView(view) {
  const filters = view.filters || {};
  memRouteOnly.view = view.id || "";
  memRouteOnly.workspace = filters.workspace || "";
  memRouteOnly.tags = Array.isArray(filters.tags) ? filters.tags.slice() : [];
  memRouteOnly.tag_match = filters.tag_match === "all" ? "all" : "any";
  memPage = 1;
  syncOrgTagMatch();
  syncOrgWorkspaceControls();
  loadMemories();
}

function updateOrgBulkBar() {
  const bar = $("#org-bulk-bar");
  if (!bar) return;
  const n = selectedMemIds.size;
  const show = ORG.ui && n > 0;
  bar.hidden = !show;
  const count = $("#org-bulk-count");
  if (count) count.textContent = `${n} memor${n === 1 ? "y" : "ies"} selected`;
  const err = $("#org-bulk-errors");
  if (err && !ORG.failedIds.length) { err.hidden = true; err.textContent = ""; }
}

function openOrgLibrary() {
  document.body.classList.add("org-library-open");
  const lib = $("#org-library");
  if (lib) {
    lib.setAttribute("role", "dialog");
    lib.setAttribute("aria-modal", "true");
  }
  $("#org-library-open")?.setAttribute("aria-expanded", "true");
  $("#org-library-close")?.focus();
}

function closeOrgLibrary() {
  const wasOpen = document.body.classList.contains("org-library-open");
  document.body.classList.remove("org-library-open");
  const lib = $("#org-library");
  if (lib) {
    lib.removeAttribute("role");
    lib.removeAttribute("aria-modal");
  }
  $("#org-library-open")?.setAttribute("aria-expanded", "false");
  if (wasOpen) $("#org-library-open")?.focus();
}

function openOrgDialog(action, title, html, submitLabel) {
  ORG.dialogAction = action;
  $("#org-dialog-title").textContent = title;
  $("#org-dialog-body").innerHTML = html;
  $("#org-dialog-status").textContent = "";
  $("#org-dialog-submit").textContent = submitLabel || "Continue";
  const dlg = $("#org-dialog");
  if (dlg) { dlg.hidden = false; dlg.classList.remove("hidden"); }
}

function closeOrgDialog() {
  ORG.dialogAction = null;
  const dlg = $("#org-dialog");
  if (dlg) { dlg.hidden = true; dlg.classList.add("hidden"); }
}

function orgWorkspaceOptions(selected) {
  return (ORG.bootstrap.workspaces || []).map((ws) =>
    `<option value="${escapeHtml(ws.slug)}"${ws.slug === selected ? " selected" : ""}>${escapeHtml(ws.name || ws.slug)}</option>`
  ).join("");
}

async function onOrgDialogSubmit() {
  const action = ORG.dialogAction;
  const st = $("#org-dialog-status");
  const bodyEl = $("#org-dialog-body");
  if (!action) return;
  const val = (sel) => (bodyEl.querySelector(sel) || {}).value || "";
  if (action === "workspace-create") {
    const name = val("#org-ws-name").trim();
    const slug = val("#org-ws-slug").trim() || name;
    if (!name) { st.textContent = "Name is required."; return; }
    const { ok, error } = await api("/api/workspaces", { method: "POST", body: { slug, name } });
    if (!ok) { st.textContent = error; return; }
    showToast("Workspace created", "ok");
    closeOrgDialog();
    await refreshOrganization();
    return;
  }
  if (action === "view-create") {
    const name = val("#org-view-name").trim();
    const visibility = val("input[name=org-view-vis]:checked") || "private";
    if (!name) { st.textContent = "Name is required."; return; }
    const payload = {
      name, visibility,
      workspace: visibility === "workspace" ? (memRouteOnly.workspace || null) : null,
      filters: { workspace: memRouteOnly.workspace || undefined, tags: memRouteOnly.tags, tag_match: memRouteOnly.tag_match },
    };
    const { ok, error } = await api("/api/views", { method: "POST", body: payload });
    if (!ok) { st.textContent = error; return; }
    showToast("View saved", "ok");
    closeOrgDialog();
    await refreshOrganization();
    return;
  }
  if (action === "workspace-remove") {
    const slug = val("#org-remove-slug");
    const choice = val("input[name=org-remove-choice]:checked") || "archive";
    const target = val("#org-remove-target");
    const payload = { action: choice, dry_run: false, idempotency_key: `ui-${Date.now()}` };
    if (choice === "reassign") payload.target = target;
    const { ok, error } = await api(`/api/workspaces/${encodeURIComponent(slug)}/remove`, { method: "POST", body: payload });
    if (!ok) { st.textContent = error; return; }
    showToast("Workspace removal started", "ok");
    closeOrgDialog();
    await refreshOrganization();
    return;
  }
  if (action === "bulk-move") {
    const workspace = val("#org-bulk-target");
    if (!workspace) { st.textContent = "Pick a workspace."; return; }
    closeOrgDialog();
    await runOrgBulkEdit({ workspace });
    return;
  }
  if (action === "bulk-tags") {
    const add = _splitTagList(val("#org-bulk-add-tags"));
    closeOrgDialog();
    await runOrgBulkEdit({ add_tags: add });
  }
}

function startOrgAction(action, extra) {
  if (action === "workspace-create") {
    openOrgDialog(action, "Create workspace",
      `<label class="org-dialog-field">Name<input class="input" id="org-ws-name" /></label>
       <label class="org-dialog-field">Slug<input class="input" id="org-ws-slug" placeholder="optional kebab-case" /></label>`,
      "Create workspace");
    return;
  }
  if (action === "view-create") {
    openOrgDialog(action, "Save current view",
      `<label class="org-dialog-field">Name<input class="input" id="org-view-name" placeholder="e.g. Decisions to review" /></label>
       <fieldset class="org-dialog-field"><legend>Visibility</legend>
         <label><input type="radio" name="org-view-vis" value="private" checked /> Private to me</label>
         <label><input type="radio" name="org-view-vis" value="workspace" /> Shared with workspace</label>
       </fieldset>`,
      "Save view");
    return;
  }
  if (action === "workspace-manage") {
    const rows = (ORG.bootstrap.workspaces || []).map((ws) =>
      `<div><strong>${escapeHtml(ws.name || ws.slug)}</strong><span>${Number(ws.count || 0)} memories · ${escapeHtml(ws.status || "active")}</span>
       <button type="button" data-org-action="workspace-remove" data-org-slug="${escapeHtml(ws.slug)}">Remove…</button></div>`
    ).join("") || "<p class=\"muted small\">No workspaces</p>";
    openOrgDialog(action, "Manage workspaces", `<div class="org-manage-list">${rows}</div>`, "Done");
    $("#org-dialog-submit").textContent = "Close";
    return;
  }
  if (action === "workspace-remove") {
    const slug = extra || "";
    openOrgDialog(action, `Remove ${slug}`,
      `<input type="hidden" id="org-remove-slug" value="${escapeHtml(slug)}" />
       <fieldset class="org-dialog-field"><legend>Memories</legend>
         <label><input type="radio" name="org-remove-choice" value="reassign" checked /> Move to another workspace</label>
         <label><input type="radio" name="org-remove-choice" value="unassign" /> Move to Unassigned</label>
         <label><input type="radio" name="org-remove-choice" value="archive" /> Archive the workspace definition</label>
       </fieldset>
       <label class="org-dialog-field">Destination<select class="select" id="org-remove-target">${orgWorkspaceOptions("")}</select></label>`,
      "Review and remove");
    return;
  }
  if (action === "bulk-move") {
    openOrgDialog(action, `Move ${selectedMemIds.size} memories`,
      `<label class="org-dialog-field">Destination workspace<select class="select" id="org-bulk-target">${orgWorkspaceOptions("")}</select></label>`,
      "Move");
    return;
  }
  if (action === "bulk-tags") {
    openOrgDialog(action, "Add tags",
      `<label class="org-dialog-field">Tags<input class="input" id="org-bulk-add-tags" placeholder="comma, separated" /></label>`,
      "Add tags");
    return;
  }
  if (action === "bulk-unassign") runOrgBulkEdit({ unassign_workspace: true });
  if (action === "bulk-archive") runOrgBulkLifecycle("bulk-archive");
  if (action === "bulk-unarchive") runOrgBulkLifecycle("bulk-unarchive");
  if (action === "bulk-more") openBulkEditModal();
}

async function runOrgBulkEdit(bodyExtra) {
  const ids = ORG.failedIds.length ? ORG.failedIds.slice() : Array.from(selectedMemIds);
  if (!ids.length) return;
  const { ok, data, error } = await api("/api/memories/bulk-edit", {
    method: "POST", body: { ids, ...bodyExtra },
  });
  showOrgBulkResult(ok, data, error);
}

async function runOrgBulkLifecycle(path) {
  const ids = ORG.failedIds.length ? ORG.failedIds.slice() : Array.from(selectedMemIds);
  if (!ids.length) return;
  const { ok, data, error } = await api(`/api/memories/${path}`, { method: "POST", body: { ids } });
  showOrgBulkResult(ok, data, error);
}

function showOrgBulkResult(ok, data, error) {
  const errBox = $("#org-bulk-errors");
  if (!ok) {
    showToast(error || "Bulk update failed", "err");
    return;
  }
  const errors = (data && data.errors) || [];
  ORG.failedIds = errors.map((e) => e.id).filter(Boolean);
  if (errBox) {
    if (ORG.failedIds.length) {
      errBox.hidden = false;
      errBox.innerHTML = `${ORG.failedIds.length} failed. <button type="button" data-org-action="bulk-retry">Retry failed</button>`;
    } else {
      errBox.hidden = true;
      errBox.textContent = "";
    }
  }
  showToast(`Updated ${data.count || 0} memories`, "ok");
  if (!ORG.failedIds.length) selectedMemIds.clear();
  updateOrgBulkBar();
  loadMemories();
  refreshOrganization();
}

async function refreshOrganization() {
  if (!ORG.api) {
    applyOrganizationFlags({ organization_api: false, organization_ui: false, capabilities: ORG.caps });
    return;
  }
  const { ok, data } = await api("/api/organization");
  if (!ok || !data) {
    applyOrganizationFlags({ organization_api: ORG.api, organization_ui: false, capabilities: ORG.caps });
    return;
  }
  ORG.bootstrap = data;
  applyOrganizationFlags({
    organization_api: true,
    organization_ui: !!(data.ui_enabled),
    capabilities: ORG.caps,
  });
  restoreOrgWorkspaceFallback();
  renderOrgLibrary();
  const count = $("#org-context-count");
  if (count) count.textContent = memTotal ? `${Number(memTotal).toLocaleString()} memories` : "";
}

function bindOrganizationUi() {
  $("#org-library-open")?.addEventListener("click", openOrgLibrary);
  $("#org-library-close")?.addEventListener("click", closeOrgLibrary);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && document.body.classList.contains("org-library-open")) {
      e.preventDefault();
      closeOrgLibrary();
    }
  });
  document.addEventListener("click", (e) => {
    if (!document.body.classList.contains("org-library-open")) return;
    if (e.target.closest && !e.target.closest("#org-library, #org-library-open")) closeOrgLibrary();
  });
  ["#org-current-workspace", "#org-dashboard-workspace", "#org-graph-workspace"].forEach((id) => {
    $(id)?.addEventListener("change", (ev) => setOrgWorkspace(ev.target.value));
  });
  $$("[data-tag-match]").forEach((btn) => {
    btn.addEventListener("click", () => {
      memRouteOnly.tag_match = btn.dataset.tagMatch === "all" ? "all" : "any";
      memPage = 1;
      syncOrgTagMatch();
      loadMemories();
    });
  });
  ["#org-nav-locations", "#org-nav-workspaces", "#org-nav-views", "#org-pinned-tags", "#org-bulk-bar", "#org-library"].forEach((id) => {
    $(id)?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-workspace], [data-view-id], [data-org-tag], [data-org-action]");
      if (!btn) return;
      if (btn.dataset.workspace !== undefined && btn.dataset.orgAction === undefined) {
        closeOrgLibrary();
        setOrgWorkspace(btn.dataset.workspace);
        return;
      }
      if (btn.dataset.viewId) {
        const view = (ORG.bootstrap.views || []).find((v) => v.id === btn.dataset.viewId);
        closeOrgLibrary();
        if (view) applyOrgView(view);
        return;
      }
      if (btn.dataset.orgTag) {
        const tag = btn.dataset.orgTag;
        if (!memRouteOnly.tags.includes(tag)) memRouteOnly.tags = memRouteOnly.tags.concat(tag);
        memPage = 1;
        loadMemories();
        return;
      }
      if (btn.dataset.orgAction) {
        if (btn.dataset.orgAction === "bulk-retry") {
          runOrgBulkEdit({ workspace: memRouteOnly.workspace || undefined });
          return;
        }
        startOrgAction(btn.dataset.orgAction, btn.dataset.orgSlug);
      }
    });
  });
  $("#org-dialog-submit")?.addEventListener("click", () => {
    if (ORG.dialogAction === "workspace-manage") { closeOrgDialog(); return; }
    onOrgDialogSubmit();
  });
  $$("[data-close-org-dialog]").forEach((el) => el.addEventListener("click", closeOrgDialog));
  $("#org-dialog-body")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-org-action]");
    if (btn) startOrgAction(btn.dataset.orgAction, btn.dataset.orgSlug);
  });
  $("#tok-workspace-access")?.addEventListener("change", updateOrgPreviewCopy);
  $("#tok-custom")?.addEventListener("change", updateOrgPreviewCopy);
  $("#user-create-workspace-access")?.addEventListener("change", updateOrgPreviewCopy);
  $("#user-create-workspace-manage")?.addEventListener("change", updateOrgPreviewCopy);
  $("#user-create-tag-manage")?.addEventListener("change", updateOrgPreviewCopy);
}

// ── Bulk edit ────────────────────────────────────────────────────────────
function openBulkEditModal() {
  const n = selectedMemIds.size;
  if (!n) return;
  const c = $("#bulk-edit-count");
  if (c) c.textContent = `${n} selected`;
  ["#bulk-add-tags", "#bulk-remove-tags", "#bulk-project"].forEach((s) => {
    const el = $(s);
    if (el) el.value = "";
  });
  const sc = $("#bulk-scope");
  if (sc) sc.value = "";
  const st = $("#bulk-edit-status");
  if (st) st.textContent = "";
  $("#bulk-edit-modal")?.classList.remove("hidden");
}

function _splitTagList(s) {
  return (s || "")
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);
}

async function onApplyBulkEdit() {
  const ids = Array.from(selectedMemIds);
  if (!ids.length) return;
  const add = _splitTagList($("#bulk-add-tags")?.value);
  const remove = _splitTagList($("#bulk-remove-tags")?.value);
  const scope = ($("#bulk-scope") || {}).value || "";
  const project = (($("#bulk-project") || {}).value || "").trim();
  const workspace = (($("#bulk-workspace") || {}).value || "").trim();
  if (!add.length && !remove.length && !scope && !project && !workspace) {
    showToast("Nothing to change", "warn");
    return;
  }
  const body = { ids, add_tags: add, remove_tags: remove };
  if (scope) body.scope = scope;
  if (project) body.project = project;
  if (workspace) body.workspace = workspace;
  const st = $("#bulk-edit-status");
  if (st) {
    st.textContent = "Applying…";
    st.className = "mem-status muted";
  }
  const { ok, data, error } = await api("/api/memories/bulk-edit", { method: "POST", body });
  if (!ok) {
    if (st) {
      st.textContent = `✗ ${error}`;
      st.className = "mem-status status-err";
    }
    return;
  }
  showToast(`Updated ${data.count} memories`, "ok");
  $("#bulk-edit-modal")?.classList.add("hidden");
  selectedMemIds.clear();
  loadMemories();
}

// ── Memory version history ───────────────────────────────────────────────
function setMemHistoryStatus(text, kind = "muted") {
  const el = $("#mem-history-status");
  if (el) {
    el.textContent = text;
    el.className = `mem-status ${kind}`;
  }
}

async function loadMemoryHistory() {
  const id = selectedMemoryId;
  const host = $("#mem-history-list");
  if (!id || !host) return;
  host.innerHTML = `<p class="muted small">Loading…</p>`;
  setMemHistoryStatus("");
  const { ok, data, error } = await api(
    `/api/memories/${encodeURIComponent(id)}/history?limit=50`
  );
  if (!ok) {
    host.innerHTML = `<p class="status-err small">✗ ${escapeHtml(error || "Failed")}</p>`;
    return;
  }
  const versions = data.versions || [];
  if (!versions.length) {
    host.innerHTML = `<p class="muted small">No earlier versions yet.</p>`;
    return;
  }
  host.innerHTML = "";
  versions.forEach((v) => {
    const row = document.createElement("div");
    row.className = "tags-manage-row";
    row.innerHTML =
      `<span><strong>v${v.version}</strong> <span class="muted small">${escapeHtml(v.title || "(untitled)")} · ${escapeHtml(fmtTs(v.saved_at))}</span></span>` +
      `<span class="tags-manage-actions"></span>`;
    const actions = row.querySelector(".tags-manage-actions");
    const view = document.createElement("button");
    view.type = "button";
    view.className = "btn btn--ghost btn--xs";
    view.textContent = "View";
    view.addEventListener("click", () => onViewVersion(v.version));
    const r = document.createElement("button");
    r.type = "button";
    r.className = "btn btn--accent btn--xs";
    r.textContent = "Restore";
    r.addEventListener("click", () => onRestoreVersion(v.version));
    actions.appendChild(view);
    actions.appendChild(r);
    host.appendChild(row);
  });
}

function openMemoryHistory() {
  if (!selectedMemoryId) return;
  $("#mem-history-modal")?.classList.remove("hidden");
  loadMemoryHistory();
}

async function onViewVersion(version) {
  const id = selectedMemoryId;
  const { ok, data, error } = await api(
    `/api/memories/${encodeURIComponent(id)}/history/${version}`
  );
  if (!ok) {
    setMemHistoryStatus(`✗ ${error}`, "status-err");
    return;
  }
  const snap = data.version || {};
  setMemHistoryStatus(`v${version}: ${(snap.content || "").slice(0, 140)}`, "muted");
}

async function onRestoreVersion(version) {
  const id = selectedMemoryId;
  if (!confirm(`Restore version ${version}? The current content is snapshotted first.`)) return;
  setMemHistoryStatus("Restoring…", "muted");
  const { ok, error } = await api(`/api/memories/${encodeURIComponent(id)}/restore`, {
    method: "POST",
    body: { version },
  });
  if (!ok) {
    setMemHistoryStatus(`✗ ${error}`, "status-err");
    return;
  }
  showToast(`Restored version ${version}`, "ok");
  $("#mem-history-modal")?.classList.add("hidden");
  await selectMemory(id);
  loadMemories();
}

// ── Memory links + graph ─────────────────────────────────────────────────
async function loadMemoryLinks() {
  const id = selectedMemoryId;
  const host = $("#mem-links");
  if (!host || !id) return;
  const { ok, data } = await api(`/api/memories/${encodeURIComponent(id)}/related`);
  if (!ok) {
    host.innerHTML = "";
    return;
  }
  const rows = data.related || [];
  const body = rows.length
    ? rows
        .map(
          (r) =>
            `<span class="mem-link-item"><button type="button" class="mem-related-item" data-id="${escapeHtml(r.id)}" title="${escapeHtml(r.title || r.snippet || "")}">${escapeHtml(r.title || r.snippet || "(untitled)")}</button>` +
            `<button type="button" class="mem-link-remove" data-id="${escapeHtml(r.id)}" aria-label="Unlink">×</button></span>`
        )
        .join("")
    : `<span class="muted small">No explicit links.</span>`;
  const open = memSidePanelOpen(host, "links");
  host.innerHTML = buildMemSidePanel("Links", "links", rows.length || null, body, open);
  host.querySelectorAll(".mem-related-item").forEach((b) =>
    b.addEventListener("click", () => selectMemory(b.dataset.id))
  );
  host.querySelectorAll(".mem-link-remove").forEach((b) =>
    b.addEventListener("click", () => onUnlinkMemory(b.dataset.id))
  );
}

function updateMemLinkAddBtn() {
  const btn = $("#mem-link-add");
  const input = $("#mem-link-input");
  if (btn && input) btn.disabled = !input.value.trim();
}

async function onAddLinkMemory() {
  const id = selectedMemoryId;
  const input = $("#mem-link-input");
  const rid = (input ? input.value : "").trim();
  if (!id || !rid) return;
  const { ok, error } = await api(`/api/memories/${encodeURIComponent(id)}/link`, {
    method: "POST",
    body: { related_id: rid },
  });
  if (!ok) {
    showToast(error || "Link failed", "err");
    return;
  }
  if (input) input.value = "";
  updateMemLinkAddBtn();
  showToast("Linked", "ok");
  await selectMemory(id);
}

async function onUnlinkMemory(rid) {
  const id = selectedMemoryId;
  if (!id || !rid) return;
  const { ok, error } = await api(`/api/memories/${encodeURIComponent(id)}/unlink`, {
    method: "POST",
    body: { related_id: rid },
  });
  if (!ok) {
    showToast(error || "Unlink failed", "err");
    return;
  }
  showToast("Unlinked", "ok");
  await selectMemory(id);
}

function setMemoriesView(mode) {
  memoriesView = mode === "graph" ? "graph" : "list";
  const wrap = $("#tab-memories .memv");
  wrap?.classList.toggle("is-graph", memoriesView === "graph");
  $("#mem-graph-pane")?.classList.toggle("hidden", memoriesView !== "graph");
  $$("#mem-view-seg [data-view]").forEach((btn) => {
    btn.classList.toggle("is-on", btn.dataset.view === memoriesView);
  });
  if (memoriesView === "graph") {
    closeMemoryPreview();
    loadGraphPane();
  }
}

async function loadGraphPane() {
  const host = $("#mem-graph");
  const st = $("#mem-graph-status");
  if (host) host.innerHTML = `<p class="muted small">Loading graph…</p>`;
  const status = (($("#mem-status-filter") || {}).value || "active");
  const graphWorkspace = organizationUI.enabled && readMemState().workspace
    ? `&workspace=${encodeURIComponent(readMemState().workspace)}`
    : "";
  const { ok, data, error } = await api(`/api/graph?status=${encodeURIComponent(status)}${graphWorkspace}`);
  if (!ok) {
    if (host) host.innerHTML = "";
    if (st) st.textContent = error || "Could not load graph";
    return;
  }
  const g = data.graph || { nodes: [], edges: [] };
  if (st) {
    st.textContent = g.nodes.length
      ? `${g.nodes.length} nodes · ${g.edges.length} edges · click a node to open it in the list`
      : "";
  }
  renderGraph(g);
}

function bindGraphPanZoom(svg, W, H) {
  const state = { x: 0, y: 0, w: W, h: H, drag: false, sx: 0, sy: 0, ox: 0, oy: 0 };
  const apply = () => svg.setAttribute("viewBox", `${state.x} ${state.y} ${state.w} ${state.h}`);
  svg.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".mg-node")) return;
    state.drag = true;
    state.sx = e.clientX;
    state.sy = e.clientY;
    state.ox = state.x;
    state.oy = state.y;
    svg.setPointerCapture(e.pointerId);
  });
  svg.addEventListener("pointermove", (e) => {
    if (!state.drag) return;
    const rect = svg.getBoundingClientRect();
    const dx = ((e.clientX - state.sx) / rect.width) * state.w;
    const dy = ((e.clientY - state.sy) / rect.height) * state.h;
    state.x = state.ox - dx;
    state.y = state.oy - dy;
    apply();
  });
  svg.addEventListener("pointerup", () => {
    state.drag = false;
  });
  svg.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      const rect = svg.getBoundingClientRect();
      const mx = state.x + ((e.clientX - rect.left) / rect.width) * state.w;
      const my = state.y + ((e.clientY - rect.top) / rect.height) * state.h;
      const factor = e.deltaY < 0 ? 0.9 : 1.1;
      const nw = Math.min(W * 4, Math.max(W * 0.25, state.w * factor));
      const nh = (nw / state.w) * state.h;
      state.x = mx - ((mx - state.x) / state.w) * nw;
      state.y = my - ((my - state.y) / state.h) * nh;
      state.w = nw;
      state.h = nh;
      apply();
    },
    { passive: false }
  );
}

function renderGraph(g) {
  const host = $("#mem-graph");
  if (!host) return;
  const nodes = g.nodes || [];
  if (!nodes.length) {
    host.innerHTML = `<div class="empty-state">
      <div class="empty-state-title">No linked memories yet</div>
      <div class="empty-state-desc muted">Open a memory in the list and add a link from the detail pane to see it here.</div>
    </div>`;
    return;
  }
  const W = 560;
  const H = 340;
  const R = Math.min(W, H) / 2 - 44;
  const cx = W / 2;
  const cy = H / 2;
  const pos = new Map();
  nodes.forEach((n, i) => {
    const a = (2 * Math.PI * i) / nodes.length - Math.PI / 2;
    pos.set(n.id, { x: cx + R * Math.cos(a), y: cy + R * Math.sin(a) });
  });
  const edges = (g.edges || [])
    .map((e) => {
      const a = pos.get(e.from);
      const b = pos.get(e.to);
      if (!a || !b) return "";
      return `<line x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}" class="mg-edge" />`;
    })
    .join("");
  const dots = nodes
    .map((n) => {
      const p = pos.get(n.id);
      const cur = n.id === selectedMemoryId ? " mg-node--cur" : "";
      const type = (n.type || "").replace(/[^a-z0-9_-]/gi, "");
      const typeCls = type ? ` mg-node--${type}` : "";
      const label = n.title || n.id.slice(0, 6);
      const short = label.length > 16 ? label.slice(0, 15) + "…" : label;
      return `<g class="mg-node${cur}${typeCls}" data-id="${escapeHtml(n.id)}" transform="translate(${p.x.toFixed(1)},${p.y.toFixed(1)})"><circle r="7" /><text y="-11" text-anchor="middle">${escapeHtml(short)}</text></g>`;
    })
    .join("");
  host.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="mg-svg" role="img" aria-label="Memory link graph">${edges}${dots}</svg>`;
  const svg = host.querySelector("svg");
  if (svg) bindGraphPanZoom(svg, W, H);
  host.querySelectorAll(".mg-node").forEach((el) =>
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      setMemoriesView("list");
      selectMemory(el.dataset.id);
    })
  );
}

// ── Utils ────────────────────────────────────────────────────────────────
function formatVal(v) {
  if (Array.isArray(v)) return v.join(", ");
  if (v && typeof v === "object") return JSON.stringify(v);
  return String(v);
}

function debounce(fn, ms) {
  let t;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
}

// ── Wire everything up ───────────────────────────────────────────────────
let BOOTED = false;

async function init() {
  initTheme();
  initTabs();
  syncChromeMetrics();
  window.addEventListener("resize", syncChromeMetrics);
  window.addEventListener("hashchange", () => routeFromHash());
  $("#theme-toggle").addEventListener("click", toggleTheme);

  // Auth.
  $("#login-form").addEventListener("submit", onLoginSubmit);
  const useTokenToggle = $("#login-use-token");
  const setLoginMode = (mode, focus = true) => {
    const on = mode === "token";
    if (useTokenToggle) useTokenToggle.checked = on;
    $$("[data-login-mode]").forEach((t) => {
      const active = t.dataset.loginMode === mode;
      t.classList.toggle("is-on", active);
      t.setAttribute("aria-selected", String(active));
    });
    const pwPanel = $("#login-panel-password");
    const tkPanel = $("#login-panel-token");
    if (pwPanel) pwPanel.hidden = on;
    if (tkPanel) tkPanel.hidden = !on;
    if (focus) (on ? $("#login-token") : $("#login-username"))?.focus();
  };
  $$("[data-login-mode]").forEach((tab, i, tabs) => {
    tab.addEventListener("click", () => setLoginMode(tab.dataset.loginMode));
    tab.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      e.preventDefault();
      const next = tabs[(i + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length];
      setLoginMode(next.dataset.loginMode);
      next.focus();
    });
  });
  if (useTokenToggle) {
    useTokenToggle.addEventListener("change", () => setLoginMode(useTokenToggle.checked ? "token" : "password"));
  }
  $("#logout-btn").addEventListener("click", onLogout);
  $("#landing-signin")?.addEventListener("click", () => showLogin());
  $("#landing-signin-2")?.addEventListener("click", () => showLogin());
  $("#landing-getstarted")?.addEventListener("click", () => showLogin());
  $("#landing-signup-2")?.addEventListener("click", () => openSignupModal());
  $("#login-dismiss")?.addEventListener("click", () => dismissLogin());
  const authed = await checkAuth();
  if (!authed) return;
  await boot();
}

async function boot() {
  if (BOOTED) {
    await loadCredsValues();
    routeFromHash();
    return;
  }
  BOOTED = true;
  setupOrganizationUI();
  setupWorkspacesTab();
  syncWorkspacesTabVisibility();

  // Load schema first, then build the form.
  const schemaRes = await api("/api/schema");
  if (schemaRes.ok) SCHEMA = schemaRes.data;
  buildFields();
  populateMemoryFilters();

  // Configure interactions.
  $("#creds-form").addEventListener("submit", onSave);
  $("#save-and-test").addEventListener("click", onSaveAndTest);
  if ($("#test-embeddings")) $("#test-embeddings").addEventListener("click", onTestEmbeddings);
  ["from-wrangler", "from-wrangler-footer"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("click", onFromWrangler);
  });
  $("#reload-creds").addEventListener("click", loadCredsValues);
  $("#show-secrets").addEventListener("change", (e) => setAllSecrets(e.target.checked));
  const copyCfgPath = $("#copy-config-path");
  if (copyCfgPath) copyCfgPath.addEventListener("click", onCopyConfigPath);
  const openCfg = $("#open-config");
  if (openCfg) openCfg.addEventListener("click", onOpenConfig);
  $$('[data-test]').forEach((b) => b.addEventListener("click", () => runTest(b.dataset.test)));
  ["r2_account_id", "r2_endpoint"].forEach((attr) => {
    const el = $(`#f-${attr}`);
    if (el) el.addEventListener("input", updateEndpointHint);
  });

  // Config (read-only) actions.
  $("#cfg-refresh").addEventListener("click", loadConfigTab);
  $("#cfg-copy-path").addEventListener("click", onCopyConfigPath);
  $("#cfg-open-file").addEventListener("click", onOpenConfig);
  $("#cfg-open-folder").addEventListener("click", async () => {
    const { ok, data } = await api("/api/config/path");
    if (ok) setStatus(`Config folder: ${data.folder}`, "info");
  });

  // Memories interactions.
  // Filter changes reset to page 1; loadMemories() drops bulk selection on
  // the context change and pushes the new route (typing replaces instead).
  // (Also used directly as an event listener, so ignore non-option args.)
  const resetAndLoad = (opts) => {
    memPage = 1;
    loadMemories({ replace: !!(opts && opts.replace === true) });
  };
  $("#mem-refresh").addEventListener("click", () => loadMemories());
  const filtersToggle = $("#mem-filters-toggle");
  if (filtersToggle) {
    filtersToggle.addEventListener("click", () => {
      const wrap = $("#mem-filters");
      if (!wrap) return;
      const hidden = wrap.classList.toggle("hidden");
      const open = !hidden;
      filtersToggle.setAttribute("aria-expanded", open ? "true" : "false");
      filtersToggle.textContent = open ? "Hide filters" : "Filters";
    });
  }
  $("#mem-query").addEventListener("input", debounce(() => resetAndLoad({ replace: true }), 400));
  $("#mem-query").addEventListener("keydown", (e) => {
    if (e.key === "Enter") resetAndLoad();
  });
  $("#mem-type").addEventListener("change", resetAndLoad);
  $("#mem-scope").addEventListener("change", resetAndLoad);
  if ($("#mem-days")) $("#mem-days").addEventListener("change", resetAndLoad);
  if ($("#mem-agent")) $("#mem-agent").addEventListener("change", resetAndLoad);
  if ($("#mem-status-filter")) {
    $("#mem-status-filter").addEventListener("change", () => {
      syncMemStatusSeg();
      resetAndLoad();
    });
  }
  const statusSeg = $("#mem-status-seg");
  if (statusSeg) {
    statusSeg.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-status]");
      if (!btn) return;
      const sel = $("#mem-status-filter");
      if (sel) sel.value = btn.dataset.status;
      syncMemStatusSeg();
      resetAndLoad();
    });
    syncMemStatusSeg();
  }
  if ($("#mem-mode")) $("#mem-mode").addEventListener("change", resetAndLoad);
  if ($("#mem-page-size")) {
    $("#mem-page-size").addEventListener("change", () => {
      memPage = 1;
      loadMemories();
    });
  }
  if ($("#mem-page-first")) {
    $("#mem-page-first").addEventListener("click", () => goMemPage(1));
    $("#mem-page-prev").addEventListener("click", () => goMemPage(memPage - 1));
    $("#mem-page-next").addEventListener("click", () => goMemPage(memPage + 1));
    $("#mem-page-last").addEventListener("click", () => goMemPage(memTotalPages));
  }
  $("#mem-delete").addEventListener("click", onDeleteMemory);
  if ($("#mem-archive")) $("#mem-archive").addEventListener("click", onToggleArchiveMemory);
  if ($("#mem-history")) $("#mem-history").addEventListener("click", openMemoryHistory);
  $$("[data-close-mem-history]").forEach((el) =>
    el.addEventListener("click", () => $("#mem-history-modal")?.classList.add("hidden"))
  );
  const viewSeg = $("#mem-view-seg");
  if (viewSeg) {
    viewSeg.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-view]");
      if (!btn) return;
      setMemoriesView(btn.dataset.view);
      syncMemRoute({ replace: true });
    });
  }
  if ($("#mem-link-add")) $("#mem-link-add").addEventListener("click", onAddLinkMemory);
  if ($("#mem-link-input")) {
    $("#mem-link-input").addEventListener("input", updateMemLinkAddBtn);
  }
  $("#mem-copy-id").addEventListener("click", onCopyMemId);
  $("#mem-copy-content").addEventListener("click", onCopyMemContent);
  if ($("#mem-edit")) $("#mem-edit").addEventListener("click", onEditMemory);
  if ($("#mem-download")) $("#mem-download").addEventListener("click", onDownloadMemory);
  if ($("#mem-view-md")) $("#mem-view-md").addEventListener("click", openMemoryMarkdown);
  $$("[data-close-mem-md]").forEach((el) =>
    el.addEventListener("click", () => $("#mem-md-modal")?.classList.add("hidden"))
  );
  if ($("#mem-md-copy")) {
    $("#mem-md-copy").addEventListener("click", async () => {
      const text = $("#mem-md-body")?.textContent || "";
      if (!text) return;
      const ok = await copyText(text);
      showToast(ok ? "Markdown copied" : "Copy failed", ok ? "ok" : "err");
    });
  }
  if ($("#mem-md-download")) {
    $("#mem-md-download").addEventListener("click", () => {
      const text = $("#mem-md-body")?.textContent || "";
      if (!selectedMemoryId || !text) return;
      downloadMarkdown(selectedMemoryId, text);
    });
  }
  if ($("#mem-raw-toggle")) $("#mem-raw-toggle").addEventListener("click", toggleMemRaw);
  if ($("#mem-meta-toggle")) {
    $("#mem-meta-toggle").addEventListener("click", () => {
      metaCollapsed = !metaCollapsed;
      renderMemoryDetail();
    });
  }
  if ($("#mem-inline-save")) $("#mem-inline-save").addEventListener("click", saveInlineEdit);
  if ($("#mem-inline-cancel")) $("#mem-inline-cancel").addEventListener("click", cancelInlineEdit);
  if ($("#mem-inline-textarea")) {
    $("#mem-inline-textarea").addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveInlineEdit();
      }
    });
  }
  if ($("#mem-bulk-delete")) $("#mem-bulk-delete").addEventListener("click", onBulkDelete);
  if ($("#mem-bulk-edit")) $("#mem-bulk-edit").addEventListener("click", openBulkEditModal);
  if ($("#mem-tags-btn")) $("#mem-tags-btn").addEventListener("click", openTagsModal);
  if ($("#mem-dupes-btn")) $("#mem-dupes-btn").addEventListener("click", openDuplicatesModal);
  $$("[data-close-dupes]").forEach((el) =>
    el.addEventListener("click", () => $("#dupes-modal")?.classList.add("hidden"))
  );
  if ($("#bulk-edit-apply")) $("#bulk-edit-apply").addEventListener("click", onApplyBulkEdit);
  $$("[data-close-tags]").forEach((el) =>
    el.addEventListener("click", () => $("#tags-modal")?.classList.add("hidden"))
  );
  $$("[data-close-bulk-edit]").forEach((el) =>
    el.addEventListener("click", () => $("#bulk-edit-modal")?.classList.add("hidden"))
  );
  if ($("#mem-back")) $("#mem-back").addEventListener("click", closeMemoryPreview);
  window.matchMedia("(max-width: 768px)").addEventListener("change", (ev) => {
    if (!ev.matches) closeMemoryPreview();
  });
  if ($("#store-content")) {
    $("#store-content").addEventListener("input", debounce(updateStorePreview, 120));
  }
  // Token create form: preset cards, custom scopes, live preview + summary.
  if ($("#tok-presets")) {
    renderTokenPresets();
    renderTokenScopePreview();
    renderTokenSummary();
    const custom = $("#tok-custom-toggle");
    if (custom) {
      custom.addEventListener("change", () => {
        const cbox = $("#tok-custom");
        if (cbox) cbox.classList.toggle("hidden", !custom.checked);
        renderTokenScopePreview();
        renderTokenSummary();
      });
    }
    $$(".tok-scope-check").forEach((c) =>
      c.addEventListener("change", () => {
        renderTokenScopePreview();
        renderTokenSummary();
      })
    );
    if ($("#tok-access")) $("#tok-access").addEventListener("change", renderTokenSummary);
    if ($("#tok-expiry")) {
      $("#tok-expiry").addEventListener("change", (e) => {
        const cf = $("#tok-expiry-custom-field");
        if (cf) cf.classList.toggle("hidden", e.target.value !== "custom");
        renderTokenSummary();
      });
    }
    if ($("#tok-expiry-days")) {
      $("#tok-expiry-days").addEventListener("input", renderTokenSummary);
    }
  }

  // Dashboard quick actions.
  $("#store-memory-btn").addEventListener("click", openStoreModal);
  $("#mem-store-btn").addEventListener("click", openStoreModal);
  $("#test-connections-btn").addEventListener("click", () => {
    activateTab("configure");
    runTest("all");
  });
  $("#browse-memories-btn").addEventListener("click", () => activateTab("memories"));
  const dashActivityAll = $("#dash-activity-all");
  if (dashActivityAll) {
    dashActivityAll.addEventListener("click", () => activateTab("memories"));
  }
  const dashSearch = $("#dash-search-form");
  if (dashSearch) {
    dashSearch.addEventListener("submit", (e) => {
      e.preventDefault();
      const q = ($("#dash-search-input")?.value || "").trim();
      activateTab("memories");
      const memQ = $("#mem-query");
      if (memQ && q) memQ.value = q;
      memPage = 1;
      loadMemories();
    });
  }
  $$("[data-go]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const go = btn.dataset.go;
      if (go === "configure") activateTab("configure");
      else if (go === "memories") activateTab("memories");
      else if (go === "tokens") activateTab("tokens");
      else if (go === "skill") activateTab("skill");
    });
  });

  // API tokens.
  $("#tok-form").addEventListener("submit", onCreateToken);
  $("#tok-refresh").addEventListener("click", loadTokens);
  if ($("#wh-test")) $("#wh-test").addEventListener("click", onTestWebhook);
  if ($("#wh-add")) $("#wh-add").addEventListener("click", onAddWebhook);
  if ($("#wh-managed")) {
    $("#wh-managed").addEventListener("click", onWebhooksPanelClick);
    $("#wh-managed").addEventListener("change", onWebhookToggle);
  }
  if ($("#user-create-open")) $("#user-create-open").addEventListener("click", openCreateUserModal);
  if ($("#arv-create-user-form")) $("#arv-create-user-form").addEventListener("submit", onAddUser);
  if ($("#user-create-role-field")) {
    $("#user-create-role-field").addEventListener("change", syncUserCreateRoleHint);
  }
  if ($("#user-create-gen")) {
    $("#user-create-gen").addEventListener("click", () => {
      const el = $("#user-create-pw");
      if (el) el.value = generateArvPassword();
    });
  }
  $$("#users-section-seg [data-users-view]").forEach((btn) => {
    btn.addEventListener("click", () => setUsersSectionView(btn.dataset.usersView || "people"));
  });
  if ($("#tok-for-user")) {
    $("#tok-for-user").addEventListener("change", (e) => {
      tokForUser = e.target.value || "__unassigned__";
      regPage = 1;
      loadTokens();
    });
  }
  if ($("#arv-people-search")) {
    $("#arv-people-search").addEventListener(
      "input",
      debounce((e) => {
        regPeopleSearch = e.target.value || "";
        regPeoplePage = 1;
        renderPeopleRegister();
      }, 120)
    );
  }
  if ($("#arv-people-status-chips")) {
    $("#arv-people-status-chips").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-people-status]");
      if (!btn) return;
      setPeopleStatusFilter(btn.dataset.peopleStatus ?? "");
    });
  }
  if ($("#arv-tokens-search")) {
    $("#arv-tokens-search").addEventListener(
      "input",
      debounce((e) => {
        regTokensSearch = e.target.value || "";
        regPage = 1;
        renderTokensRegister();
      }, 120)
    );
  }
  if ($("#arv-tokens-status-chips")) {
    $("#arv-tokens-status-chips").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-tokens-status]");
      if (!btn) return;
      setTokensStatusFilter(btn.dataset.tokensStatus ?? "");
    });
  }
  if ($("#arv-people-body")) {
    $("#arv-people-body").addEventListener("click", onRegisterPanelClick);
    $("#arv-people-body").addEventListener("click", onRequestsPanelClick);
  }
  if (!window.__arvPeopleMenuDismiss) {
    window.__arvPeopleMenuDismiss = true;
    document.addEventListener("click", (ev) => {
      if (ev.target.closest("#tab-tokens .arv-menu-wrap")) return;
      closeArvPeopleMenus();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") closeArvPeopleMenus();
    });
  }
  if ($("#arv-tokens-body")) {
    $("#arv-tokens-body").addEventListener("click", onRegisterPanelClick);
  }
  if ($("#arv-people-page-prev")) {
    $("#arv-people-page-prev").addEventListener("click", () => {
      regPeoplePage = Math.max(1, regPeoplePage - 1);
      renderPeopleRegister();
    });
  }
  if ($("#arv-people-page-next")) {
    $("#arv-people-page-next").addEventListener("click", () => {
      regPeoplePage += 1;
      renderPeopleRegister();
    });
  }
  if ($("#tok-page-prev")) {
    $("#tok-page-prev").addEventListener("click", () => {
      regPage = Math.max(1, regPage - 1);
      renderRegister();
    });
  }
  if ($("#tok-page-next")) {
    $("#tok-page-next").addEventListener("click", () => {
      regPage += 1;
      renderRegister();
    });
  }
  // arv modal wiring
  $$(".arv-scrim").forEach((scrim) => {
    scrim.addEventListener("click", (ev) => {
      if (ev.target === scrim) arvCloseModals();
    });
  });
  $$(".arv-close").forEach((b) => b.addEventListener("click", arvCloseModals));
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") arvCloseModals();
  });
  if ($("#arv-person-note-save")) $("#arv-person-note-save").addEventListener("click", onSaveUserNote);
  if ($("#arv-person-reset")) {
    $("#arv-person-reset").addEventListener("click", () => {
      const u = regPerson;
      if (!u) return;
      arvCloseModals();
      const title = $("#arv-reset-title");
      if (title) title.textContent = `New password for ${u.username}`;
      const pw = $("#arv-reset-pw");
      if (pw) pw.value = "";
      const save = $("#arv-reset-save");
      if (save) save.onclick = () => onResetUserPassword(u.username, (pw || {}).value || "");
      arvOpenModal("arv-reset");
    });
  }
  if ($("#arv-reset-gen")) {
    $("#arv-reset-gen").addEventListener("click", () => {
      const el = $("#arv-reset-pw");
      if (el) el.value = generateArvPassword();
    });
  }
  if ($("#arv-cred-copy")) {
    $("#arv-cred-copy").addEventListener("click", async () => {
      const text = ["user", "email", "password"]
        .map((k) => {
          const el = $(`#arv-cred-${k}`);
          return el ? `${k}: ${el.textContent}` : "";
        })
        .filter(Boolean)
        .join("\n");
      const ok = await copyText(text);
      showToast(ok ? "Credentials copied" : "Copy failed", ok ? "ok" : "err");
    });
  }
  // Public signup (landing CTA)
  if ($("#landing-signup")) $("#landing-signup").addEventListener("click", openSignupModal);
  if ($("#arv-signup-form")) $("#arv-signup-form").addEventListener("submit", onSignupSubmit);
  if ($("#tok-copy-curl")) {
    $("#tok-copy-curl").addEventListener("click", async () => {
      const pre = $("#tok-usage-example");
      if (!pre) return;
      const ok = await copyText(pre.textContent.trim());
      showToast(ok ? "curl copied" : "Copy failed", ok ? "ok" : "err");
    });
  }
  $("#tok-copy-secret").addEventListener("click", onCopyTokenSecret);
  $("#tok-copy-secret-again").addEventListener("click", onCopyTokenSecretAgain);
  if ($("#tok-copy-mcp")) {
    $("#tok-copy-mcp").addEventListener("click", async () => {
      const el = $("#tok-snippet-mcp");
      const ok = el && (await copyText(el.textContent.trim()));
      showToast(ok ? "MCP config copied" : "Copy failed", ok ? "ok" : "err");
    });
  }
  if ($("#tok-copy-curl-snippet")) {
    $("#tok-copy-curl-snippet").addEventListener("click", async () => {
      const el = $("#tok-snippet-curl");
      const ok = el && (await copyText(el.textContent.trim()));
      showToast(ok ? "curl copied" : "Copy failed", ok ? "ok" : "err");
    });
  }
  $$("[data-close-tok-secret]").forEach((el) =>
    el.addEventListener("click", closeTokenSecret)
  );
  if ($("#tok-edit-save")) $("#tok-edit-save").addEventListener("click", onSaveEditToken);
  $$("[data-close-tok-edit]").forEach((el) =>
    el.addEventListener("click", () => $("#tok-edit-modal")?.classList.add("hidden"))
  );

  // Audit log.
  if ($("#audit-refresh")) {
    const auditReload = () => {
      auditPage = 1;
      const f = readAuditFilters();
      auditUser = f.user;
      auditAction = f.action;
      loadAudit();
    };
    $("#audit-refresh").addEventListener("click", auditReload);
    $("#audit-user").addEventListener("change", () => {
      // Commit name selection immediately so a rebuild cannot wipe it.
      const sel = $("#audit-user");
      auditUser = sel ? sel.value || "" : "";
      auditReload();
    });
    $("#audit-action").addEventListener("change", auditReload);
    $("#audit-days").addEventListener("change", auditReload);
    $("#audit-page-prev").addEventListener("click", () => {
      auditPage = Math.max(1, auditPage - 1);
      loadAudit();
    });
    $("#audit-page-next").addEventListener("click", () => {
      auditPage += 1;
      loadAudit();
    });
  }

  // Skill prompt tab.
  if ($("#skill-copy-prompt")) {
    $("#skill-copy-prompt").addEventListener("click", onCopySkillPrompt);
    $("#skill-refresh").addEventListener("click", loadSkillTab);
    $("#skill-copy-guide-url").addEventListener("click", onCopyGuideUrl);
  }

  // Store modal.
  $("#store-form").addEventListener("submit", onStoreSubmit);
  $("#store-form").addEventListener("input", () => { storeDirty = true; });
  $$("[data-close-modal]").forEach((el) => el.addEventListener("click", closeStoreModal));
  // Close any open overflow menus when clicking elsewhere.
  document.addEventListener("click", (e) => {
    if (e.target && e.target.closest && e.target.closest(".mem-card-menu-btn")) return;
    closeCardMenus();
    const moreMenu = $("#tabs-more-menu");
    if (moreMenu && !moreMenu.hidden && e.target && e.target.closest && !e.target.closest("#tabs-more, #tabs-more-menu")) {
      moreMenu.hidden = true;
      const moreBtn = $("#tabs-more");
      if (moreBtn) moreBtn.setAttribute("aria-expanded", "false");
    }
  });

  // Tab overflow "More" menu (Skill + Help on small screens).
  const tabsMore = $("#tabs-more");
  const tabsMoreMenu = $("#tabs-more-menu");
  if (tabsMore && tabsMoreMenu) {
    tabsMore.addEventListener("click", (e) => {
      e.stopPropagation();
      tabsMoreMenu.hidden = !tabsMoreMenu.hidden;
      tabsMore.setAttribute("aria-expanded", tabsMoreMenu.hidden ? "false" : "true");
    });
    tabsMoreMenu.querySelectorAll("[data-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        tabsMoreMenu.hidden = true;
        tabsMore.setAttribute("aria-expanded", "false");
        activateTab(btn.dataset.tab);
      });
    });
  }

  // Left sidebar menu + customization.
  applyMenuMode();
  renderMenu();
  const menuCustomize = $("#menu-customize-btn");
  if (menuCustomize) {
    menuCustomize.addEventListener("click", () => {
      renderMenuSettings();
      $("#menu-settings-modal").classList.remove("hidden");
    });
  }
  $$("[data-close-menu-settings]").forEach((el) => {
    el.addEventListener("click", () => $("#menu-settings-modal").classList.add("hidden"));
  });
  if ($("#menu-settings-done")) {
    $("#menu-settings-done").addEventListener("click", () => $("#menu-settings-modal").classList.add("hidden"));
  }
  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.target.isContentEditable;
    if (e.key === "Escape") {
      closeStoreModal();
      closeTokenSecret();
      closeMemoryPreview();
      $("#mem-md-modal")?.classList.add("hidden");
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      activateTab("memories");
      $("#mem-query").focus();
    }
    // `/` focuses search; `n` opens store; `j`/`k` move through the memory list.
    if (!typing && !e.metaKey && !e.ctrlKey && !e.altKey) {
      if (e.key === "/") {
        e.preventDefault();
        activateTab("memories");
        $("#mem-query").focus();
      } else if (e.key.toLowerCase() === "n") {
        e.preventDefault();
        openStoreModal();
      } else if (currentTab === "memories" && memoryRowsCache.length) {
        if (e.key.toLowerCase() === "j") {
          e.preventDefault();
          memFocusIndex = Math.min(memFocusIndex + 1, memoryRowsCache.length - 1);
          selectMemory(memoryRowsCache[memFocusIndex].id);
        } else if (e.key.toLowerCase() === "k") {
          e.preventDefault();
          memFocusIndex = Math.max(memFocusIndex - 1, 0);
          selectMemory(memoryRowsCache[memFocusIndex].id);
        }
      }
    }
  });

  // Populate organization context only when the independently controlled UI
  // flag is on; API/auth flags remain server-owned and are never enabled here.
  await loadOrganizationUI();

  // Populate current values + global status, then honour the URL hash
  // (auto-loads the Memories first page, a memory id, filters, etc.).
  await loadCredsValues();
  routeFromHash();
}

if ("serviceWorker" in navigator) {
  const hadController = Boolean(navigator.serviceWorker.controller);
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    // A new worker took over (a deploy shipped): reload once so the tab
    // leaves any cache-first shell behind. Skip the first-ever install.
    if (!hadController) return;
    location.reload();
  });
  navigator.serviceWorker.register("/sw.js", { scope: "/", updateViaCache: "none" }).catch(() => {});
}

document.addEventListener("DOMContentLoaded", init);
