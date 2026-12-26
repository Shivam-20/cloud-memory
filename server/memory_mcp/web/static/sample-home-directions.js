(() => {
  const order = ["01", "02", "03", "04", "05", "06", "07", "08", "09", "10"];
  const names = {
    "01": "Relay", "02": "Product shot", "03": "Connect", "04": "Ledger", "05": "Terminal",
    "06": "File card", "07": "Timeline", "08": "Bento", "09": "Poster", "10": "Ask",
  };
  const notes = {
    "01": "Relay — the story tells the product: one agent saves a decision, another finds it.",
    "02": "Product shot — the promise up front, then the actual Memories page with example results.",
    "03": "Connect — get people connected first: pick your app, see exact steps, then sign up.",
    "04": "Ledger — ruled paper, serif, numbered entries: calm, archival, trustworthy.",
    "05": "Terminal — dark and monospace: the product as commands you already run.",
    "06": "File card — the hero is one real memory file, the thing you actually keep.",
    "07": "Timeline — the week as a thread: saved Monday, found Thursday, in between the file.",
    "08": "Bento — a modular grid of stats, steps and files; dense and scannable.",
    "09": "Poster — one big typographic statement, minimal, few cards.",
    "10": "Ask — search-first: ask your memory in plain words and see it answer.",
  };
  const dirs = [...document.querySelectorAll(".v")];
  const chips = [...document.querySelectorAll("[data-v]")];
  const note = document.getElementById("dnote");
  const toastEl = document.getElementById("dtoast");
  let current = "01";

  function render() {
    dirs.forEach((v) => { v.hidden = v.id !== "v" + current; });
    chips.forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.v === current)));
    note.textContent = notes[current];
    document.body.dataset.dir = current;
    history.replaceState(null, "", "?v=" + current);
    scrollTo(0, 0);
  }

  function toast(msg) {
    toastEl.textContent = msg;
    toastEl.classList.add("on");
    clearTimeout(toast.t);
    toast.t = setTimeout(() => toastEl.classList.remove("on"), 2200);
  }

  chips.forEach((c) => c.addEventListener("click", () => { current = c.dataset.v; render(); }));
  document.getElementById("dprev").addEventListener("click", () => {
    current = order[(order.indexOf(current) + order.length - 1) % order.length];
    render();
  });
  document.getElementById("dnext").addEventListener("click", () => {
    current = order[(order.indexOf(current) + 1) % order.length];
    render();
  });

  document.addEventListener("click", (e) => {
    const app = e.target.closest("[data-s3]");
    if (app) {
      const id = app.dataset.s3;
      document.querySelectorAll("[data-s3]").forEach((b) => b.setAttribute("aria-pressed", String(b === app)));
      document.querySelectorAll("[data-s3-panel]").forEach((p) => { p.hidden = p.dataset.s3Panel !== id; });
      return;
    }
    const copy = e.target.closest("[data-copy]");
    if (copy) {
      const text = copy.dataset.copy;
      const done = () => { copy.textContent = "Copied"; setTimeout(() => { copy.textContent = "Copy"; }, 1400); };
      if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).then(done, () => { toast("Copy unavailable (demo)"); });
      else toast("Copy unavailable (demo)");
      return;
    }
    const demo = e.target.closest(".demo");
    if (demo) {
      toast(`${demo.textContent.trim()} (demo) · direction ${current} — ${names[current]}`);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input, textarea, select")) return;
    if (e.key === "ArrowLeft") document.getElementById("dprev").click();
    if (e.key === "ArrowRight") document.getElementById("dnext").click();
  });

  const want = new URLSearchParams(location.search).get("v");
  if (want && order.includes(want)) current = want;
  render();
})();
