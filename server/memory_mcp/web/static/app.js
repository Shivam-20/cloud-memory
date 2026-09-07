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

// ── State ────────────────────────────────────────────────────────────────
let SCHEMA = { fields: [], types: [], scopes: [], defaults: {} };
let selectedMemoryId = null;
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
const VALID_TABS = ["dashboard", "configure", "memories", "tokens", "audit", "skill", "help"];
let isRouting = false;

function parseHash() {
  let h = window.location.hash.replace(/^#/, "");
  if (h.startsWith("/")) h = h.slice(1);
  const [path, query] = h.split("?");
  const parts = path.split("/").filter(Boolean);
  const params = Object.fromEntries(new URLSearchParams(query || ""));
  return { tab: parts[0] || "dashboard", id: parts[1] || null, params };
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

function applyMemParams(params) {
  const q = $("#mem-query"), t = $("#mem-type"), s = $("#mem-scope"),
    d = $("#mem-days"), a = $("#mem-agent"), p = $("#mem-page-size");
  if (q && params.q != null) q.value = params.q;
  if (t && params.type) t.value = params.type;
  if (s && params.scope) s.value = params.scope;
  if (d && params.days) d.value = params.days;
  if (a && params.agent) a.value = params.agent;
  if (p && params.page_size) p.value = params.page_size;
}

function routeFromHash() {
  const { tab, id, params } = parseHash();
  if (!VALID_TABS.includes(tab)) {
    activateTab("dashboard");
    return;
  }
  if (tab === "memories") applyMemParams(params);
  isRouting = true;
  activateTab(tab);
  isRouting = false;
  if (tab === "memories" && id) selectMemory(id);
}

// ── Left sidebar menu + customization ───────────────────────────────────
const MENU_KEY = "memory.menu.settings";
const TAB_LABELS = {
  dashboard: "Dashboard",
  configure: "Configure",
  memories: "Memories",
  tokens: "Tokens",
  audit: "Audit",
  skill: "Skill",
  help: "Help",
};
const TAB_ICONS = {
  dashboard: "⌂",
  configure: "⚙",
  memories: "☰",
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
    return MENU_MODES.includes(raw.mode) ? raw.mode : "both";
  } catch {
    return "both";
  }
}

function saveMenuMode(mode) {
  const raw = JSON.parse(localStorage.getItem(MENU_KEY) || "{}");
  raw.mode = MENU_MODES.includes(mode) ? mode : "both";
  localStorage.setItem(MENU_KEY, JSON.stringify(raw));
}

function applyMenuMode() {
  document.body.dataset.menuMode = getMenuMode();
}

function renderMenu() {
  const nav = $("#app-menu-nav");
  if (!nav) return;
  const hidden = getMenuHidden();
  const visible = VALID_TABS.filter((t) => !hidden.includes(t));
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

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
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
      const label = escapeHtml(alt || "image");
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
  return text;
}

function isMobilePreview() {
  return window.matchMedia("(max-width: 640px)").matches;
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
    if (path !== "/api/login" && path !== "/api/me") showLogin();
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
let AUTH = { auth_enabled: true, authenticated: false, username: null };

function showLogin() {
  const screen = $("#login-screen");
  if (screen) screen.classList.remove("hidden");
  AUTH.authenticated = false;
  updateAuthUI();
  // Move focus to the username field (dialog semantics).
  const uname = $("#login-username");
  if (uname && !uname.disabled) uname.focus();
}

function hideLogin() {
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
  const { ok, data } = await api("/api/me");
  if (ok && data) {
    AUTH = {
      auth_enabled: !!data.auth_enabled,
      authenticated: !!data.authenticated,
      username: data.username,
    };
    if (AUTH.auth_enabled && !AUTH.authenticated) {
      showLogin();
    } else {
      hideLogin();
    }
  } else {
    // /api/me failed (network / server error): fail closed, stay on login.
    AUTH = { auth_enabled: true, authenticated: false, username: null };
    showLogin();
  }
  return AUTH.authenticated;
}

async function onLoginSubmit(e) {
  e.preventDefault();
  const err = $("#login-error");
  err.classList.add("hidden");
  const submit = $("#login-submit");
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
  AUTH.username = data && data.username;
  $("#login-password").value = "";
  hideLogin();
  showToast("Signed in", "ok");
  await boot();
}

async function onLogout() {
  await api("/api/logout", { method: "POST" });
  AUTH.authenticated = false;
  showLogin();
  showToast("Signed out", "info");
}

// ── Tabs ─────────────────────────────────────────────────────────────────
function initTabs() {
  const tabs = $$(".tab");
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
  $$(".tab").forEach((t) => {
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
  document.title = `memory — ${name.charAt(0).toUpperCase() + name.slice(1)}`;
  syncChromeMetrics();
  if (name === "dashboard") loadDashboard();
  if (name === "configure") loadConfigTab();
  if (name === "memories") loadMemories();
  if (name === "tokens") loadTokens();
  if (name === "audit") loadAudit();
  if (name === "skill") loadSkillTab();
  if (name === "help") {
    const ex = $("#help-token-example");
    if (ex) {
      ex.textContent =
        `curl -H "Authorization: Bearer mem_…" \\\n  "http://${window.location.host}/api/memories?q=search"`;
    }
  }
  // Reflect overflow-menu state (Skill/Help live behind "More" on small screens).
  const moreBtn = $("#tabs-more");
  const moreMenu = $("#tabs-more-menu");
  if (moreBtn) {
    moreBtn.classList.toggle("tab--active", name === "skill" || name === "help");
    moreBtn.setAttribute("aria-expanded", "false");
  }
  if (moreMenu) moreMenu.hidden = true;
  updateMenuActive(name);
  // Keep the URL in sync (don't re-route when we're already handling a hash).
  if (!isRouting) setRoute(name, null, {}, { replace: false });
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
    status.className = "mem-status muted";
  }

  const [promptRes, guideRes] = await Promise.all([
    api("/api/skill-prompt"),
    api("/api/guide"),
  ]);

  if (promptRes.ok && promptRes.data.prompt) {
    skillPromptCache = promptRes.data.prompt;
    if (body) body.textContent = skillPromptCache;
  } else {
    skillPromptCache = "";
    if (body) body.textContent = `Could not load prompt: ${promptRes.error || "error"}`;
  }

  if (guideRes.ok && guideRes.data.guide) {
    renderSkillApiSummary(guideRes.data.guide);
  } else if (summary) {
    summary.textContent = guideRes.error || "Could not load API guide.";
  }
}

function renderSkillApiSummary(guide) {
  const el = $("#skill-api-summary");
  if (!el) return;
  const endpoints = guide.endpoints || [];
  const auth = guide.auth || {};
  const rows = endpoints
    .map((e) => {
      const authLabel = e.auth || "public";
      return `<tr>
        <td><code>${escapeHtml(e.method)}</code></td>
        <td><code>${escapeHtml(e.path)}</code></td>
        <td>${escapeHtml(authLabel)}</td>
        <td>${escapeHtml(e.use || "")}</td>
      </tr>`;
    })
    .join("");
  el.innerHTML = `
    <p><strong>Base URL:</strong> <code>${escapeHtml(guide.base_url || "")}</code></p>
    <p><strong>Auth:</strong> ${escapeHtml((auth.header || "Bearer token"))}</p>
    <p class="muted">${escapeHtml(guide.description || "")}</p>
    <div class="mem-table-wrap" style="max-height:none">
      <table class="mem-table">
        <thead><tr><th>method</th><th>path</th><th>auth</th><th>use</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
    <p class="muted" style="margin-top:10px">
      Full request/response examples:
      <a href="${escapeHtml(guide.openapi || "/openapi.json")}" target="_blank" rel="noopener">OpenAPI</a>
      ·
      <a href="${escapeHtml((guide.base_url || "") + "/api/guide")}" target="_blank" rel="noopener">/api/guide</a>
    </p>`;
}

async function onCopySkillPrompt() {
  const text = skillPromptCache || ($("#skill-prompt-body") || {}).textContent || "";
  const status = $("#skill-status");
  if (!text || text === "Loading…") {
    if (status) {
      status.textContent = "Nothing to copy yet.";
      status.className = "mem-status status-warn";
    }
    return;
  }
  const ok = await copyText(text);
  if (status) {
    status.textContent = ok ? "✓ Prompt copied — paste into your LLM or skill file." : "Could not copy.";
    status.className = ok ? "mem-status status-ok" : "mem-status status-err";
  }
  showToast(ok ? "Skill prompt copied" : "Copy failed", ok ? "ok" : "err");
}

async function onCopyGuideUrl() {
  const url = `${window.location.origin}/api/guide`;
  const ok = await copyText(url);
  const status = $("#skill-status");
  if (status) {
    status.textContent = ok ? `✓ Copied ${url}` : "Could not copy URL.";
    status.className = ok ? "mem-status status-ok" : "mem-status status-err";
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

function tokenActionButtons(t, container) {
  if (t.status === "active") {
    const rev = document.createElement("button");
    rev.type = "button";
    rev.className = "btn btn--ghost btn--xs";
    rev.textContent = "Revoke";
    rev.addEventListener("click", (e) => {
      e.stopPropagation();
      onRevokeToken(t.id, t.name);
    });
    container.appendChild(rev);
  }
  const del = document.createElement("button");
  del.type = "button";
  del.className = "btn btn--danger btn--xs";
  del.textContent = "Delete";
  del.addEventListener("click", (e) => {
    e.stopPropagation();
    onDeleteToken(t.id, t.name);
  });
  container.appendChild(del);
}

async function loadTokens() {
  const tbody = $("#tok-tbody");
  const cardList = $("#tok-list");
  if (tbody) tbody.innerHTML = `<tr><td colspan="7" class="muted">Loading…</td></tr>`;
  if (cardList) cardList.innerHTML = `<p class="muted small empty-inline">Loading…</p>`;
  const host = window.location.host || "HOST:8080";
  const example = $("#tok-usage-example");
  if (example) {
    example.textContent =
      `curl -H "Authorization: Bearer mem_…" \\\n  "http://${host}/api/memories?q=search"`;
  }
  const { ok, data, error } = await api("/api/tokens");
  if (!ok) {
    if (tbody) tbody.innerHTML = `<tr><td colspan="7" class="status-err">✗ ${escapeHtml(error || "Failed to load")}</td></tr>`;
    if (cardList) cardList.innerHTML = `<p class="status-err empty-inline">✗ ${escapeHtml(error || "Failed")}</p>`;
    return;
  }
  const tokens = data.tokens || [];
  if (!tokens.length) {
    if (tbody) tbody.innerHTML = `<tr><td colspan="7" class="muted">No tokens yet — create one above.</td></tr>`;
    if (cardList) {
      cardList.innerHTML = `<div class="empty-state"><div class="empty-state-title">No tokens yet</div>
        <div class="empty-state-desc">Create one above for LLM / script access.</div></div>`;
    }
    return;
  }
  if (tbody) tbody.innerHTML = "";
  if (cardList) cardList.innerHTML = "";
  tokens.forEach((t) => {
    const last =
      t.last_used_at
        ? `${fmtTs(t.last_used_at)}${t.last_used_ip ? ` @ ${t.last_used_ip}` : ""}`
        : "never";
    const scopes = (t.scopes || []).map((s) => `<span class="chip chip-idle">${escapeHtml(s)}</span>`).join(" ");
    const statusClass =
      t.status === "active" ? "chip-ok" : t.status === "expired" ? "chip-warn" : "chip-fail";

    if (tbody) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${escapeHtml(t.name)}</td>
        <td><code class="small">${escapeHtml(t.token_prefix || "")}</code></td>
        <td class="tok-scopes">${scopes}</td>
        <td>${t.expires_at ? fmtTs(t.expires_at) : "never"}</td>
        <td class="small">${escapeHtml(last)}</td>
        <td><span class="chip ${statusClass}">${escapeHtml(t.status)}</span></td>
        <td class="tok-actions"></td>`;
      tokenActionButtons(t, tr.querySelector(".tok-actions"));
      tbody.appendChild(tr);
    }

    if (cardList) {
      const card = document.createElement("div");
      card.className = "mem-card";
      card.style.cursor = "default";
      card.innerHTML = `
        <div class="mem-card-top">
          <strong>${escapeHtml(t.name)}</strong>
          <span class="chip ${statusClass}">${escapeHtml(t.status)}</span>
        </div>
        <div class="muted small"><code>${escapeHtml(t.token_prefix || "")}</code></div>
        <div class="mem-card-meta tok-scopes">${scopes}</div>
        <div class="muted small" style="margin-top:8px">Expires: ${t.expires_at ? fmtTs(t.expires_at) : "never"} · Last used: ${escapeHtml(last)}</div>
        <div class="tok-actions" style="margin-top:10px"></div>`;
      tokenActionButtons(t, card.querySelector(".tok-actions"));
      cardList.appendChild(card);
    }
  });
}

async function onCreateToken(e) {
  e.preventDefault();
  const status = $("#tok-form-status");
  const name = ($("#tok-name").value || "").trim();
  const preset = $("#tok-preset").value;
  const expVal = $("#tok-expiry").value;
  const ips = parseIpList($("#tok-ips").value);
  if (!name) {
    status.textContent = "Name is required.";
    status.className = "mem-status status-err";
    return;
  }
  const body = { name, preset, allowed_ips: ips };
  if (expVal !== "never") body.expires_in_days = parseInt(expVal, 10);
  status.textContent = "Creating…";
  status.className = "mem-status muted";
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
  showTokenSecret(data.token.token);
  loadTokens();
}

function showTokenSecret(plaintext) {
  const modal = $("#tok-secret-modal");
  const val = $("#tok-secret-value");
  const st = $("#tok-secret-status");
  if (!modal || !val) return;
  val.textContent = plaintext || "";
  if (st) st.textContent = "";
  modal.classList.remove("hidden");
}

function closeTokenSecret() {
  const modal = $("#tok-secret-modal");
  if (modal) modal.classList.add("hidden");
  const val = $("#tok-secret-value");
  if (val) val.textContent = "";
}

async function onCopyTokenSecret() {
  const text = ($("#tok-secret-value") || {}).textContent || "";
  const st = $("#tok-secret-status");
  if (!text) return;
  const ok = await copyText(text);
  if (st) {
    st.textContent = ok ? "Copied to clipboard." : "Could not copy — select and copy manually.";
    st.className = ok ? "mem-status status-ok" : "mem-status status-warn";
  }
  showToast(ok ? "Token copied" : "Copy failed", ok ? "ok" : "err");
}

async function onRevokeToken(id, name) {
  if (!confirm(`Revoke token “${name}”? Clients using it will get 401 immediately.`)) return;
  const { ok, error } = await api(`/api/tokens/${encodeURIComponent(id)}/revoke`, {
    method: "POST",
    body: {},
  });
  const status = $("#tok-form-status");
  if (status) {
    status.textContent = ok ? `✓ Revoked ${name}` : `✗ ${error}`;
    status.className = ok ? "mem-status status-ok" : "mem-status status-err";
  }
  showToast(ok ? `Revoked ${name}` : error || "Revoke failed", ok ? "ok" : "err");
  loadTokens();
}

async function onDeleteToken(id, name) {
  if (!confirm(`Permanently delete token “${name}”?`)) return;
  const { ok, error } = await api(`/api/tokens/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  const status = $("#tok-form-status");
  if (status) {
    status.textContent = ok ? `✓ Deleted ${name}` : `✗ ${error}`;
    status.className = ok ? "mem-status status-ok" : "mem-status status-err";
  }
  showToast(ok ? `Deleted ${name}` : error || "Delete failed", ok ? "ok" : "err");
  loadTokens();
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

async function loadAudit() {
  if (currentTab !== "audit") return;
  const tbody = $("#audit-tbody");
  const status = $("#audit-status");
  if (!tbody) return;
  const gen = ++auditLoadGen;
  tbody.innerHTML = `<tr><td colspan="8" class="muted">Loading…</td></tr>`;
  if (status) {
    status.textContent = "";
    status.className = "mem-status muted";
  }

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
    tbody.innerHTML = `<tr><td colspan="8" class="status-err">✗ ${escapeHtml(listRes.error)}</td></tr>`;
    renderAuditActors(actorsRes, []);
    return;
  }
  const data = listRes.data;
  if (data.enabled === false) {
    tbody.innerHTML =
      `<tr><td colspan="8" class="muted">${escapeHtml(data.message || "Audit requires MongoDB — not configured.")}</td></tr>`;
    auditTotal = 0;
    updateAuditPager();
    renderAuditActors(actorsRes, []);
    return;
  }

  auditTotal = data.total || 0;
  const rows = data.rows || [];
  renderAuditActors(actorsRes, rows);
  if (!rows.length) {
    tbody.innerHTML =
      `<tr><td colspan="8" class="muted">No audit events yet. Mutations and logins will appear here.</td></tr>`;
  } else {
    tbody.innerHTML = "";
    rows.forEach((r) => {
      const tr = document.createElement("tr");
      tr.innerHTML = auditRowHtml(r);
      tbody.appendChild(tr);
    });
  }
  updateAuditPager();
  if (status) {
    status.textContent =
      auditTotal === 0
        ? "No events in this window."
        : `Showing ${rows.length} of ${auditTotal} · 30-day retention`;
    status.className = "mem-status muted";
  }
}

function auditRowHtml(r) {
  const details = r.details || {};
  const detailText = Object.entries(details)
    .map(([k, v]) => `${k}=${Array.isArray(v) ? v.join(",") : String(v ?? "")}`)
    .join("  ");
  const resource = r.resource_type
    ? `${r.resource_type}${r.resource_id ? ":" + String(r.resource_id).slice(0, 14) : ""}`
    : "—";
  const kind = r.actor_kind === "token"
    ? `token${r.token_id ? ` ${r.token_id.slice(0, 12)}` : ""}`
    : (r.actor_kind || "");
  const outcome =
    r.outcome === "failure"
      ? `<span class="chip chip-fail">failure</span>`
      : `<span class="chip chip-ok">success</span>`;
  return `
    <td title="${escapeHtml(r.ts || "")}">${escapeHtml(relativeTime(r.ts))}</td>
    <td><strong>${escapeHtml(r.actor_name)}</strong></td>
    <td class="small">${escapeHtml(kind)}</td>
    <td><code class="small">${escapeHtml(r.action)}</code></td>
    <td class="small">${escapeHtml(resource)}</td>
    <td>${outcome}</td>
    <td class="small">${escapeHtml(r.ip || "—")}</td>
    <td class="small">${escapeHtml(detailText || "—")}</td>`;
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

  // Keep the active name filter even if that actor fell out of the summary.
  const cur = auditUser || sel.value || "";
  if (cur && !actors.some((a) => a.actor_name === cur)) {
    actors = [{ actor_name: cur, actor_kind: "", count: "?" }, ...actors];
  }

  // Rebuild with DOM APIs so option values are exact (no HTML-entity mismatches).
  sel.innerHTML = "";
  const allOpt = document.createElement("option");
  allOpt.value = "";
  allOpt.textContent = "all names";
  sel.appendChild(allOpt);
  actors.forEach((a) => {
    const name = a.actor_name == null ? "" : String(a.actor_name);
    if (!name) return;
    const o = document.createElement("option");
    o.value = name;
    o.textContent = `${name} (${a.count})`;
    if (name === cur) o.selected = true;
    sel.appendChild(o);
  });
  // Explicit restore (selected attribute alone is enough in most browsers).
  sel.value = cur;

  host.innerHTML = "";
  actors.slice(0, 8).forEach((a) => {
    const name = a.actor_name == null ? "" : String(a.actor_name);
    if (!name) return;
    const el = document.createElement("button");
    el.type = "button";
    el.className =
      "filter-chip audit-actor-chip" + (cur === name ? " is-active" : "");
    el.innerHTML = `${escapeHtml(name)} <span class="audit-chip-count">${escapeHtml(String(a.count))}</span>`;
    el.title = `Filter to ${name}`;
    el.addEventListener("click", () => {
      auditUser = cur === name ? "" : name;
      sel.value = auditUser;
      auditPage = 1;
      loadAudit();
    });
    host.appendChild(el);
  });
}

function updateAuditPager() {
  const info = $("#audit-page-info");
  const prev = $("#audit-page-prev");
  const next = $("#audit-page-next");
  const pages = auditTotal === 0 ? 1 : Math.max(1, Math.ceil(auditTotal / AUDIT_PAGE_SIZE));
  if (info) {
    info.textContent =
      auditTotal === 0 ? "No results" : `Page ${auditPage} of ${pages} · ${auditTotal} events`;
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
function buildFields() {
  const container = $("#creds-fields");
  container.innerHTML = "";
  let lastSection = "";
  SCHEMA.fields.forEach((f) => {
    if (f.section !== lastSection) {
      const title = document.createElement("div");
      title.className = "field-section-title";
      title.textContent = f.section;
      container.appendChild(title);
      lastSection = f.section;
    }

    const row = document.createElement("div");
    row.className = "field";
    row.dataset.attr = f.attr;

    const label = document.createElement("label");
    label.className = "field-label";
    label.htmlFor = `f-${f.attr}`;
    label.textContent = f.label;

    const control = document.createElement("div");
    control.className = "field-control";
    const input = document.createElement("input");
    input.id = `f-${f.attr}`;
    input.type = f.secret ? "password" : "text";
    input.dataset.attr = f.attr;
    input.dataset.secret = f.secret ? "1" : "0";
    if (f.attr === "r2_presign_ttl") {
      input.inputMode = "numeric";
      input.pattern = "[0-9]*";
      input.addEventListener("input", () => {
        if (input.value && !/^\d+$/.test(input.value)) input.value = input.value.replace(/\D/g, "");
      });
    }
    control.appendChild(input);

    const actions = document.createElement("div");
    actions.className = "field-actions";
    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn btn--ghost btn--xs";
    copyBtn.textContent = "Copy";
    copyBtn.addEventListener("click", () => onCopyField(f.attr));
    actions.appendChild(copyBtn);
    if (f.secret) {
      const eye = document.createElement("button");
      eye.type = "button";
      eye.className = "btn btn--ghost btn--xs";
      eye.textContent = "Show";
      eye.addEventListener("click", () => toggleRowSecret(input, eye));
      actions.appendChild(eye);
    }

    const help = document.createElement("div");
    help.className = "field-help";
    help.textContent = f.help;

    row.append(label, control, help, actions);
    container.appendChild(row);
  });
}

function toggleRowSecret(input, btn) {
  const showing = input.type === "text";
  input.type = showing ? "password" : "text";
  btn.textContent = showing ? "Show" : "Hide";
}

function setAllSecrets(show) {
  $$('input[data-secret="1"]').forEach((input) => {
    input.type = show ? "text" : "password";
    const row = input.closest(".field");
    const eye = row && row.querySelector(".field-actions button:last-child");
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
  $$(".field").forEach((row) => row.classList.remove("invalid"));
  const envToAttr = {
    MONGODB_URI: "mongodb_uri",
    R2_ACCOUNT_ID: "r2_account_id",
    R2_ACCESS_KEY_ID: "r2_access_key_id",
    R2_SECRET_ACCESS_KEY: "r2_secret_access_key",
  };
  (missingAttrs || []).forEach((env) => {
    const attr = envToAttr[env];
    if (attr) {
      const row = $(`.field[data-attr="${attr}"]`);
      if (row) row.classList.add("invalid");
    }
  });
}

function updateEndpointHint() {
  const accountId = getFieldValue("r2_account_id");
  const endpoint = getFieldValue("r2_endpoint");
  const hint = $("#endpoint-hint");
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
  const text = { idle: `${target} idle`, testing: `${target} testing…`, ok: `${target} ✓`, fail: `${target} ✗` }[state];
  chip.textContent = text;
  chip.className = `chip chip-${state}`;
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
    setStatus(`✗ ${error}`, "err");
    return;
  }

  let allOk = true;
  data.results.forEach((r) => {
    setChip(r.target, r.ok ? "ok" : "fail");
    setStatus(r.message, r.ok ? "ok" : "err", true);
    if (!r.ok) allOk = false;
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
async function loadDashboard() {
  const [statsRes, memRes, cfgRes, statusRes] = await Promise.all([
    api("/api/stats"),
    api("/api/memories?limit=5"),
    api("/api/config"),
    api("/api/status"),
  ]);

  if (cfgRes.ok && cfgRes.data) {
    const data = cfgRes.data;
    const el = $("#dash-config-status");
    let html = "";
    if (data.status_line) html += `<div>${escapeHtml(data.status_line)}</div>`;
    const chips = [];
    chips.push(`<span class="chip ${data.mongo_configured ? "chip-ok" : "chip-fail"}">mongo ${data.mongo_configured ? "✓" : "✗"}</span>`);
    chips.push(`<span class="chip ${data.r2_configured ? "chip-ok" : "chip-fail"}">r2 ${data.r2_configured ? "✓" : "✗"}</span>`);
    html += `<div class="chips" style="margin-top: 8px;">${chips.join(" ")}</div>`;
    el.innerHTML = html;
    updateCompleteness(data);
  } else {
    $("#dash-config-status").innerHTML = `<span class="status-warn">Could not load config.</span>`;
  }

  const health = $("#dash-health");
  if (health) {
    if (statusRes.ok && statusRes.data.status) {
      const s = statusRes.data.status;
      const pill = (name, ok, msg) =>
        `<span class="health-pill ${ok ? "health-pill--ok" : "health-pill--fail"}" title="${escapeHtml(msg || "")}">${escapeHtml(name)} ${ok ? "OK" : "fail"}</span>`;
      health.innerHTML =
        pill("Mongo", s.mongo && s.mongo.ok, s.mongo && s.mongo.message) +
        pill("R2", s.r2 && s.r2.ok, s.r2 && s.r2.message) +
        (s.public_base
          ? `<span class="health-pill" title="Public base"><a href="${escapeHtml(s.public_base)}" target="_blank" rel="noopener">${escapeHtml(s.public_base.replace(/^https?:\/\//, ""))}</a></span>`
          : "") +
        (s.webhook_configured ? `<span class="health-pill health-pill--ok">webhook on</span>` : "");
    } else {
      health.innerHTML = `<span class="muted small">${escapeHtml(statusRes.error || "Status unavailable")}</span>`;
    }
  }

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

function renderDashboardStats(stats, err) {
  const grid = $("#dash-stats");
  grid.innerHTML = "";
  const cards = [];
  const add = (value, label) => {
    const card = document.createElement("div");
    card.className = "stat-card";
    const v = document.createElement("div");
    v.className = "stat-value";
    v.textContent = String(value);
    const l = document.createElement("div");
    l.className = "stat-label";
    l.textContent = label;
    card.append(v, l);
    grid.appendChild(card);
  };
  if (!stats) {
    add("—", err ? "Not configured" : "Total");
    return;
  }
  add(stats.total, "Total Memories");
  const byType = stats.by_type || {};
  const order = ["note", "decision", "task", "fact", "reference", "code", "preference", "conversation"];
  order.forEach((t) => {
    if (byType[t]) add(byType[t], `${t}s`);
  });
  if (!grid.children.length) add(0, "Total Memories");
}

function memoryCardEl(r, { selected = false, bulk = true } = {}) {
  const wrap = document.createElement("div");
  wrap.className = "mem-card" + (selected ? " is-selected" : "");
  wrap.dataset.id = r.id || "";
  wrap.setAttribute("role", "option");
  wrap.setAttribute("aria-selected", selected ? "true" : "false");
  const type = r.type || "note";
  const title = r.title || r.snippet || "(untitled)";
  const snippet = r.snippet && r.title ? r.snippet : "";
  const when = relativeTime(r.updated_at || r.created_at);
  const tags = (r.tags || []).slice(0, 4);
  const checked = selectedMemIds.has(r.id) ? "checked" : "";
  const q = (($("#mem-query") || {}).value || "").trim();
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
    <div class="mem-card-title">${highlightEscaped(title, q)}</div>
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
      <button type="button" role="menuitem" data-action="delete" class="danger">Delete</button>
    </div>`;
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
  if (action === "edit" || action === "delete") {
    await selectMemory(id);
    if (action === "edit") onEditMemory();
    else onDeleteMemory();
    return;
  }
}

function updateBulkDeleteBtn() {
  const btn = $("#mem-bulk-delete");
  if (!btn) return;
  btn.disabled = selectedMemIds.size === 0;
  btn.textContent = selectedMemIds.size
    ? `Delete selected (${selectedMemIds.size})`
    : "Delete selected";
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
    const card = memoryCardEl(r, { bulk: false });
    card.style.cursor = "pointer";
    card.addEventListener("click", () => {
      activateTab("memories");
      selectMemory(r.id);
    });
    wrap.appendChild(card);
  });
}

function renderDashboardActivity(rows) {
  const list = $("#dash-activity");
  list.innerHTML = "";
  if (!rows.length) {
    list.innerHTML = `<p class="muted small">No recent activity.</p>`;
    return;
  }
  rows.slice(0, 5).forEach((r) => {
    const item = document.createElement("div");
    item.className = "activity-item";
    const icon = document.createElement("div");
    icon.className = `activity-icon badge badge--${escapeHtml(r.type || "note")}`;
    icon.textContent = (r.type || "n").slice(0, 1).toUpperCase();
    const content = document.createElement("div");
    content.className = "activity-content";
    const title = document.createElement("div");
    title.className = "activity-title";
    title.textContent = r.title || r.snippet || "(untitled)";
    const time = document.createElement("div");
    time.className = "activity-time";
    time.textContent = relativeTime(r.updated_at || r.created_at);
    content.append(title, time);
    item.append(icon, content);
    item.style.cursor = "pointer";
    item.addEventListener("click", () => {
      activateTab("memories");
      selectMemory(r.id);
    });
    list.appendChild(item);
  });
}

// ── Memories tab ─────────────────────────────────────────────────────────
function populateMemoryFilters() {
  const fill = (sel, values, defaultVal) => {
    if (!sel) return;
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
  };
  fill($("#mem-type"), SCHEMA.types, "all");
  fill($("#mem-scope"), SCHEMA.scopes, "all");
  fill($("#store-type"), SCHEMA.types, "note");
  fill($("#store-scope"), SCHEMA.scopes, SCHEMA.defaults.default_scope || "global");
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
  host.innerHTML = "";
  chips.forEach((c) => {
    const el = document.createElement("span");
    el.className = "filter-chip";
    el.innerHTML = `${escapeHtml(c.label)} <button type="button" aria-label="Clear ${escapeHtml(c.key)}">×</button>`;
    el.querySelector("button").addEventListener("click", () => {
      if (c.key === "q") $("#mem-query").value = "";
      if (c.key === "type") $("#mem-type").value = "all";
      if (c.key === "scope") $("#mem-scope").value = "all";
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
  loadMemories({ keepSelection: false });
}

async function loadMemories(opts = {}) {
  if (currentTab !== "memories") return;
  const query = $("#mem-query").value.trim();
  const type = $("#mem-type").value;
  const scope = $("#mem-scope").value;
  const days = ($("#mem-days") || {}).value || "";
  const agent = (($("#mem-agent") || {}).value || "").trim();
  const sizeEl = $("#mem-page-size");
  memPageSize = parseInt((sizeEl && sizeEl.value) || "20", 10) || 20;
  if (memPage < 1) memPage = 1;

  $("#mem-progress").classList.remove("hidden");
  $("#mem-refresh").disabled = true;
  setMemStatus("Loading…", "dim");
  updateFilterChips();

  const list = $("#mem-list");
  if (list) {
    list.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>`;
  }

  const params = new URLSearchParams();
  if (query) params.set("q", query);
  if (type && type !== "all") params.set("type", type);
  if (scope && scope !== "all") params.set("scope", scope);
  if (days) params.set("days", days);
  if (agent) params.set("agent", agent);
  params.set("limit", String(memPageSize));
  params.set("page", String(memPage));

  const { ok, data, error } = await api(`/api/memories?${params}`);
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
  memPage = data.page || memPage;
  memPageSize = data.page_size || memPageSize;
  memTotalPages = data.total_pages || Math.max(1, Math.ceil(memTotal / memPageSize) || 1);

  // If filters shrank the result set past current page, jump back.
  if (memPage > memTotalPages && memTotalPages >= 1) {
    memPage = memTotalPages;
    if (memTotal > 0) {
      loadMemories(opts);
      return;
    }
  }

  renderMemoryRows(memoryRowsCache);
  updatePager();
  const shown = memoryRowsCache.length;
  setMemStatus(
    memTotal === 0
      ? "No memories."
      : `Showing ${shown} of ${memTotal} · page ${memPage}/${memTotalPages}`,
    "info"
  );
  if (!opts.keepSelection) {
    // clear selection only when page changes intentionally — caller controls
  }
}

function renderMemoryRows(rows) {
  const list = $("#mem-list");
  if (!list) return;
  list.innerHTML = "";
  if (!rows.length) {
    const q = (($("#mem-query") || {}).value || "").trim();
    const type = (($("#mem-type") || {}).value || "all");
    const scope = (($("#mem-scope") || {}).value || "all");
    const hasFilters = !!q || (type && type !== "all") || (scope && scope !== "all");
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
    card.addEventListener("click", (e) => {
      if (e.target && e.target.classList && e.target.classList.contains("mem-card-check")) return;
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
    setRoute("memories", id, parseHash().params, { replace: false });
  }
  ["mem-delete", "mem-edit", "mem-download"].forEach((sid) => {
    const el = $(`#${sid}`);
    if (el) el.disabled = false;
  });

  $$(".mem-list .mem-card").forEach((c) => {
    const on = c.dataset.id === id;
    c.classList.toggle("is-selected", on);
    c.setAttribute("aria-selected", on ? "true" : "false");
  });

  const detail = $("#mem-detail");
  const meta = $("#mem-detail-meta");
  detail.classList.add("muted");
  detail.textContent = "Loading content…";
  if (meta) meta.textContent = "Loading…";

  if (isMobilePreview()) openMemoryPreview();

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

  if (meta) {
    meta.innerHTML = "";
    const type = doc.type || "note";
    meta.innerHTML = `
      <span class="badge badge--${escapeHtml(type)}">${escapeHtml(type)}</span>
      ${doc.scope ? `<span class="chip chip-idle">${escapeHtml(doc.scope)}</span>` : ""}
      <span class="muted">${escapeHtml(relativeTime(doc.updated_at || doc.created_at))}</span>
      <code class="small">${escapeHtml(String(doc.id || id).slice(0, 16))}</code>`;
  }

  previewMode = "rendered";
  const rawToggle = $("#mem-raw-toggle");
  if (rawToggle) {
    rawToggle.dataset.raw = "false";
    rawToggle.textContent = "Raw";
    rawToggle.disabled = !doc.content;
  }
  refreshDetailActions();
  renderMemoryDetail();
  loadRelated(id);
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
  host.innerHTML = `<div class="mem-related-title">Related</div>` + rows
    .map((r) => `<button type="button" class="mem-related-item" data-id="${escapeHtml(r.id)}" title="${escapeHtml(r.title || r.snippet || "")}">${escapeHtml(r.title || r.snippet || "(untitled)")}</button>`)
    .join("");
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
  if (metaBtn) metaBtn.setAttribute("aria-expanded", metaCollapsed ? "false" : "true");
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
  if ($("#mem-detail-meta")) $("#mem-detail-meta").textContent = "Select a memory to preview.";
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
  const detail = $("#mem-detail");
  const meta = $("#mem-detail-meta");
  if (!wrap || !ta || !selectedMemoryDoc) return;
  ta.value = selectedMemoryDoc.content || "";
  wrap.classList.remove("hidden");
  if (detail) detail.classList.add("hidden");
  if (meta) meta.classList.add("hidden");
  ["mem-copy-id", "mem-copy-content", "mem-raw-toggle", "mem-download", "mem-delete"].forEach((id) => {
    const el = $(`#${id}`);
    if (el) el.disabled = true;
  });
  ta.focus();
}

function cancelInlineEdit() {
  const wrap = $("#mem-inline-edit-wrap");
  const detail = $("#mem-detail");
  const meta = $("#mem-detail-meta");
  if (wrap) wrap.classList.add("hidden");
  if (detail) detail.classList.remove("hidden");
  if (meta) meta.classList.remove("hidden");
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
  ["mem-raw-toggle", "mem-download"].forEach((id) => {
    const el = $(`#${id}`);
    if (el) el.disabled = !(has && selectedMemoryDoc.content);
  });
  const del = $("#mem-delete");
  if (del) del.disabled = !has;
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
  const md = data.markdown || "";
  const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${selectedMemoryId}.md`;
  a.click();
  URL.revokeObjectURL(a.href);
  showToast("Download started", "ok");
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
  $("#logout-btn").addEventListener("click", onLogout);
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

  // Load schema first, then build the form.
  const schemaRes = await api("/api/schema");
  if (schemaRes.ok) SCHEMA = schemaRes.data;
  buildFields();
  populateMemoryFilters();

  // Configure interactions.
  $("#creds-form").addEventListener("submit", onSave);
  $("#save-and-test").addEventListener("click", onSaveAndTest);
  $("#reload-creds").addEventListener("click", loadCredsValues);
  $("#show-secrets").addEventListener("change", (e) => setAllSecrets(e.target.checked));
  $("#copy-config-path").addEventListener("click", onCopyConfigPath);
  $("#open-config").addEventListener("click", onOpenConfig);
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
  const resetAndLoad = () => {
    memPage = 1;
    selectedMemIds.clear();
    loadMemories();
  };
  $("#mem-refresh").addEventListener("click", () => loadMemories());
  const filtersToggle = $("#mem-filters-toggle");
  if (filtersToggle) {
    filtersToggle.addEventListener("click", () => {
      const wrap = $("#mem-filters");
      const open = wrap && wrap.classList.toggle("open");
      filtersToggle.setAttribute("aria-expanded", open ? "true" : "false");
      filtersToggle.textContent = open ? "Hide filters" : "Filters";
    });
  }
  $("#mem-query").addEventListener("input", debounce(resetAndLoad, 400));
  $("#mem-query").addEventListener("keydown", (e) => {
    if (e.key === "Enter") resetAndLoad();
  });
  $("#mem-type").addEventListener("change", resetAndLoad);
  $("#mem-scope").addEventListener("change", resetAndLoad);
  if ($("#mem-days")) $("#mem-days").addEventListener("change", resetAndLoad);
  if ($("#mem-agent")) $("#mem-agent").addEventListener("change", resetAndLoad);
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
  $("#mem-copy-id").addEventListener("click", onCopyMemId);
  $("#mem-copy-content").addEventListener("click", onCopyMemContent);
  if ($("#mem-edit")) $("#mem-edit").addEventListener("click", onEditMemory);
  if ($("#mem-download")) $("#mem-download").addEventListener("click", onDownloadMemory);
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
  if ($("#mem-back")) $("#mem-back").addEventListener("click", closeMemoryPreview);
  if ($("#store-content")) {
    $("#store-content").addEventListener("input", debounce(updateStorePreview, 120));
  }
  if ($("#tok-preset")) {
    $("#tok-preset").addEventListener("change", () => {
      const p = $("#tok-preset").value;
      const name = $("#tok-name");
      if (!name || name.value.trim()) return;
      if (["claude", "cursor", "codex", "copilot"].includes(p)) name.value = p;
      if (p === "agent_full") name.value = "agent";
    });
  }

  // Dashboard quick actions.
  $("#store-memory-btn").addEventListener("click", openStoreModal);
  $("#mem-store-btn").addEventListener("click", openStoreModal);
  $("#test-connections-btn").addEventListener("click", () => {
    activateTab("configure");
    runTest("all");
  });
  $("#browse-memories-btn").addEventListener("click", () => activateTab("memories"));

  // API tokens.
  $("#tok-form").addEventListener("submit", onCreateToken);
  $("#tok-refresh").addEventListener("click", loadTokens);
  $("#tok-copy-secret").addEventListener("click", onCopyTokenSecret);
  $$("[data-close-tok-secret]").forEach((el) =>
    el.addEventListener("click", closeTokenSecret)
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

  // Populate current values + global status, then honour the URL hash
  // (auto-loads the Memories first page, a memory id, filters, etc.).
  await loadCredsValues();
  routeFromHash();
}

document.addEventListener("DOMContentLoaded", init);
