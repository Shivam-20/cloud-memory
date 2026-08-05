"""Tkinter desktop GUI for entering and testing memory-skill credentials.

Launch with:
    memory setup --gui
    python -m memory_mcp.setup_gui
    python scripts/memory.py setup --gui

What it does:
  - pre-fills fields from the existing config (env → config.toml → defaults)
  - lets the user edit MongoDB + R2 settings
  - "Test Connection" runs the real connection checks in a background thread
    (pymongo ping + R2 ListObjectsV2), keeping the UI responsive
  - "Save" writes ~/.config/memory/config.toml (chmod 0600)
  - "Show/Hide" toggles visibility of the secret fields

tkinter ships with Python. On some Linux distros you may need:
    sudo apt install python3-tk
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from dataclasses import replace
from tkinter import ttk
from typing import Optional

from .config import Config, config_path
from .r2 import R2Client, R2Error

# ── Field definitions ────────────────────────────────────────────────────
# (label, attr, secret?, help-text, section). `attr` matches Config field.
FIELDS = [
    # MongoDB
    (
        "MongoDB URI *",
        "mongodb_uri",
        True,
        "Atlas connection string (Connect → Drivers)",
        "MongoDB",
    ),
    ("MongoDB database", "mongodb_db", False, "e.g. llm_memory", "MongoDB"),
    ("Collection name", "memory_collection", False, "e.g. memories", "MongoDB"),
    # R2
    (
        "R2 account ID *",
        "r2_account_id",
        False,
        "Cloudflare dashboard → R2",
        "Cloudflare R2",
    ),
    (
        "R2 access key ID *",
        "r2_access_key_id",
        True,
        "from an R2 API token",
        "Cloudflare R2",
    ),
    (
        "R2 secret access key *",
        "r2_secret_access_key",
        True,
        "from an R2 API token",
        "Cloudflare R2",
    ),
    ("R2 bucket", "r2_bucket", False, "e.g. llm-memory", "Cloudflare R2"),
    (
        "R2 endpoint",
        "r2_endpoint",
        False,
        "blank = auto: https://<acct>.r2.cloudflarestorage.com",
        "Cloudflare R2",
    ),
    (
        "R2 public base URL",
        "r2_public_base",
        False,
        "blank = private bucket",
        "Cloudflare R2",
    ),
    (
        "Presigned URL TTL (sec)",
        "r2_presign_ttl",
        False,
        "default 3600",
        "Cloudflare R2",
    ),
]


class SetupWindow(tk.Tk):
    """The credential entry + test window."""

    def __init__(self, cfg: Optional[Config] = None):
        super().__init__()
        self.title("memory — credentials")
        self.resizable(True, True)
        self._vars: dict[str, tk.StringVar] = {}
        self._test_queue: queue.Queue = queue.Queue()
        self._cfg = cfg or Config.load(allow_partial=True)
        self._show_secrets = tk.BooleanVar(value=False)
        # Track per-backend test state: "idle" | "testing" | "ok" | "fail".
        self._state = {"mongo": "idle", "r2": "idle"}
        # Which backends the *current* run is testing (set in _on_test, consumed
        # in _drain_queue so the summary only judges those, not untouched ones).
        self._active_targets: set[str] = set()

        self._build_ui()
        self._load_values()
        # Poll the background-test result queue.
        self.after(200, self._drain_queue)

    # ── Build the UI ────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        # Scrollable form is overkill for 10 fields; a simple grid + sections.
        pad = {"padx": 8, "pady": 4}

        # Header
        ttk.Label(
            self,
            text="memory — global memory skill",
            font=("TkDefaultFont", 14, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", **pad)
        ttk.Label(
            self,
            text="Fields marked * are required. "
            "Leave endpoint blank to auto-derive from account id.",
            foreground="gray",
        ).grid(row=1, column=0, columnspan=3, sticky="w", **pad)

        row = 2
        last_section = ""
        for label, attr, secret, help_text, section in FIELDS:
            if section != last_section:
                ttk.Separator(self, orient="horizontal").grid(
                    row=row, column=0, columnspan=3, sticky="ew", padx=8, pady=(10, 2)
                )
                ttk.Label(self, text=section, font=("TkDefaultFont", 10, "bold")).grid(
                    row=row + 1, column=0, columnspan=3, sticky="w", padx=8
                )
                row += 2
                last_section = section

            ttk.Label(self, text=label).grid(row=row, column=0, sticky="e", **pad)
            var = tk.StringVar()
            self._vars[attr] = var
            entry = ttk.Entry(
                self, textvariable=var, width=60, show="•" if secret else ""
            )
            entry.grid(row=row, column=1, sticky="ew", **pad)
            if help_text:
                ttk.Label(self, text=help_text, foreground="gray").grid(
                    row=row, column=2, sticky="w", **pad
                )
            row += 1

        self.columnconfigure(1, weight=1)

        # Show/hide secrets toggle
        ttk.Checkbutton(
            self,
            text="Show secrets",
            variable=self._show_secrets,
            command=self._toggle_secrets,
        ).grid(row=row, column=0, columnspan=3, sticky="w", **pad)
        row += 1

        # Buttons — two rows: testing controls + save/config controls.
        test_btns = ttk.Frame(self)
        test_btns.grid(row=row, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 2))
        ttk.Button(
            test_btns, text="Test MongoDB", command=lambda: self._on_test("mongo")
        ).pack(side="left", padx=(0, 4))
        self._mongo_label = ttk.Label(test_btns, text="", width=10)
        self._mongo_label.pack(side="left", padx=(0, 12))
        ttk.Button(test_btns, text="Test R2", command=lambda: self._on_test("r2")).pack(
            side="left", padx=4
        )
        self._r2_label = ttk.Label(test_btns, text="", width=10)
        self._r2_label.pack(side="left", padx=(0, 12))
        ttk.Button(
            test_btns, text="Test All", command=lambda: self._on_test("all")
        ).pack(side="left", padx=4)
        row += 1

        btns = ttk.Frame(self)
        btns.grid(row=row, column=0, columnspan=3, sticky="ew", padx=8, pady=(2, 4))
        ttk.Button(btns, text="Save", command=self._on_save).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btns, text="Save & Test All", command=self._on_save_and_test).pack(
            side="left", padx=6
        )
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left", padx=6)
        ttk.Button(btns, text="Open Config File", command=self._on_open_config).pack(
            side="right"
        )
        row += 1

        # Status panel
        ttk.Label(self, text="Status:").grid(row=row, column=0, sticky="ne", **pad)
        self.status = tk.Text(
            self,
            height=8,
            width=70,
            state="disabled",
            wrap="word",
            relief="sunken",
            borderwidth=1,
        )
        self.status.grid(row=row, column=1, columnspan=2, sticky="nsew", **pad)
        self.rowconfigure(row, weight=1)
        self._set_status("Ready. Edit fields, then Test Connection.")

        # Bind window close → stop cleanly.
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    # ── Load / collect values ───────────────────────────────────────────
    def _load_values(self) -> None:
        """Pre-fill from the resolved config (secrets shown if present)."""
        for _, attr, _, _, _ in FIELDS:
            val = getattr(self._cfg, attr, "")
            if attr == "r2_presign_ttl" and not val:
                val = 3600
            self._vars[attr].set(str(val) if val is not None else "")

    def _collect_config(self) -> Config:
        """Build a Config from the current field values."""
        kwargs = {}
        for _, attr, _, _, _ in FIELDS:
            raw = self._vars[attr].get().strip()
            if attr == "r2_presign_ttl":
                try:
                    kwargs[attr] = int(raw) if raw else 3600
                except ValueError:
                    kwargs[attr] = 3600
            else:
                kwargs[attr] = raw
        return replace(self._cfg, **kwargs)

    # ── Actions ─────────────────────────────────────────────────────────
    def _toggle_secrets(self) -> None:
        show = "" if self._show_secrets.get() else "•"
        secret_attrs = {a for _, a, s, _, _ in FIELDS if s}
        # Walk all Entry widgets and update 'show' on the secret ones.
        # cget("textvariable") returns the internal PY_VAR* name, which we
        # match against each var's str() to identify the field.
        for child in self.winfo_children():
            if isinstance(child, ttk.Entry):
                tv = str(child.cget("textvariable"))
                for attr, var in self._vars.items():
                    if tv == str(var) and attr in secret_attrs:
                        child.configure(show=show)
                        break

    def _on_test(self, target: str = "all") -> None:
        """target: 'mongo' | 'r2' | 'all'. Runs the chosen checks in a thread."""
        cfg = self._collect_config()

        # Validate ONLY the fields needed for the requested target. A per-backend
        # test must not require the other backend's credentials.
        targets = ["mongo", "r2"] if target == "all" else [target]
        self._active_targets = set(targets)
        missing = []
        if "mongo" in targets and not cfg.is_mongo_configured():
            missing.append("MONGODB_URI")
        if "r2" in targets and not cfg.is_r2_configured():
            missing += ["R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"]
        if missing:
            self._set_status(
                f"✗ Missing required for this test: {', '.join(missing)}\n"
                "Fill those fields (or use a different test button) and try again.",
                error=True,
            )
            return

        for t in targets:
            self._state[t] = "testing"
            self._update_backend_label(t)
        label = {"mongo": "MongoDB", "r2": "R2", "all": "all"}[target]
        self._set_status(f"Testing {label}…")
        self._set_buttons_state("disabled")
        threading.Thread(
            target=self._run_checks, args=(cfg, targets), daemon=True
        ).start()

    def _run_checks(self, cfg: Config, targets: list[str]) -> None:
        """Runs in a background thread; pushes per-backend results to the queue."""
        from .store import diagnose_mongo

        # Each result is (target, ok, message). The drain handler updates the
        # per-backend label + the status panel.
        results: list[tuple[str, bool, str]] = []

        if "mongo" in targets:
            md = diagnose_mongo(cfg)
            msg = md.message()
            if not md.ok and md.hint:
                msg += "\n" + md.hint
            results.append(("mongo", md.ok, msg))

        if "r2" in targets:
            try:
                r2 = R2Client(cfg)
                rd = r2.diagnose()
                # message() already includes the hint for non-ok statuses, so
                # don't append rd.hint again (would duplicate it).
                results.append(("r2", rd.ok, rd.message()))
            except (R2Error, Exception) as exc:  # noqa: BLE001
                results.append(("r2", False, f"✗ R2 error: {exc}"))

        for r in results:
            self._test_queue.put(r)
        # Sentinel so the drain handler knows this run is done.
        self._test_queue.put(("__done__", True, ""))

    def _drain_queue(self) -> None:
        try:
            while True:
                target, ok, msg = self._test_queue.get_nowait()
                if target == "__done__":
                    # Build the FINAL status text: the detailed per-backend
                    # messages (already accumulated by _append_status) PLUS the
                    # summary line. We read the current detail back so we don't
                    # erase it when we add the summary.
                    tested = {self._state[t] for t in self._active_targets}
                    all_ok = all(s == "ok" for s in tested)
                    detail = self.status.get("1.0", "end-1c").strip()
                    if all_ok:
                        summary = "\n\nTested backend(s) passed — you can Save."
                    else:
                        summary = (
                            "\n\nFix the failing backend(s) shown above, then re-test."
                        )
                    self._set_status(detail + summary, error=not all_ok)
                    self._active_targets = set()
                    self._set_buttons_state("normal")
                    continue
                # Per-backend result.
                self._state[target] = "ok" if ok else "fail"
                self._update_backend_label(target)
                # Accumulate into the status panel (append this backend's message).
                self._append_status(msg + "\n", error=not ok)
        except queue.Empty:
            pass
        self.after(200, self._drain_queue)

    def _status_lines(self) -> str:
        return "\n".join(
            f"{name}: {self._state[k]}"
            for k, name in (("mongo", "mongo"), ("r2", "r2"))
        )

    def _update_backend_label(self, target: str) -> None:
        widget = self._mongo_label if target == "mongo" else self._r2_label
        color = {
            "idle": "gray",
            "testing": "#0066cc",
            "ok": "#008800",
            "fail": "#b00020",
        }[self._state[target]]
        text = {"idle": "", "testing": "testing…", "ok": "✓ ok", "fail": "✗ failed"}[
            self._state[target]
        ]
        widget.configure(text=text, foreground=color)

    def _on_save_and_test(self) -> None:
        """Save first, then run 'Test All' against the saved config."""
        cfg = self._collect_config()
        missing = cfg.missing()
        if missing:
            self._set_status(f"✗ Cannot save: missing {', '.join(missing)}", error=True)
            return
        try:
            path = cfg.save()
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"✗ Save failed: {exc}", error=True)
            return
        self._set_status(f"✓ Saved to {path}\n\nNow running Test All…", error=False)
        self._on_test("all")

    def _on_save(self) -> None:
        cfg = self._collect_config()
        missing = cfg.missing()
        if missing:
            self._set_status(f"✗ Cannot save: missing {', '.join(missing)}", error=True)
            return
        try:
            path = cfg.save()
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"✗ Save failed: {exc}", error=True)
            return
        self._set_status(
            f"✓ Saved to {path} (chmod 0600)\n\n"
            "Next: register the MCP server in your LLM tool "
            "(see references/mcp-registration.md)."
        )

    def _on_open_config(self) -> None:
        path = config_path()
        self._set_status(
            f"Config file path:\n{path}\n\n"
            + (
                "(not created yet — use Save)"
                if not path.exists()
                else f"Exists. (Open it in your editor: {path})"
            )
        )

    # ── Helpers ─────────────────────────────────────────────────────────
    def _set_buttons_state(self, state: str) -> None:
        # Disable/enable all buttons. Re-enabling happens in _drain_queue when
        # the "__done__" sentinel arrives (not on a timer), so the buttons stay
        # disabled for as long as the background test actually runs.
        for child in self.winfo_children():
            if isinstance(child, ttk.Frame):
                for b in child.winfo_children():
                    if isinstance(b, ttk.Button):
                        b.configure(state=state)

    def _set_status(self, text: str, error: bool = False) -> None:
        """Replace the status panel contents."""
        self.status.configure(state="normal")
        self.status.delete("1.0", "end")
        self.status.insert("1.0", text)
        self.status.configure(
            state="disabled",
            foreground="#b00020" if error else "black",
        )

    def _append_status(self, text: str, error: bool = False) -> None:
        """Append to the status panel (used while streaming per-backend results)."""
        self.status.configure(state="normal")
        # If the panel still shows the "Testing …" placeholder, start fresh.
        current = self.status.get("1.0", "end-1c")
        if current.startswith("Testing"):
            self.status.delete("1.0", "end")
        self.status.insert("end", text + "\n")
        # Color: red if any error seen, else black. Tk Text is single-color by
        # default here, so we use the most recent error flag.
        self.status.configure(
            state="disabled",
            foreground="#b00020" if error else "black",
        )


def main() -> int:
    """Open the setup window. Returns 0."""
    try:
        app = SetupWindow()
        app.mainloop()
    except tk.TclError as exc:
        # No display / tkinter not available (e.g. missing python3-tk).
        import sys

        print(
            f"Could not open GUI: {exc}\n"
            "On Linux install tkinter:  sudo apt install python3-tk\n"
            "Or use the CLI wizard instead:  memory setup",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
