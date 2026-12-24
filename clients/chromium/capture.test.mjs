import { test } from "node:test";
import assert from "node:assert/strict";
import { cleanURL, admission, submit, redact } from "./capture.mjs";

test("restricted pages and URL sanitization", () => {
  assert.throws(() => cleanURL("chrome://settings"));
  assert.equal(cleanURL("https://u:p@example.org/path?q=1#secret"), "https://example.org/path");
});

test("block and redact credentials", () => {
  assert.throws(() => admission("password =\n abcde1234"));
  admission(redact("password = abcde1234"));
});

test("offline retry uses same id, duplicate click shares request, expired token", async () => {
  const ids = [];
  const fetcher = async (url, opts) => {
    ids.push(JSON.parse(opts.body).request_id);
    if (ids.length === 1) throw Error("offline");
    return {status: 401, ok: false};
  };
  const retry = submit(fetcher, "https://example.org", "secret", {content:"abc"}, "id");
  await assert.rejects(Promise.all([retry(), retry()]), /offline/);
  await assert.rejects(retry(), /expired/);
  assert.deepEqual(ids, ["id","id"]);
});
