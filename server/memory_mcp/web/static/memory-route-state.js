/* Pure URL state helpers for the Memories route. Loaded before app.js.
 *
 * The `#/memories/:id?…` hash is the source of truth for the Memories list
 * context. `parse` / `serialize` round-trip it; `toApiParams` bridges it to
 * `/api/memories`; `contextKey` identifies the result context so callers can
 * drop bulk selection when it changes. No DOM access — safe to unit-test in Node.
 */
(function attachMemoryRouteState(root) {
  "use strict";

  const DEFAULTS = Object.freeze({
    workspace: "",
    tags: Object.freeze([]),
    tag_match: "any",
    status: "active",
    mode: "hybrid",
    sort: "",
    view: "",
    layout: "list",
    q: "",
    type: "all",
    scope: "all",
    days: "",
    agent: "",
    page: 1,
    page_size: 20,
    extras: Object.freeze([]),
  });
  // Keys owned by this module; anything else is preserved verbatim in `extras`.
  // `tag` is the legacy/API spelling and is normalised to repeated `tags`.
  const KNOWN_KEYS = new Set([
    "workspace", "tags", "tag", "tag_match", "status", "mode", "sort",
    "view", "layout", "q", "type", "scope", "days", "agent", "page",
    "page_size",
  ]);
  const STATES = new Set(["active", "archived", "all"]);
  const MODES = new Set(["hybrid", "keyword", "semantic"]);
  const TAG_MATCHES = new Set(["any", "all"]);
  const LAYOUTS = new Set(["list", "graph"]);
  const DAYS = new Set(["1", "7", "30"]);
  const PAGE_SIZES = new Set([10, 20, 50, 100]);
  const SORT_RE = /^[a-zA-Z0-9_-]{1,64}$/;
  const VIEW_RE = /^[a-zA-Z0-9._:-]{1,128}$/;
  const MAX_PAGE = 100000;

  function bounded(value, max) {
    return String(value == null ? "" : value).trim().slice(0, max);
  }

  function enumValue(value, allowed, fallback) {
    const candidate = bounded(value, 32).toLowerCase();
    return allowed.has(candidate) ? candidate : fallback;
  }

  function patterned(value, re) {
    const candidate = String(value == null ? "" : value);
    return re.test(candidate) ? candidate : "";
  }

  function positiveInt(value, fallback, max) {
    const text = String(value == null ? "" : value).trim();
    if (!/^\d+$/.test(text)) return fallback;
    const candidate = Number.parseInt(text, 10);
    return Number.isSafeInteger(candidate) && candidate >= 1
      ? Math.min(candidate, max)
      : fallback;
  }

  function pageSize(value) {
    const size = positiveInt(value, DEFAULTS.page_size, 1000);
    return PAGE_SIZES.has(size) ? size : DEFAULTS.page_size;
  }

  function cleanTags(values) {
    const tags = [];
    const seen = new Set();
    (Array.isArray(values) ? values : []).forEach((value) => {
      const tag = bounded(value, 120);
      if (tag && !seen.has(tag)) {
        tags.push(tag);
        seen.add(tag);
      }
    });
    return tags;
  }

  function cleanExtras(values) {
    const extras = [];
    (Array.isArray(values) ? values : []).forEach((pair) => {
      if (!Array.isArray(pair) || pair.length < 2) return;
      const key = bounded(pair[0], 80);
      if (key && !KNOWN_KEYS.has(key)) extras.push([key, bounded(pair[1], 500)]);
    });
    return extras;
  }

  /** Normalise any partial state object to a complete, validated state. */
  function normalize(state = {}) {
    const value = { ...DEFAULTS, ...(state || {}) };
    return {
      workspace: bounded(value.workspace, 120),
      tags: cleanTags(value.tags),
      tag_match: enumValue(value.tag_match, TAG_MATCHES, DEFAULTS.tag_match),
      status: enumValue(value.status, STATES, DEFAULTS.status),
      mode: enumValue(value.mode, MODES, DEFAULTS.mode),
      sort: patterned(value.sort, SORT_RE),
      view: patterned(value.view, VIEW_RE),
      layout: enumValue(value.layout, LAYOUTS, DEFAULTS.layout),
      q: bounded(value.q, 500),
      type: bounded(value.type, 64) || DEFAULTS.type,
      scope: bounded(value.scope, 64) || DEFAULTS.scope,
      days: DAYS.has(String(value.days)) ? String(value.days) : "",
      agent: bounded(value.agent, 120),
      page: positiveInt(value.page, DEFAULTS.page, MAX_PAGE),
      page_size: pageSize(value.page_size),
      extras: cleanExtras(value.extras),
    };
  }

  /** Parse a query string / URLSearchParams into a normalised state. */
  function parse(input) {
    const params = input instanceof URLSearchParams
      ? input
      : new URLSearchParams(String(input || "").replace(/^\?/, ""));
    const extras = [];
    for (const [key, value] of params.entries()) {
      if (!KNOWN_KEYS.has(key)) extras.push([key, value]);
    }
    return normalize({
      workspace: params.get("workspace"),
      tags: params.has("tags") ? params.getAll("tags") : params.getAll("tag"),
      tag_match: params.get("tag_match"),
      status: params.get("status"),
      mode: params.get("mode"),
      sort: params.get("sort"),
      view: params.get("view"),
      layout: params.get("layout"),
      q: params.get("q"),
      type: params.get("type"),
      scope: params.get("scope"),
      days: params.get("days"),
      agent: params.get("agent"),
      page: params.get("page"),
      page_size: params.get("page_size"),
      extras,
    });
  }

  /** Serialise state to URLSearchParams with stable key order; defaults omitted. */
  function serialize(state = {}) {
    const value = normalize(state);
    const params = new URLSearchParams();
    if (value.workspace) params.set("workspace", value.workspace);
    value.tags.forEach((tag) => params.append("tags", tag));
    if (value.tag_match !== DEFAULTS.tag_match) params.set("tag_match", value.tag_match);
    if (value.status !== DEFAULTS.status) params.set("status", value.status);
    if (value.mode !== DEFAULTS.mode) params.set("mode", value.mode);
    if (value.sort) params.set("sort", value.sort);
    if (value.view) params.set("view", value.view);
    if (value.layout !== DEFAULTS.layout) params.set("layout", value.layout);
    if (value.q) params.set("q", value.q);
    if (value.type !== DEFAULTS.type) params.set("type", value.type);
    if (value.scope !== DEFAULTS.scope) params.set("scope", value.scope);
    if (value.days) params.set("days", value.days);
    if (value.agent) params.set("agent", value.agent);
    if (value.page > 1) params.set("page", String(value.page));
    if (value.page_size !== DEFAULTS.page_size) params.set("page_size", String(value.page_size));
    value.extras.forEach(([key, val]) => params.append(key, val));
    return params;
  }

  /**
   * Map state to `/api/memories` query params. Only fields the server already
   * supports are sent; `sort`, `view`, and `layout` are route-only for now.
   */
  function toApiParams(state = {}) {
    const value = normalize(state);
    const params = new URLSearchParams();
    if (value.q) params.set("q", value.q);
    if (value.type !== "all") params.set("type", value.type);
    if (value.scope !== "all") params.set("scope", value.scope);
    if (value.days) params.set("days", value.days);
    if (value.agent) params.set("agent", value.agent);
    if (value.workspace) params.set("workspace", value.workspace);
    value.tags.forEach((tag) => params.append("tag", tag));
    if (value.tags.length && value.tag_match !== DEFAULTS.tag_match) {
      params.set("tag_match", value.tag_match);
    }
    params.set("status", value.status);
    params.set("mode", value.mode);
    params.set("limit", String(value.page_size));
    params.set("page", String(value.page));
    return params;
  }

  /** Split a location hash (`#/memories/abc?x=1`) into tab, id, and query. */
  function splitHash(hash) {
    let h = String(hash || "").replace(/^#/, "");
    if (h.startsWith("/")) h = h.slice(1);
    const qIndex = h.indexOf("?");
    const path = qIndex >= 0 ? h.slice(0, qIndex) : h;
    const query = qIndex >= 0 ? h.slice(qIndex + 1) : "";
    const parts = path.split("/").filter(Boolean);
    let id = null;
    if (parts[1]) {
      try { id = decodeURIComponent(parts[1]); } catch (_) { id = parts[1]; }
    }
    return { tab: parts[0] || "dashboard", id, search: new URLSearchParams(query) };
  }

  /** Build `#/memories[/id][?…]` from state. */
  function toHash(state = {}, id = null) {
    const qs = serialize(state).toString();
    const path = id ? `memories/${encodeURIComponent(id)}` : "memories";
    return `#/${path}${qs ? "?" + qs : ""}`;
  }

  /**
   * Identity of the result set. Bulk selection is only valid within one
   * context; `layout` and `extras` are presentation-only and excluded.
   */
  function contextKey(state = {}) {
    const value = normalize(state);
    return JSON.stringify([
      value.workspace, value.tags, value.tag_match, value.status, value.mode,
      value.sort, value.view, value.q, value.type, value.scope, value.days,
      value.agent, value.page, value.page_size,
    ]);
  }

  root.MemoryRouteState = Object.freeze({
    DEFAULTS, normalize, parse, serialize, toApiParams, splitHash, toHash, contextKey,
  });
})(typeof window === "undefined" ? globalThis : window);
