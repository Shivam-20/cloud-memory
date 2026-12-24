/* Signed-in review tools. All responses stay inside the open dialog. */
(() => {
  "use strict";
  const hub = $("#review-hub"), body = $("#review-content"), status = $("#review-status");
  const workspace = $("#review-workspace"), find = $("#review-find"), nav = $("#review-sections");
  let epoch = 0, active = "", commands = [], target = {}, changed = false, countRun = 0;
  const can = scope => !!AUTH.capabilities?.[scope] || AUTH.kind === "admin";
  const write = () => can("memory:write");
  const words = key => key.replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
  const date = value => value ? new Date(value).toLocaleString() : "";
  function node(tag, ...children) {
    const el = document.createElement(tag);
    el.append(...children.filter(x => x != null));
    return el;
  }
  function group(className, ...children) {
    const el = node("div", ...children);
    el.className = className;
    return el;
  }
  const row = (...items) => group("review-actions", ...items);
  const card = (title, ...items) => node("article", node("h3", title), ...items);
  const text = value => node("p", value);
  function field(label, value = "", options = null) {
    const input = node(options === "text" ? "textarea" : options ? "select" : "input");
    if (Array.isArray(options)) options.forEach(v => input.add(new Option(words(v), v)));
    input.value = value ?? "";
    input.autocomplete = "off";
    const wrapper = node("label", label, input);
    wrapper.read = () => input.value.trim();
    return wrapper;
  }
  function wipe() {
    epoch++;
    body.replaceChildren();
    status.textContent = "";
  }
  function reset() {
    const wasOpen = hub.open;
    wipe();
    target = {};
    hub.close();
    if (wasOpen) window.dispatchEvent(new Event("review-closed"));
    workspace.value = find.value = active = "";
    nav.replaceChildren();
    countRun++;
    commands = [];
  }
  function fail(err, version) {
    if (version !== epoch) return;
    if ([401,403,404,409,412].includes(err.status)) wipe();
    status.textContent = ({
      401:"Sign in to continue.",403:"Access denied. Check your account and workspace.",
      404:"Unavailable, expired or disabled.",409:"This review changed. Reload before continuing.",
      412:"This version is stale. Reload before continuing."
    })[err.status] || err.message || "Request failed.";
  }
  function button(label, action, primary = false) {
    const b = node("button", label);
    b.type = "button";
    if (primary) b.className = "primary";
    b.onclick = async () => {
      const version = epoch;
      b.disabled = true;
      try { await action(); } catch (err) { fail(err, version); }
      finally { b.disabled = false; }
    };
    return b;
  }
  async function request(path, data, method = "POST") {
    const version = epoch;
    const result = await api("/api/" + path, {cache:"no-store", ...(data === undefined ? {} : {method,body:data})});
    if (version !== epoch || !hub.open) throw new Error("View closed");
    if (!result.ok) {
      const detail = result.data?.detail;
      throw Object.assign(new Error(typeof detail === "string" ? detail : result.error), {status:result.status});
    }
    if (data !== undefined) changed = true;
    return result.data;
  }
  const url = route => route + "?" + new URLSearchParams({workspace:workspace.value.trim()});
  const draftPath = "capture/drafts";
  function source(item, label) {
    return button(label || (item.title || item.id) + (item.version ? " · v" + item.version : ""), async () => {
      const data = await request("memories/" + encodeURIComponent(item.id));
      const doc = data.memory || data;
      const view = card(doc.title || item.id, text(doc.content), button("Back", () => show(active)));
      body.replaceChildren(view);
      if (write()) priority(view, doc);
    });
  }
  async function inbox() {
    const {drafts} = await request(draftPath);
    body.append(text("Captured from chats, in every workspace. Nothing is saved until you approve it."));
    if (!drafts.length) body.append(card("Nothing to review", text("New drafts stay here for seven days.")));
    for (const draft of drafts) {
      const path = draftPath + "/" + draft.id;
      const rev = {revision:draft.revision};
      const reject = button("Discard", async () => {
        if (!confirm("Discard this draft permanently?")) return;
        await request(path + "/reject", rev);
        await show("inbox");
      });
      if (draft.stale) { body.append(card("Source changed or unavailable", reject)); continue; }
      const title = field("Title", draft.title), content = field("Draft", draft.content, "text");
      const item = card(draft.title, text([draft.workspace || "Unassigned", draft.scope, draft.type, ...draft.tags].join(" · ")));
      if (draft.originals) item.append(group("review-pair", ...draft.originals.map(d =>
        card(d.title + " · v" + d.version, text(d.content)))));
      item.append(title, content, text("Evidence · " + (draft.evidence || "None supplied")));
      if (draft.warnings?.length) item.append(text(draft.warnings.join(" · ")));
      const controls = row();
      const dirty = () => title.read() !== draft.title || content.read() !== draft.content;
      async function approve(target) {
        if (dirty()) throw Error("Save your edits first, then review the new revision.");
        if (!confirm(target ? "Replace the selected version with this draft?" : "Approve this draft as shown?")) return;
        const saved = await request(path + "/approve", target ? {...rev,target_id:target.id,expected_version:target.version} : rev);
        if (saved.summary_id) {
          const summary = await request("capture/summaries/" + saved.summary_id);
          body.replaceChildren(card(summary.title, text(summary.content), text("Summary ID · " + summary.id),
            button("Archive originals", async () => {
              if (!confirm("Archive the reviewed originals?")) return;
              const result = await request(path + "/archive", rev);
              body.append(text("Archived " + result.changed.length + " · Failed " + result.failed.length),
                button("Restore originals", async () => {
                  const restored = await request(path + "/restore", rev);
                  status.textContent = "Restore complete. Failed " + restored.failed.length;
                }));
            })));
        } else await show("inbox");
      }
      if (draft.status === "saving") {
        const intent = draft.intent;
        controls.append(button("Retry approval", () => approve(intent?.target_id ?
          {id:intent.target_id,version:intent.expected_version} : null)));
      } else {
        controls.append(button("Save edits", async () => {
          await request(path, {...rev,title:title.read(),content:content.read()}, "PATCH");
          await show("inbox");
        }),button("Approve", () => approve(), true),reject);
      }
      item.append(controls);
      for (const match of draft.similar || []) {
        item.append(row(source(match), !draft.sources?.length && draft.status === "pending"
          ? button("Update this version", () => approve(match)) : null));
      }
      body.append(item);
    }
  }
  function digestItems(data) {
    const section = card(date(data.start) + " – " + date(data.end));
    for (const [name, items] of Object.entries(data.items)) {
      section.append(node("h4", words(name) + " · " + items.length));
      for (const item of items) section.append(name === "handoffs"
        ? button(item.session_id, () => show("sessions")) : source(item));
    }
    return section;
  }
  async function digest() {
    const data = await request(url("digest"));
    body.append(digestItems(data));
    let schedule;
    try { schedule = await request(url("digest/schedule")); }
    catch(err) {
      if (err.status !== 403) throw err;
      body.append(text("Sign in with a stored user account to schedule delivery."));
      return;
    }
    const zone = field("Time zone", schedule.zone || Intl.DateTimeFormat().resolvedOptions().timeZone);
    const hour = field("Delivery hour (0–23)", String(schedule.hour ?? 9));
    async function save(enabled) {
      if (!/^([01]?\d|2[0-3])$/.test(hour.read())) throw Error("Choose an hour between 0 and 23.");
      await request("digest/schedule", {workspace:workspace.value.trim(),zone:zone.read(),hour:Number(hour.read()),enabled});
      await show("digest");
    }
    body.append(card("In-app delivery · " + (schedule.enabled ? "On" : "Off"),
      group("review-pair", zone, hour), text("Ready · " + (schedule.deliveries?.ready || 0)),
      row(button("Save schedule", () => save(true), true), schedule.enabled ? button("Disable", () => save(false)) : null,
        button("Read next digest", async () => {
          const due = await request("digest/due", {workspace:workspace.value.trim()});
          if (due.empty) status.textContent = "No pending digest.";
          else body.prepend(digestItems(due));
        }))));
  }
  async function sessions() {
    const data = await request(url("handoffs"));
    if (!data.sessions.length) body.append(text("No open sessions in this workspace."));
    for (const session of data.sessions) {
      const path = "handoffs/" + session.id;
      const details = node("div");
      const resume = button("Resume", async () => {
        const report = await request(path);
        details.replaceChildren(text(report.warnings.join("\n")),text(report.brief));
      },true);
      body.append(card(session.session_id + " · " + session.sequence, text(date(session.created_at)),
        row(resume, write() ? button("Complete", async () => {
          if (!confirm("Mark this handoff complete?")) return;
          await request(path + "/complete", {});
          await show("sessions");
        }) : null), details));
      if (session.id === target.sessionId) {
        target = {};
        resume.click();
        resume.scrollIntoView({block:"nearest"});
      }
    }
  }
  async function onboard() {
    const data = await request(url("onboard"));
    body.append(card("Workspace guide", text(data.brief || "No onboarding notes yet."),
      data.missing.length ? text("Missing · " + data.missing.join(", ")) : null, row(...data.sources.map(s => source(s)))));
  }
  function priority(view, doc) {
    const importance = field("Importance", doc.importance || "normal", ["normal","important","critical"]);
    const pin = field("Pin", doc.pinned ? "pinned" : "unpinned", ["unpinned","pinned"]);
    const expiry = field("Expiry (ISO date with time zone)", doc.expires_at || "");
    view.append(group("review-pair", importance, pin), expiry, button("Save priority", async () => {
      const payload = {importance:importance.read(),pinned:pin.read()==="pinned",expected_version:doc.version};
      if (expiry.read() !== (doc.expires_at || "")) {
        if (!expiry.read()) throw Error("Enter a timestamp with time zone. Clearing expiry is unavailable.");
        payload.expires_at = expiry.read();
      }
      const saved = await request("memories/" + encodeURIComponent(doc.id), payload, "PATCH");
      body.replaceChildren(card("Priority saved", source(saved.memory || doc)));
      if (selectedMemoryId === doc.id) selectMemory(doc.id);
    },true));
  }
  async function selected() {
    const id = target.memoryId || selectedMemoryId;
    if (!id) { body.append(text("Select a memory in Memories first.")); return; }
    const {memory} = await request("memories/" + encodeURIComponent(id));
    const view = card(memory.title,text(memory.content));
    body.append(view);
    if (write()) priority(view,memory);
  }
  function resolution(item, reverse = false) {
    const reason = field("Reason (optional)");
    const name = s => "“" + (s.title || s.id) + "”";
    const [first, second] = item.sources;
    async function decide(action, sources, question) {
      const data = {workspace:workspace.value,action,reason:reason.read() || "Reviewed in Memex",
        sources:sources.map(({id,version}) => ({id,version}))};
      await request("quality/resolve",data); // checks that nothing changed meanwhile
      if (!confirm(question)) return;
      await request("quality/resolve",{...data,confirm:true});
      await show(active);
    }
    // The second source is the one that stays current.
    const keep = (kept, other) => button("Keep " + name(kept), () => decide("supersede", [other, kept],
      "Keep " + name(kept) + "? The other one stays in history, and you can undo this from Timeline."));
    return card(item.key || "Replaced memory", group("review-pair",...item.sources.map(s =>
      card(s.title || s.id, text(s.excerpt || ""), row(source(s, "Read in full"))))),
      write() ? node("div", reason, reverse
        ? row(button("Undo this replacement", () => decide("reverse", item.sources, "Make both memories current again?")))
        : row(keep(first, second), keep(second, first),
            button("Both are right", () => decide("keep_both", item.sources, "Keep both and stop showing this conflict?")),
            button("Decide later", () => decide("defer", item.sources, "Leave this for later?")))) : null);
  }
  async function conflicts() {
    const data = await request(url("quality/conflicts"));
    if (!data.enabled) body.append(text("Conflict detection is disabled."));
    else if (!data.items.length) body.append(text("No conflicting decisions in this workspace."));
    for (const item of data.items) body.append(resolution(item));
  }
  async function health() {
    const data = await request(url("quality/health"));
    body.append(text(data.coverage));
    if (!data.detector_enabled) body.append(text("Conflict detection is disabled."));
    for (const [key,items] of Object.entries(data.queues)) {
      const details = node("details",node("summary",words(key) + " · " + items.length));
      details.open = key === "conflicts" && items.length > 0;
      for (const item of items) {
        if (key === "conflicts") details.append(resolution(item));
        else if (item.ids) details.append(row(...item.ids.map((id,i) => source({id,title:item.titles[i]})),
          write() ? button("Draft summary",async () => {
            await request("capture/consolidate",{request_id:crypto.randomUUID(),ids:item.ids});
            await show("inbox");
          }) : null));
        else details.append(card(item.title || item.id, text(item.excerpt),source(item)));
      }
      body.append(details);
    }
  }
  async function timeline(skip = 0) {
    const data = await request(url("quality/timeline") + "&limit=20&skip=" + skip);
    body.replaceChildren(text(data.coverage));
    if (!data.items.length) body.append(text("No events in this workspace."));
    if (data.gaps.length) body.append(text("Incomplete history · " + data.gaps.length));
    for (const event of data.items) {
      const view = card(words(event.kind) + " · " + date(event.at),source(event));
      if (event.effective_at) view.append(text("Effective " + date(event.effective_at) + (event.inferred ? " (inferred)" : "")));
      if (event.kind === "replacement" && event.sources && write()) view.append(resolution(event,true));
      body.append(view);
    }
    body.append(row(skip > 0 ? button("Newer events", () => timeline(skip-20)) : null,
      skip + 20 < data.total ? button("Older events", () => timeline(skip+20)) : null));
  }
  async function audit() {
    const data = await request(url("context/audit"));
    if (!data.enabled) body.append(text("Retrieval tracking is disabled."));
    else if (!data.events.length) body.append(text("No matching retrievals."));
    for (const event of data.events) {
      const view = card(words(event.operation) + " · " + event.client, text(date(event.created_at) + " · " + event.outcome));
      for (const s of event.sources) view.append(row(source(s), ...["useful","irrelevant","outdated"].map(vote =>
        button(words(vote),async () => {
          await request("context/feedback",{retrieval_id:event.retrieval_id,memory_id:s.id,vote});
          status.textContent = "Feedback saved · " + words(vote);
        }))));
      body.append(view);
    }
  }
  function collaboration() {
    const route = "collaboration/" + encodeURIComponent(workspace.value.trim()) + "/";
    const principal = field("Principal ID (usr_… or token:…)");
    const role = field("Role","viewer",["viewer","editor","manager"]);
    const resource = field("Record ID");
    const operation = field("Operation","read",["read","update","archive","delete","export"]);
    const scope = field("Collection","protected",["protected","legacy"]);
    const result = node("div");
    const query = field("Find protected records");
    body.append(text("Optional collaboration pilot. These records are separate from ordinary memories."),
      card("Protected records",query,button("Search",async () => {
        const data = await request(route+"search",query.read() ? {query:query.read()} : {});
        result.replaceChildren(...data.result.map(d => card(d.visibility + " · v" + d.version,text(d.content),text(d.id))));
        if (!data.result.length) result.append(text("No matching records."));
      })),result);
    const member = action => button(words(action),async () => {
      if (!confirm(words(action) + " · " + principal.read() + "?")) return;
      await request(route + action,{principal:principal.read(),...(action==="invite" ? {role:role.read()} : {})});
      await show("collaboration");
      status.textContent = "Membership updated.";
    });
    const manage = can("workspace:manage");
    body.append(card("Membership",principal,manage ? role : null,row(member("accept"),
      ...(manage ? ["bootstrap","invite","remove"].map(member) : []))));
    if (manage) body.append(card("Access simulator",group("review-pair", operation,scope),resource,
      button("Check access",async () => {
        const {result:r} = await request(route+"simulate",{principal:principal.read(),operation:operation.read(),
          [scope.read()==="legacy" ? "legacy_id" : "id"]:resource.read()});
        status.textContent = [r.allowed ? "Allowed" : "Denied",r.rule,r.change,r.suggestion].filter(Boolean).join(" · ");
      })));
  }
  const tools = {
    inbox:["Drafts",inbox],conflicts:["Conflicts",conflicts],sessions:["Resume work",sessions],
    digest:["Daily digest",digest],health:["Memory health",health],timeline:["Timeline",timeline],
    audit:["What agents looked up",audit],
    onboard:["Workspace guide",onboard],selected:["Selected memory",selected],collaboration:["Collaboration",collaboration],
  };
  const groups = {"To do":["inbox","conflicts","sessions"],Reports:["digest","health","timeline","audit"],
    Advanced:["onboard","selected","collaboration"]};
  const anyWorkspace = ["inbox","selected"];
  async function show(key) {
    wipe();
    const version = epoch;
    active = key;
    find.value = "";
    renderCommands();
    $("#review-title").textContent = tools[key][0];
    $("#review-workspace-label").hidden = anyWorkspace.includes(key);
    if (changed) { changed = false; countTodo(); }
    if (!anyWorkspace.includes(key) && !workspace.value) {
      status.textContent = "Loading workspaces…";
      await fillWorkspaces();
      if (version !== epoch) return;
      if (!workspace.value) { status.textContent = "No workspaces yet. Save a memory with a workspace first."; return; }
    }
    status.textContent = key === "health"
      ? "Checking every memory in this workspace. A large one can take a minute." : "Loading…";
    try {
      await tools[key][1]();
      if (version === epoch) status.textContent = "";
    } catch (err) { fail(err,version); }
  }
  async function fillWorkspaces(pick = workspace.value) {
    const names = await listWorkspaces();
    if (!hub.open) return;
    const now = workspace.value || pick;
    workspace.replaceChildren(...names.map(([value,label]) => new Option(label,value)));
    if (now && !names.some(([value]) => value === now)) workspace.add(new Option(now,now),0);
    workspace.value = now || names[0]?.[0] || "";
  }
  async function countTodo() {
    const run = ++countRun, at = "?" + new URLSearchParams({workspace:workspace.value});
    const none = {ok:false};
    const [today,clash,open] = await Promise.all([api("/api/today"),
      workspace.value ? api("/api/quality/conflicts" + at) : none, workspace.value ? api("/api/handoffs" + at) : none]);
    if (run !== countRun || !hub.open) return;
    const counts = {inbox:today.ok && today.data.drafts,conflicts:clash.ok && clash.data.items.length,
      sessions:open.ok && open.data.sessions.length};
    for (const command of commands) {
      command.querySelector(".row-pill")?.remove();
      const n = counts[command.dataset.key];
      if (!n) continue;
      const pill = node("span",String(n));
      pill.className = "row-pill row-pill--warn";
      command.append(pill);
    }
  }
  function renderCommands() {
    const query = find.value.trim().toLowerCase();
    commands = [];
    const parts = [];
    for (const [title,keys] of Object.entries(groups)) {
      const found = keys.filter(key => (key !== "inbox" || write()) && tools[key][0].toLowerCase().includes(query)).map(key => {
        const command = button(tools[key][0],() => show(key));
        command.dataset.key = key;
        command.setAttribute("aria-current",String(active===key));
        // Keep the count when only the selection changes.
        const pill = nav.querySelector(`[data-key="${key}"] .row-pill`);
        if (pill) command.append(pill);
        return command;
      });
      if (!found.length) continue;
      commands.push(...found);
      parts.push(node("h4",title),...found);
    }
    if (query) {
      const pages = [];
      for (const tab of document.querySelectorAll("nav.tabs [data-tab], #settings-open")) {
        const name = tab.querySelector(".tab-label")?.textContent || tab.getAttribute("aria-label") || tab.dataset.tab;
        if (tab.classList.contains("hidden") || tab.disabled || !name.toLowerCase().includes(query)) continue;
        pages.push(button(name, () => { reset(); tab.click(); }));
      }
      if (pages.length) parts.push(node("h4","Pages"),...pages);
      commands.push(...pages);
    }
    const focused = document.activeElement?.dataset?.key;
    nav.replaceChildren(...parts);
    if (focused) nav.querySelector(`[data-key="${focused}"]`)?.focus();
    if (!commands.length) nav.append(text("Nothing matches."));
  }
  function open({tool, workspace:slug, ...rest} = {}) {
    if (!AUTH.authenticated || document.body.classList.contains("lp-gated")) return;
    reset();
    slug ||= memRouteOnly.workspace || selectedMemoryDoc?.project || localStorage.getItem("memory-today-workspace") || "";
    if (slug === "__unassigned__") slug = "";
    workspace.replaceChildren(...(slug ? [new Option(slug,slug)] : []));
    workspace.value = slug;
    target = rest;
    hub.showModal();
    show(tools[tool] ? tool : write() ? "inbox" : "health");
    if (!tool) find.focus();
    fillWorkspaces().then(() => { if (hub.open) countTodo(); });
  }
  $("#review-open").onclick = () => open();
  window.addEventListener("review-show", e => open(e.detail));
  workspace.onchange = () => { show(active); countTodo(); };
  find.oninput = renderCommands;
  hub.addEventListener("keydown", e => {
    if (e.target !== find && !commands.includes(e.target)) return;
    if (e.key === "Enter" && e.target === find) { e.preventDefault(); commands[0]?.click(); }
    if (["ArrowDown","ArrowUp"].includes(e.key) && commands.length) {
      e.preventDefault();
      const i = commands.indexOf(e.target);
      commands[(i < 0 ? (e.key === "ArrowDown" ? 0 : commands.length-1) :
        (i + (e.key === "ArrowDown" ? 1 : -1) + commands.length) % commands.length)].focus();
    }
  });
  $("#review-close").onclick = reset;
  hub.addEventListener("cancel",e => { e.preventDefault(); reset(); });
  window.addEventListener("review-reset",reset);
  window.addEventListener("pagehide",reset);
  window.addEventListener("storage",e => { if (!e.key || e.key === API_TOKEN_STORAGE_KEY) reset(); });
  document.addEventListener("visibilitychange",() => { if (document.hidden && hub.open) reset(); });
})();
