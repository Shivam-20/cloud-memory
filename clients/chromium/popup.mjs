import { cleanURL, redact, submit } from "./capture.mjs";

const field = id => document.getElementById(id);
const fields = ["title", "content", "evidence"];
const message = text => { field("status").textContent = text; };
let credentials = (await chrome.storage.session.get("credentials")).credentials;
let request = crypto.randomUUID();

function render() {
  field("paired").hidden = !credentials;
  field("setup").hidden = !!credentials;
  field("send").disabled = !credentials;
  field("destination").textContent = credentials?.origin || "";
}

field("pair").onclick = async () => {
  try {
    const url = new URL(field("origin").value);
    if (url.href !== url.origin + "/" || !(url.protocol === "https:" ||
        (url.protocol === "http:" && ["localhost","127.0.0.1"].includes(url.hostname)))) throw Error();
    const origin = url.origin;
    const token = field("token").value.trim();
    if (!token.startsWith("mem_")) throw Error();
    if (!await chrome.permissions.request({origins:[origin + "/*"]})) throw Error();
    const response = await fetch(origin + "/api/capture/pair", {
      credentials:"omit", redirect:"error", headers:{Authorization:"Bearer " + token},
    });
    if (!response.ok || (await response.json()).scope !== "capture:write") throw Error();
    credentials = {origin, token};
    await chrome.storage.session.set({credentials});
    field("token").value = "";
    render();
    message("Paired. Drafts require approval.");
  } catch {
    message("Pairing failed. Check origin, permission and capture-only token.");
  }
};

field("logout").onclick = async () => {
  const origin = credentials.origin;
  credentials = null;
  await chrome.storage.session.remove("credentials");
  render();
  await chrome.permissions.remove({origins:[origin + "/*"]});
  message("Signed out. Revoke the token in Memory to disable it.");
};

field("redact").onclick = () => {
  for (const id of fields) field(id).value = redact(field(id).value);
  message("Check the redacted text before sending.");
};

field("send").onclick = async () => {
  const data = Object.fromEntries(fields.map(id => [id,field(id).value.trim()]));
  if (!data.content || !data.title || data.content.length > 64000) {
    return message("Enter a title and 1 to 64,000 characters.");
  }
  field("send").disabled = true;
  try {
    const result = await submit(fetch, credentials.origin, credentials.token, data, request)();
    field("draft").hidden = true;
    message("Submitted for review. " + (result.warnings || []).join(" "));
  } catch (error) {
    field("send").disabled = !credentials;
    message(error instanceof TypeError ? "Offline. Keep this popup open and retry." : error.message);
  }
};

render();
try {
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  field("evidence").value = cleanURL(tab.url);
  field("title").value = tab.title.slice(0,250);
  const [selection] = await chrome.scripting.executeScript({
    target:{tabId:tab.id}, func:() => window.getSelection().toString().slice(0,64001),
  });
  field("content").value = selection.result;
  field("draft").hidden = false;
} catch {
  message("This page does not allow selection capture.");
}
