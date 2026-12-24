// Run with node capture-extension.mjs from scripts/ui-e2e after installing Playwright Chromium.
import { chromium } from "@playwright/test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { fileURLToPath } from "node:url";
import { once } from "node:events";

const path = fileURLToPath(new URL("../../clients/chromium/", import.meta.url));
const requests = [];
const token = "mem_syntheticDeviceForSmokeOnly";
const server = createServer(async (req, res) => {
  if (req.url.startsWith("/api/")) {
    res.setHeader("Content-Type", "application/json");
    if (req.headers.authorization !== "Bearer " + token) {
      res.writeHead(401).end("{}");
      return;
    }
    if (req.url === "/api/capture/pair") {
      res.end(JSON.stringify({scope:"capture:write"}));
      return;
    }
    if (req.method === "POST" && req.url === "/api/capture/drafts") {
      let body = "";
      for await (const chunk of req) body += chunk;
      requests.push(JSON.parse(body));
      res.end(JSON.stringify({id:"test-id",status:"pending"}));
      return;
    }
    res.writeHead(404).end("{}");
    return;
  }
  res.setHeader("Content-Type", "text/html");
  res.end("<title>Local evidence</title><p>Select this sentence.</p><p>Do not upload the rest.</p>");
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const origin = "http://127.0.0.1:" + server.address().port;
let context;
try {
  context = await chromium.launchPersistentContext("", {
    headless: true, channel: "chromium",
    ignoreDefaultArgs: ["--disable-extensions"],
    args: ["--enable-unsafe-extension-debugging"],
  });
  context.setDefaultTimeout(5000);
  const tab = context.pages()[0];
  const cdp = await context.newCDPSession(tab);
  const {id} = await cdp.send("Extensions.loadUnpacked", {path});
  const {targetInfo: {targetId}} = await cdp.send("Target.getTargetInfo");
  await tab.goto(origin + "/article?private=do-not-send#fragment");
  await tab.locator("p").first().selectText();
  const opened = context.waitForEvent("page");
  await cdp.send("Extensions.triggerAction", {id, targetId});
  const popup = await opened;
  await popup.locator("#draft").waitFor();
  assert.equal(await popup.inputValue("#content"), "Select this sentence.");
  assert.equal(await popup.inputValue("#title"), "Local evidence");
  assert.equal(await popup.inputValue("#evidence"), origin + "/article");
  await popup.fill("#origin", origin);
  await popup.fill("#token", token);
  await popup.click("#pair");
  await popup.locator("#paired").waitFor();
  await popup.click("#send");
  await popup.getByText("Submitted for review.", {exact:true}).waitFor();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].content, "Select this sentence.");
  assert.equal(requests[0].evidence, origin + "/article");
  await popup.click("#logout");
  await popup.locator("#setup").waitFor();
  assert.deepEqual(await popup.evaluate(() => chrome.storage.session.get()), {});
  console.log("Extension capture passed");
} finally {
  await context?.close();
  server.close();
  server.closeAllConnections();
}
