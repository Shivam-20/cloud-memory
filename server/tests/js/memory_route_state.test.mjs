// Behaviour tests for the pure Memories route-state helper.
// Run: node --test server/tests/js/
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
require(path.join(here, "..", "..", "memory_mcp", "web", "static", "memory-route-state.js"));
const RS = globalThis.MemoryRouteState;

test("defaults serialise to an empty query", () => {
  assert.equal(RS.serialize({}).toString(), "");
  assert.deepEqual(RS.parse(""), RS.normalize({}));
});

test("full state round-trips with stable key order and repeated tags", () => {
  const state = RS.normalize({
    workspace: "proj-a",
    tags: ["alpha", "beta gamma", "c&d"],
    tag_match: "all",
    status: "archived",
    mode: "semantic",
    sort: "updated_desc",
    view: "view:123",
    layout: "graph",
    q: "hello world",
    type: "decision",
    scope: "project",
    days: "7",
    agent: "pi",
    page: 3,
    page_size: 50,
    extras: [["utm", "x"]],
  });
  const qs = RS.serialize(state).toString();
  assert.equal(
    qs,
    "workspace=proj-a&tags=alpha&tags=beta+gamma&tags=c%26d&tag_match=all&status=archived" +
      "&mode=semantic&sort=updated_desc&view=view%3A123&layout=graph&q=hello+world" +
      "&type=decision&scope=project&days=7&agent=pi&page=3&page_size=50&utm=x",
  );
  assert.deepEqual(RS.parse(qs), state);
  // Re-serialising the parse is identical (idempotent).
  assert.equal(RS.serialize(RS.parse(qs)).toString(), qs);
});

test("legacy routes keep working", () => {
  const s = RS.parse("?q=foo&type=note&scope=global&days=30&agent=claude&page_size=10");
  assert.equal(s.q, "foo");
  assert.equal(s.type, "note");
  assert.equal(s.scope, "global");
  assert.equal(s.days, "30");
  assert.equal(s.agent, "claude");
  assert.equal(s.page_size, 10);
  assert.equal(s.status, "active");
  // Legacy singular `tag` is accepted and canonicalised to `tags`.
  const t = RS.parse("tag=a&tag=b");
  assert.deepEqual(t.tags, ["a", "b"]);
  assert.equal(RS.serialize(t).toString(), "tags=a&tags=b");
});

test("invalid / unsafe values fail closed to defaults and are not emitted", () => {
  const s = RS.parse(
    "status=deleted&mode=magic&tag_match=some&layout=3d&sort=%3Cscript%3E&view=a%20b" +
      "&days=999&page=-4&page_size=7",
  );
  assert.equal(s.status, "active");
  assert.equal(s.mode, "hybrid");
  assert.equal(s.tag_match, "any");
  assert.equal(s.layout, "list");
  assert.equal(s.sort, "");
  assert.equal(s.view, "");
  assert.equal(s.days, "");
  assert.equal(s.page, 1);
  assert.equal(s.page_size, 20);
  assert.equal(RS.serialize(s).toString(), "");
  assert.equal(RS.parse("page=2abc").page, 1);
  assert.equal(RS.parse("page=999999999").page, 100000);
  // serialize() itself never writes empty keys for invalid input.
  assert.equal(RS.serialize({ sort: "bad sort", view: "x y", days: "5" }).toString(), "");
});

test("tags are trimmed, de-duplicated and empties dropped", () => {
  const s = RS.parse("tags=%20a%20&tags=a&tags=&tags=b");
  assert.deepEqual(s.tags, ["a", "b"]);
});

test("unknown params survive including duplicates", () => {
  const s = RS.parse("foo=1&foo=2&q=x");
  assert.deepEqual(s.extras, [["foo", "1"], ["foo", "2"]]);
  assert.equal(RS.serialize(s).toString(), "q=x&foo=1&foo=2");
});

test("toApiParams bridges route state to /api/memories", () => {
  const api = RS.toApiParams(
    RS.parse("workspace=w1&tags=a&tags=b&tag_match=all&status=all&mode=keyword&q=z" +
      "&sort=s&view=v&layout=graph&page=2&page_size=50"),
  );
  assert.deepEqual(api.getAll("tag"), ["a", "b"]);
  assert.equal(api.get("tag_match"), "all");
  assert.equal(api.get("workspace"), "w1");
  assert.equal(api.get("status"), "all");
  assert.equal(api.get("mode"), "keyword");
  assert.equal(api.get("q"), "z");
  assert.equal(api.get("limit"), "50");
  assert.equal(api.get("page"), "2");
  // Route-only state never reaches the API.
  for (const k of ["sort", "view", "layout", "tags", "page_size"]) assert.equal(api.has(k), false, k);
  // Defaults: no type/scope/tag filters, tag_match omitted without tags.
  const d = RS.toApiParams({ tag_match: "all" });
  assert.equal(d.toString(), "status=active&mode=hybrid&limit=20&page=1");
});

test("splitHash/toHash preserve repeated keys and ids", () => {
  const h = RS.toHash(RS.parse("tags=a&tags=b&page=2"), "abc123");
  assert.equal(h, "#/memories/abc123?tags=a&tags=b&page=2");
  const { tab, id, search } = RS.splitHash(h);
  assert.equal(tab, "memories");
  assert.equal(id, "abc123");
  assert.deepEqual(search.getAll("tags"), ["a", "b"]);
  assert.equal(RS.toHash({}), "#/memories");
  assert.equal(RS.splitHash("").tab, "dashboard");
  assert.equal(RS.splitHash("#/memories?q=a?b").search.get("q"), "a?b");
});

test("contextKey changes on result-context changes only", () => {
  const base = RS.parse("workspace=w&q=x&page=2");
  const k = RS.contextKey(base);
  assert.equal(RS.contextKey({ ...base, layout: "graph" }), k, "layout is presentation-only");
  assert.equal(RS.contextKey({ ...base, extras: [["a", "b"]] }), k, "extras ignored");
  const changes = {
    workspace: "w2", tags: ["t"], tag_match: "all", status: "archived", mode: "keyword",
    sort: "s", view: "v", q: "y", type: "note", scope: "global", days: "1",
    agent: "a", page: 3, page_size: 50,
  };
  for (const [key, val] of Object.entries(changes)) {
    assert.notEqual(RS.contextKey({ ...base, [key]: val }), k, key);
  }
});
