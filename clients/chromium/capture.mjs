export function cleanURL(raw) {
  const url = new URL(raw);
  if (!["https:", "http:"].includes(url.protocol)) throw Error("Restricted page");
  return url.origin + url.pathname;
}

const rules = [
  ["Private key", /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)/g],
  ["Credential", /(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-|mem_|AKIA|ASIA|AIza|glpat-)(?:[\w-]{16,}|[\w-]{0,15}\r?\n[ \t]*[\w-]{10,})|eyJ[\w-]{8,}\.[\w-]+\.[\w-]+|bearer\s+[\w./+=-]{10,}|\b[\w+]{1,30}:\/\/[^\s/:]+:[^\s@]+@/gi],
  ["Assignment", /\b\w*(?:password|passwd|secret|api[_-]?key|token|access[_-]?key)["']?\s*[:=]\s*(?:"[^"\r\n]{4,}"|'[^'\r\n]{4,}'|["']?[^\s'";,<>]{4,})/gi],
];

export function admission(value) {
  for (const [name, rule] of rules) {
    const index = value.search(rule);
    if (index >= 0) throw Error(name + " at line " + value.slice(0,index).split("\n").length);
  }
}

export function redact(value) {
  for (const [, rule] of rules) value = value.replace(rule, "[redacted]");
  admission(value);
  return value;
}

export function submit(fetcher, origin, token, data, id) {
  let pending;
  async function upload() {
    for (const value of Object.values(data)) admission(value);
    const response = await fetcher(origin + "/api/capture/drafts", {
      method: "POST", credentials: "omit", redirect: "error",
      headers: {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
      body: JSON.stringify({...data, request_id:id}),
    });
    if ([401,403].includes(response.status)) throw Error("Pairing expired or revoked. Sign out and pair again.");
    if (!response.ok) throw Error("Draft rejected. Check the text and try again.");
    return response.json();
  }
  return () => pending ??= upload().finally(() => { pending = null; });
}
