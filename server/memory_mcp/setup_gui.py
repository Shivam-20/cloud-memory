# ruff: noqa: EXE002
"""Tkinter desktop GUI for the memory skill: credentials, config, memories.

Launch with:
    memory setup --gui
    python -m memory_mcp.setup_gui
    python scripts/memory.py setup --gui

Tabs:
  - Credentials: edit MongoDB + R2 settings with per-field validation, live
    connection tests with a progress bar, and save to ~/.config/memory/config.toml
    (chmod 0600).
  - Config: read-only masked view of the resolved config + file actions.
  - Memories: browse / search / preview / delete stored memories.

Appearance is driven by gui_theme (light/dark palettes); the theme and window
geometry persist in gui.json next to config.toml.

tkinter ships with Python. On some Linux distros you may need:
    sudo apt install python3-tk
"""

from __future__ import annotations

import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import messagebox, ttk

from .config import DEFAULTS, Config, ConfigError, config_dir, config_path, mask_secrets
from .gui_theme import PALETTES, apply_theme, palette
from .r2 import R2Client, R2Error
from .store import MemoryStore, NotFound, StoreError

TYPES = [
    "note",
    "fact",
    "decision",
    "task",
    "preference",
    "reference",
    "code",
    "conversation",
]
SCOPES = ["global", "project", "agent", "user"]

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

# env var name → Config attr, used to highlight missing required fields.
_REQUIRED_ENV_TO_ATTR = {
    "MONGODB_URI": "mongodb_uri",
    "R2_ACCOUNT_ID": "r2_account_id",
    "R2_ACCESS_KEY_ID": "r2_access_key_id",
    "R2_SECRET_ACCESS_KEY": "r2_secret_access_key",
}


# ── Pure helpers (unit-testable without a display) ──────────────────────
def derive_endpoint(account_id: str, endpoint: str) -> str:
    """Resolved R2 endpoint: explicit endpoint, else derived from account id."""
    if endpoint and endpoint.strip():
        return endpoint.strip().rstrip("/")
    if account_id and account_id.strip():
        return f"https://{account_id.strip()}.r2.cloudflarestorage.com"
    return ""


def clamp_limit(value: str, *, minimum: int = 5, maximum: int = 200) -> int:
    try:
        return max(minimum, min(int(value), maximum))
    except (TypeError, ValueError):
        return (minimum + maximum) // 2


def coerce_ttl(raw: str) -> int:
    """Parse a TTL field; empty/invalid falls back to the config default."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULTS["r2_presign_ttl"]


def validate_ttl(raw: str) -> bool:
    """Validation callback for the TTL entry; empty means 'use default'."""
    if not raw.strip():
        return True
    try:
        return int(raw) >= 0
    except ValueError:
        return False


def completeness_text(cfg: Config) -> str:
    """Short backend-status line, e.g. 'MongoDB ✓   R2 ✗ (access key id)'."""
    parts = ["MongoDB ✓" if cfg.is_mongo_configured() else "MongoDB ✗ (uri)"]
    if cfg.is_r2_configured():
        parts.append("R2 ✓")
    else:
        missing = [
            name
            for name, ok in (
                ("account id", bool(cfg.r2_account_id)),
                ("access key id", bool(cfg.r2_access_key_id)),
                ("secret access key", bool(cfg.r2_secret_access_key)),
            )
            if not ok
        ]
        parts.append(f"R2 ✗ ({', '.join(missing)})")
    return "   ".join(parts)


# ── GUI preferences (theme + window geometry) ────────────────────────────
def gui_prefs_path() -> Path:
    return config_dir() / "gui.json"


def load_prefs() -> dict:
    path = gui_prefs_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_prefs(prefs: dict) -> None:
    try:
        path = gui_prefs_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
    except OSError:
        pass


def _open_in_editor(path: Path) -> bool:
    """Open a file/folder in the platform default handler. Returns True if launched."""
    for cmd in ("xdg-open", "open"):
        opener = shutil.which(cmd)
        if opener:
            try:
                subprocess.Popen([opener, str(path)], start_new_session=True)
                return True
            except OSError:
                return False
    return False


# ── Hover tooltip ────────────────────────────────────────────────────────
class Tooltip:
    """Lightweight hover tooltip (no external dependencies)."""

    def __init__(self, widget, text: str):
        self._widget = widget
        self._text = text
        self._tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, _event) -> None:
        if self._tip is not None:
            return
        try:
            x = self._widget.winfo_rootx() + 20
            y = self._widget.winfo_rooty() + self._widget.winfo_height() + 4
            tip = tk.Toplevel(self._widget)
            tip.wm_overrideredirect(True)
            tip.wm_geometry(f"+{x}+{y}")
            ttk.Label(tip, text=self._text, style="Tooltip.TLabel").pack()
            self._tip = tip
        except tk.TclError:
            self._tip = None

    def _hide(self, _event) -> None:
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


# ── Main window ──────────────────────────────────────────────────────────
class SetupWindow(tk.Tk):
    """The credential entry + test + memories management window."""

    def __init__(self, cfg: Config | None = None):
        super().__init__()
        prefs = load_prefs()
        theme_name = prefs.get("theme") if prefs.get("theme") in PALETTES else "light"
        self._prefs = prefs
        self._theme_name = theme_name
        apply_theme(self, theme_name)
        self.title("memory — setup & memories")
        self.minsize(920, 660)
        geometry = prefs.get("geometry")
        if isinstance(geometry, str) and re.fullmatch(
            r"\d+x\d+[+-]\d+[+-]\d+", geometry
        ):
            self.geometry(geometry)

        self._vars: dict[str, tk.StringVar] = {}
        self._entries: dict[str, ttk.Entry] = {}
        self._row_widgets: dict[str, dict] = {}
        self._row_show: dict[str, bool] = {}
        self._secret_attrs = {a for _, a, secret, _, _ in FIELDS if secret}
        self._marked: set[str] = set()
        self._action_buttons: list[ttk.Button] = []
        self._test_queue: queue.Queue = queue.Queue()
        self._mem_queue: queue.Queue = queue.Queue()
        self._cfg = cfg or Config.load(allow_partial=True)
        self._show_secrets = tk.BooleanVar(value=False)
        self._state = {"mongo": "idle", "r2": "idle"}
        self._active_targets: set[str] = set()
        self._mem_busy = False
        self._mem_selected_id: str | None = None
        self._search_job: str | None = None
        self._detail_job: str | None = None

        self._build_ui()
        self._load_values()
        self._refresh_completeness()
        self.after(200, self._drain_test_queue)
        self.after(200, self._drain_mem_queue)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())

    # ── Build the UI ────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        self._build_header()

        self._notebook = ttk.Notebook(self)
        self._notebook.grid(row=1, column=0, sticky="nsew")
        self.rowconfigure(1, weight=1)
        self.columnconfigure(0, weight=1)

        creds = ttk.Frame(self._notebook, padding=12)
        cfg_tab = ttk.Frame(self._notebook, padding=12)
        mem_tab = ttk.Frame(self._notebook, padding=12)
        self._notebook.add(creds, text="Credentials")
        self._notebook.add(cfg_tab, text="Config")
        self._notebook.add(mem_tab, text="Memories")
        self._build_credentials_tab(creds)
        self._build_config_tab(cfg_tab)
        self._build_memories_tab(mem_tab)

    def _build_header(self) -> None:
        p = palette()
        header = tk.Frame(self, bg=p["accent"])
        header.grid(row=0, column=0, sticky="ew")
        tk.Label(
            header,
            text="memory — setup & memories",
            bg=p["accent"],
            fg=p["accent_fg"],
            font=("TkDefaultFont", 14, "bold"),
        ).pack(side="left", padx=12, pady=8, anchor="w")
        tk.Label(
            header,
            text="MongoDB Atlas search index + Cloudflare R2 content store",
            bg=p["accent"],
            fg=p["accent_fg"],
            font=("TkDefaultFont", 9),
        ).pack(side="left", pady=8)
        self._theme_btn = ttk.Button(
            header,
            text="Dark" if self._theme_name == "light" else "Light",
            command=self._toggle_theme,
        )
        self._theme_btn.pack(side="right", padx=12, pady=6)
        self._header = header

    def _build_credentials_tab(self, tab: ttk.Frame) -> None:
        pad = {"padx": 8, "pady": 4}
        ttk.Label(
            tab,
            text="Fields marked * are required. Leave endpoint blank to auto-derive "
            "it from the account id.",
            style="Muted.TLabel",
        ).grid(row=0, column=0, columnspan=3, sticky="w", **pad)

        row = 1
        last_section = ""
        for label, attr, secret, help_text, section in FIELDS:
            if section != last_section:
                ttk.Label(tab, text=section, style="Bold.TLabel").grid(
                    row=row,
                    column=0,
                    columnspan=3,
                    sticky="w",
                    padx=8,
                    pady=(12, 2),
                )
                row += 1
                last_section = section

            label_widget = ttk.Label(tab, text=label)
            label_widget.grid(row=row, column=0, sticky="e", **pad)
            var = tk.StringVar()
            self._vars[attr] = var
            entry = ttk.Entry(
                tab, textvariable=var, width=52, show="•" if secret else ""
            )
            if attr == "r2_presign_ttl":
                entry.configure(
                    validate="key", validatecommand=(self.register(validate_ttl), "%P")
                )
            entry.grid(row=row, column=1, sticky="ew", **pad)
            self._entries[attr] = entry
            if attr != "r2_presign_ttl":
                Tooltip(entry, help_text)
            ttk.Label(tab, text=help_text, style="Muted.TLabel").grid(
                row=row, column=2, sticky="w", **pad
            )

            actions = ttk.Frame(tab)
            actions.grid(row=row, column=3, sticky="w", **pad)
            copy_btn = ttk.Button(
                actions,
                text="Copy",
                width=6,
                command=lambda a=attr: self._copy_field(a),
            )
            copy_btn.pack(side="left", padx=(0, 4))
            self._action_buttons.append(copy_btn)
            eye = None
            if secret:
                eye = ttk.Button(
                    actions,
                    text="Show",
                    width=6,
                    command=lambda a=attr: self._toggle_row_secret(a),
                )
                eye.pack(side="left")
                self._action_buttons.append(eye)
            self._row_widgets[attr] = {
                "label": label_widget,
                "entry": entry,
                "eye": eye,
            }

            entry.bind("<Return>", lambda _e, a=attr: self._on_save())
            entry.bind("<Control-Return>", lambda _e: self._on_save_and_test())
            row += 1

        # Auto-derived endpoint hint (updates live as account id changes).
        self._endpoint_hint = ttk.Label(tab, text="", style="Muted.TLabel")
        self._endpoint_hint.grid(row=row, column=1, sticky="w", padx=8, pady=(0, 2))
        row += 1

        # Live completeness footer.
        ttk.Separator(tab, orient="horizontal").grid(
            row=row, column=0, columnspan=4, sticky="ew", padx=8, pady=(8, 2)
        )
        p = palette()
        self._complete_lbl = tk.Label(
            tab, text="", anchor="w", bg=p["panel"], fg=p["muted"], padx=8, pady=3
        )
        self._complete_lbl.grid(row=row + 1, column=0, columnspan=4, sticky="ew")
        row += 2

        ttk.Checkbutton(
            tab,
            text="Show secrets",
            variable=self._show_secrets,
            command=self._toggle_secrets,
        ).grid(row=row, column=0, columnspan=4, sticky="w", **pad)
        row += 1

        # Testing controls + per-backend status chips.
        test_btns = ttk.Frame(tab)
        test_btns.grid(row=row, column=0, columnspan=4, sticky="w", padx=8, pady=(8, 2))
        for text, target in (
            ("Test MongoDB", "mongo"),
            ("Test R2", "r2"),
            ("Test All", "all"),
        ):
            btn = ttk.Button(
                test_btns, text=text, command=lambda t=target: self._on_test(t)
            )
            btn.pack(side="left", padx=(0, 6))
            self._action_buttons.append(btn)
        self._mongo_chip = tk.Label(
            test_btns, text="", fg=p["muted"], bg=p["chip_idle"], padx=6, pady=2
        )
        self._mongo_chip.pack(side="left", padx=(4, 10))
        self._r2_chip = tk.Label(
            test_btns, text="", fg=p["muted"], bg=p["chip_idle"], padx=6, pady=2
        )
        self._r2_chip.pack(side="left", padx=(0, 10))
        row += 1

        self._progress = ttk.Progressbar(tab, mode="indeterminate")
        self._progress.grid(
            row=row, column=0, columnspan=4, sticky="ew", padx=8, pady=(4, 2)
        )
        self._progress.grid_remove()
        row += 1

        btns = ttk.Frame(tab)
        btns.grid(row=row, column=0, columnspan=4, sticky="ew", padx=8, pady=(4, 2))
        save_btn = ttk.Button(
            btns, text="Save", style="Accent.TButton", command=self._on_save
        )
        save_btn.pack(side="left", padx=(0, 6))
        self._action_buttons.append(save_btn)
        save_test = ttk.Button(
            btns, text="Save & Test All", command=self._on_save_and_test
        )
        save_test.pack(side="left", padx=6)
        self._action_buttons.append(save_test)
        ttk.Button(btns, text="Cancel", command=self._on_close).pack(
            side="left", padx=6
        )
        ttk.Button(btns, text="Copy path", command=self._copy_config_path).pack(
            side="right"
        )
        ttk.Button(btns, text="Open Config File", command=self._on_open_config).pack(
            side="right", padx=(0, 6)
        )
        row += 1

        # Status panel with per-line coloring.
        ttk.Label(tab, text="Status:").grid(row=row, column=0, sticky="ne", **pad)
        self.status = tk.Text(
            tab,
            height=9,
            width=70,
            state="disabled",
            wrap="word",
            relief="sunken",
            borderwidth=1,
            bg=p["panel"],
            fg=p["fg"],
            font=("TkDefaultFont", 10),
        )
        self.status.grid(row=row, column=1, columnspan=3, sticky="nsew", **pad)
        for tag, key in (
            ("ok", "success"),
            ("err", "danger"),
            ("warn", "warn"),
            ("dim", "muted"),
        ):
            self.status.tag_configure(tag, foreground=p[key])
        tab.rowconfigure(row, weight=1)
        tab.columnconfigure(1, weight=1)
        self._set_status("Ready. Edit fields, then test a connection.")

        # Traces for live completeness + endpoint derivation.
        for attr in (
            "mongodb_uri",
            "r2_account_id",
            "r2_access_key_id",
            "r2_secret_access_key",
        ):
            self._vars[attr].trace_add("write", self._refresh_completeness)
        self._vars["r2_account_id"].trace_add("write", self._update_endpoint_hint)
        self._vars["r2_endpoint"].trace_add("write", self._update_endpoint_hint)

    def _build_config_tab(self, tab: ttk.Frame) -> None:
        panel = ttk.Frame(tab, style="Panel.TFrame", padding=14)
        panel.pack(fill="both", expand=True)
        ttk.Label(
            panel, text="Resolved configuration (secrets masked)", style="Bold.TLabel"
        ).pack(anchor="w")
        self._config_rows = ttk.Frame(panel)
        self._config_rows.pack(fill="both", expand=True, pady=8)
        btns = ttk.Frame(panel)
        btns.pack(fill="x")
        for text, cmd in (
            ("Refresh", self._refresh_config_tab),
            ("Copy path", self._copy_config_path),
            ("Open in editor", self._on_open_config),
            ("Open folder", self._on_open_folder),
        ):
            ttk.Button(btns, text=text, command=cmd).pack(side="left", padx=(0, 6))
        self._config_status = ttk.Label(
            panel, text="", style="Muted.TLabel", wraplength=760
        )
        self._config_status.pack(anchor="w", pady=(8, 0))
        self._refresh_config_tab()

    def _build_memories_tab(self, tab: ttk.Frame) -> None:
        p = palette()
        toolbar = ttk.Frame(tab)
        toolbar.pack(fill="x")
        self._mem_query = tk.StringVar()
        query_entry = ttk.Entry(toolbar, textvariable=self._mem_query, width=28)
        query_entry.pack(side="left", padx=(0, 6))
        query_entry.bind("<Return>", lambda _e: self._load_memories())
        query_entry.bind("<KeyRelease>", lambda _e: self._schedule_search())
        ttk.Label(toolbar, text="type").pack(side="left", padx=(6, 2))
        self._mem_type = ttk.Combobox(
            toolbar, values=["all"] + TYPES, state="readonly", width=12
        )
        self._mem_type.set("all")
        self._mem_type.pack(side="left", padx=(0, 6))
        self._mem_type.bind("<<ComboboxSelected>>", lambda _e: self._load_memories())
        ttk.Label(toolbar, text="scope").pack(side="left", padx=(6, 2))
        self._mem_scope = ttk.Combobox(
            toolbar, values=["all"] + SCOPES, state="readonly", width=10
        )
        self._mem_scope.set("all")
        self._mem_scope.pack(side="left", padx=(0, 6))
        self._mem_scope.bind("<<ComboboxSelected>>", lambda _e: self._load_memories())
        ttk.Label(toolbar, text="limit").pack(side="left", padx=(6, 2))
        self._mem_limit = ttk.Spinbox(toolbar, from_=5, to=200, width=5)
        self._mem_limit.set(50)
        self._mem_limit.pack(side="left", padx=(0, 6))
        self._mem_refresh_btn = ttk.Button(
            toolbar, text="Refresh", command=self._load_memories
        )
        self._mem_refresh_btn.pack(side="left", padx=(0, 6))
        ttk.Button(toolbar, text="Copy ID", command=self._copy_mem_id).pack(
            side="left", padx=(0, 6)
        )
        self._mem_delete_btn = ttk.Button(
            toolbar,
            text="Delete",
            style="Danger.TButton",
            command=self._on_delete_memory,
        )
        self._mem_delete_btn.pack(side="left")
        self._mem_delete_btn.configure(state="disabled")

        self._mem_progress = ttk.Progressbar(tab, mode="indeterminate")
        self._mem_progress.pack(fill="x", pady=(4, 0))

        self._mem_status_lbl = ttk.Label(tab, text="", style="Muted.TLabel")
        self._mem_status_lbl.pack(anchor="w", pady=(6, 2))

        body = ttk.Frame(tab)
        body.pack(fill="both", expand=True)
        self._mem_tree = ttk.Treeview(
            body,
            columns=("id", "type", "scope", "snippet", "tags", "updated"),
            show="headings",
        )
        for col, width in (
            ("id", 90),
            ("type", 70),
            ("scope", 70),
            ("snippet", 400),
            ("tags", 170),
            ("updated", 140),
        ):
            self._mem_tree.heading(col, text=col)
            self._mem_tree.column(col, width=width, anchor="w")
        tree_scroll = ttk.Scrollbar(
            body, orient="vertical", command=self._mem_tree.yview
        )
        self._mem_tree.configure(yscrollcommand=tree_scroll.set)
        self._mem_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="left", fill="y")
        self._mem_tree.bind("<<TreeviewSelect>>", self._on_mem_select)

        ttk.Label(
            tab, text="Preview (frontmatter + markdown body):", style="Muted.TLabel"
        ).pack(anchor="w", pady=(6, 2))
        detail = ttk.Frame(tab)
        detail.pack(fill="both")
        self._mem_detail = tk.Text(
            detail,
            height=10,
            wrap="word",
            relief="sunken",
            borderwidth=1,
            bg=p["panel"],
            fg=p["fg"],
            font=("TkDefaultFont", 9),
        )
        dscroll = ttk.Scrollbar(
            detail, orient="vertical", command=self._mem_detail.yview
        )
        self._mem_detail.configure(yscrollcommand=dscroll.set)
        self._mem_detail.pack(side="left", fill="both", expand=True)
        dscroll.pack(side="left", fill="y")
        for tag, key in (
            ("ok", "success"),
            ("err", "danger"),
            ("warn", "warn"),
            ("dim", "muted"),
        ):
            self._mem_detail.tag_configure(tag, foreground=p[key])
        ttk.Button(tab, text="Copy content", command=self._copy_mem_content).pack(
            anchor="w", pady=(4, 0)
        )

    # ── Theme ───────────────────────────────────────────────────────────
    def _toggle_theme(self) -> None:
        self._theme_name = "dark" if self._theme_name == "light" else "light"
        apply_theme(self, self._theme_name)
        p = palette()
        self._header.configure(bg=p["accent"])
        for child in self._header.winfo_children():
            if isinstance(child, tk.Label):
                child.configure(bg=p["accent"], fg=p["accent_fg"])
        self._theme_btn.configure(
            text="Light" if self._theme_name == "dark" else "Dark"
        )
        self._restyle_texts()
        self._update_backend_chip("mongo")
        self._update_backend_chip("r2")
        self._refresh_completeness()
        self._refresh_config_tab()
        self._save_prefs()

    def _restyle_texts(self) -> None:
        p = palette()
        colors = {
            "ok": p["success"],
            "err": p["danger"],
            "warn": p["warn"],
            "dim": p["muted"],
        }
        for widget in (self.status, self._mem_detail):
            widget.configure(bg=p["panel"], fg=p["fg"])
            for tag, color in colors.items():
                widget.tag_configure(tag, foreground=color)

    def _save_prefs(self) -> None:
        prefs = dict(self._prefs)
        prefs["theme"] = self._theme_name
        try:
            prefs["geometry"] = self.geometry()
        except tk.TclError:
            pass
        save_prefs(prefs)

    def _on_close(self) -> None:
        self._save_prefs()
        try:
            self.destroy()
        except tk.TclError:
            pass

    # ── Values ──────────────────────────────────────────────────────────
    def _load_values(self) -> None:
        for _, attr, _, _, _ in FIELDS:
            val = getattr(self._cfg, attr, "")
            if attr == "r2_presign_ttl" and not val:
                val = DEFAULTS["r2_presign_ttl"]
            self._vars[attr].set(str(val) if val is not None else "")

    def _collect_config(self) -> Config:
        kwargs: dict = {}
        for _, attr, _, _, _ in FIELDS:
            raw = self._vars[attr].get().strip()
            if attr == "r2_presign_ttl":
                kwargs[attr] = coerce_ttl(raw)
            else:
                kwargs[attr] = raw
        return replace(self._cfg, **kwargs)

    # ── Validation helpers ──────────────────────────────────────────────
    def _refresh_completeness(self, *_args) -> None:
        p = palette()
        self._complete_lbl.configure(
            text=completeness_text(self._collect_config()), fg=p["fg"], bg=p["panel"]
        )

    def _update_endpoint_hint(self, *_args) -> None:
        resolved = derive_endpoint(
            self._vars["r2_account_id"].get(), self._vars["r2_endpoint"].get()
        )
        self._endpoint_hint.configure(
            text=f"Resolved endpoint: {resolved}" if resolved else ""
        )

    def _mark_required(self) -> None:
        p = palette()
        for attr in self._marked:
            row = self._row_widgets.get(attr)
            if row and row["label"] is not None:
                row["label"].configure(foreground=p["fg"])
            if row:
                row["entry"].configure(style="TEntry")
        self._marked = set()
        missing = set(self._collect_config().missing())
        for env in missing:
            attr = _REQUIRED_ENV_TO_ATTR.get(env)
            row = self._row_widgets.get(attr)
            if row is None:
                continue
            if row["label"] is not None:
                row["label"].configure(foreground=p["danger"])
            row["entry"].configure(style="Invalid.TEntry")
            self._marked.add(attr)

    # ── Clipboard helpers ───────────────────────────────────────────────
    def _copy_field(self, attr: str) -> None:
        value = self._vars[attr].get()
        if value:
            self.clipboard_clear()
            self.clipboard_append(value)
            self._set_status(f"Copied {attr} to clipboard.", kind="ok")
        else:
            self._set_status(f"{attr} is empty — nothing to copy.", kind="warn")

    def _copy_config_path(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(str(config_path()))
        self._set_status(f"Copied config path:\n{config_path()}", kind="ok")

    # ── Secrets toggling ────────────────────────────────────────────────
    def _toggle_row_secret(self, attr: str) -> None:
        entry = self._entries[attr]
        show = not self._row_show.get(attr, False)
        self._row_show[attr] = show
        entry.configure(show="" if show else "•")
        btn = self._row_widgets[attr]["eye"]
        if btn is not None:
            btn.configure(text="Hide" if show else "Show")

    def _toggle_secrets(self) -> None:
        show = self._show_secrets.get()
        for attr in self._secret_attrs:
            self._row_show[attr] = show
            self._entries[attr].configure(show="" if show else "•")
            btn = self._row_widgets[attr]["eye"]
            if btn is not None:
                btn.configure(text="Hide" if show else "Show")

    # ── Config tab ──────────────────────────────────────────────────────
    def _refresh_config_tab(self) -> None:
        for child in self._config_rows.winfo_children():
            child.destroy()
        try:
            cfg = Config.load(allow_partial=True)
        except ConfigError as exc:
            self._config_status.configure(
                text=f"Could not read config: {exc}", foreground=palette()["danger"]
            )
            return
        data = mask_secrets(cfg.as_dict())
        data["r2_resolved_endpoint"] = (
            cfg.r2_resolved_endpoint or "(derived from account id)"
        )
        for key, value in data.items():
            row = ttk.Frame(self._config_rows)
            row.pack(fill="x", pady=1)
            ttk.Label(
                row, text=key, width=24, anchor="w", style="PanelMuted.TLabel"
            ).pack(side="left")
            ttk.Label(
                row, text=str(value), anchor="w", style="Panel.TLabel", wraplength=620
            ).pack(side="left", fill="x", expand=True)
        path = config_path()
        state = "exists" if path.exists() else "not created yet — use Save"
        self._config_status.configure(
            text=f"Config file: {path}  ·  {state}", foreground=palette()["muted"]
        )

    def _on_open_config(self) -> None:
        path = config_path()
        if not path.exists():
            self._set_status(
                f"Config file not created yet — use Save first.\n{path}", kind="warn"
            )
            return
        if _open_in_editor(str(path)):
            self._set_status(f"Opened {path} in your editor.", kind="ok")
        else:
            self._set_status(f"Could not find an opener. File:\n{path}", kind="warn")

    def _on_open_folder(self) -> None:
        folder = config_dir()
        if not folder.exists():
            self._config_status.configure(text="Config folder not created yet.")
            return
        if _open_in_editor(str(folder)):
            self._config_status.configure(text=f"Opened {folder}")
        else:
            self._config_status.configure(
                text=f"No opener available — folder: {folder}"
            )

    # ── Actions: credentials ────────────────────────────────────────────
    def _on_test(self, target: str = "all") -> None:
        cfg = self._collect_config()
        targets = ["mongo", "r2"] if target == "all" else [target]
        self._active_targets = set(targets)
        missing = []
        if "mongo" in targets and not cfg.is_mongo_configured():
            missing.append("MONGODB_URI")
        if "r2" in targets and not cfg.is_r2_configured():
            missing += ["R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"]
        if missing:
            self._mark_required()
            self._set_status(
                f"✗ Missing required for this test: {', '.join(missing)}\n"
                "Fill those fields (or use a different test button) and try again.",
                kind="err",
            )
            return

        self._mark_required()
        for t in targets:
            self._state[t] = "testing"
            self._update_backend_chip(t)
        label = {"mongo": "MongoDB", "r2": "R2", "all": "all"}[target]
        self._set_status(f"Testing {label}…", kind="info")
        self._set_buttons_state("disabled")
        self._progress.grid()
        self._progress.start(12)
        threading.Thread(
            target=self._run_checks, args=(cfg, targets), daemon=True
        ).start()

    def _run_checks(self, cfg: Config, targets: list[str]) -> None:
        """Runs in a background thread; pushes per-backend results to the queue."""
        from .store import diagnose_mongo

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
                results.append(("r2", rd.ok, rd.message()))
            except R2Error as exc:
                results.append(("r2", False, f"✗ R2 error: {exc}"))
            except Exception as exc:  # noqa: BLE001
                results.append(("r2", False, f"✗ R2 error: {exc}"))

        for result in results:
            self._test_queue.put(result)
        self._test_queue.put(("__done__", True, ""))

    def _drain_test_queue(self) -> None:
        try:
            while True:
                target, ok, msg = self._test_queue.get_nowait()
                if target == "__done__":
                    tested = {self._state[t] for t in self._active_targets}
                    all_ok = all(s == "ok" for s in tested)
                    if all_ok:
                        self._append_status(
                            "Tested backend(s) passed — you can Save.", kind="ok"
                        )
                    else:
                        self._append_status(
                            "Fix the failing backend(s) shown above, then re-test.",
                            kind="err",
                        )
                    self._active_targets = set()
                    self._set_buttons_state("normal")
                    self._progress.stop()
                    self._progress.grid_remove()
                    self._mark_required()
                    continue
                self._state[target] = "ok" if ok else "fail"
                self._update_backend_chip(target)
                self._append_status(msg + "\n", kind="ok" if ok else "err")
        except queue.Empty:
            pass
        try:
            self.after(200, self._drain_test_queue)
        except tk.TclError:
            return

    def _update_backend_chip(self, target: str) -> None:
        chip = self._mongo_chip if target == "mongo" else self._r2_chip
        p = palette()
        state = self._state[target]
        color = {
            "idle": p["muted"],
            "testing": p["accent"],
            "ok": p["success"],
            "fail": p["danger"],
        }[state]
        bg = {
            "idle": p["chip_idle"],
            "testing": p["chip_idle"],
            "ok": p["chip_ok"],
            "fail": p["chip_fail"],
        }[state]
        text = {
            "idle": "idle",
            "testing": "testing…",
            "ok": "✓ ok",
            "fail": "✗ failed",
        }[state]
        chip.configure(text=text, foreground=color, background=bg)

    def _on_save_and_test(self) -> None:
        cfg = self._collect_config()
        missing = cfg.missing()
        if missing:
            self._mark_required()
            self._set_status(f"✗ Cannot save: missing {', '.join(missing)}", kind="err")
            return
        try:
            path = cfg.save()
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"✗ Save failed: {exc}", kind="err")
            return
        self._mark_required()
        self._set_status(f"✓ Saved to {path} (+ creds.db)\n\nNow running Test All…", kind="ok")
        self._on_test("all")

    def _on_save(self) -> None:
        cfg = self._collect_config()
        missing = cfg.missing()
        if missing:
            self._mark_required()
            self._set_status(f"✗ Cannot save: missing {', '.join(missing)}", kind="err")
            return
        try:
            path = cfg.save()
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"✗ Save failed: {exc}", kind="err")
            return
        self._mark_required()
        self._set_status(
            f"✓ Saved to {path} (+ creds.db)\n\n"
            "Next: register the MCP server in your LLM tool "
            "(see references/mcp-registration.md).",
            kind="ok",
        )

    # ── Memories tab ────────────────────────────────────────────────────
    def _mem_status(self, text: str, kind: str = "info") -> None:
        colors = {
            "info": palette()["fg"],
            "ok": palette()["success"],
            "err": palette()["danger"],
            "warn": palette()["warn"],
            "dim": palette()["muted"],
        }
        self._mem_status_lbl.configure(text=text, foreground=colors[kind])

    def _schedule_search(self) -> None:
        if self._search_job is not None:
            try:
                self.after_cancel(self._search_job)
            except tk.TclError:
                pass
        self._search_job = self.after(400, self._load_memories)

    def _load_memories(self) -> None:
        if self._mem_busy:
            return
        self._mem_busy = True
        query = self._mem_query.get().strip()
        type_v = None if self._mem_type.get() == "all" else self._mem_type.get()
        scope_v = None if self._mem_scope.get() == "all" else self._mem_scope.get()
        limit = clamp_limit(self._mem_limit.get())
        self._mem_status("Loading…", kind="dim")
        self._mem_refresh_btn.configure(state="disabled")
        self._mem_progress.start(12)
        threading.Thread(
            target=self._fetch_memories,
            args=(query, type_v, scope_v, limit),
            daemon=True,
        ).start()

    def _fetch_memories(self, query: str, type_v, scope_v, limit: int) -> None:
        try:
            store = MemoryStore(Config.load())
            if query:
                rows = store.search(query, scope=scope_v, type=type_v, limit=limit)
            else:
                rows = store.list(scope=scope_v, type=type_v, limit=limit)
            self._mem_queue.put(("rows", rows))
        except (ConfigError, StoreError, NotFound) as exc:
            self._mem_queue.put(("error", f"{exc}"))
        except Exception as exc:  # noqa: BLE001
            self._mem_queue.put(("error", f"{type(exc).__name__}: {exc}"))
        finally:
            self._mem_queue.put(("__done__", True))

    def _drain_mem_queue(self) -> None:
        try:
            while True:
                kind, payload = self._mem_queue.get_nowait()
                if kind == "__done__":
                    self._mem_busy = False
                    self._mem_progress.stop()
                    self._mem_refresh_btn.configure(state="normal")
                elif kind == "rows":
                    self._populate_mem_tree(payload)
                elif kind == "detail":
                    self._show_mem_detail(payload)
                elif kind == "detail_error":
                    self._mem_detail.configure(state="normal")
                    self._mem_detail.delete("1.0", "end")
                    self._mem_detail.insert(
                        "end", f"Could not load content: {payload}\n", "err"
                    )
                    self._mem_detail.configure(state="disabled")
                elif kind == "deleted":
                    self._mem_status(f"Deleted {payload}.", kind="ok")
                    self._mem_selected_id = None
                    self._mem_delete_btn.configure(state="disabled")
                    self._load_memories()
                elif kind == "error":
                    self._mem_status(payload, kind="err")
        except queue.Empty:
            pass
        try:
            self.after(200, self._drain_mem_queue)
        except tk.TclError:
            return

    def _populate_mem_tree(self, rows: list[dict]) -> None:
        self._mem_tree.delete(*self._mem_tree.get_children())
        for r in rows:
            updated = (r.get("updated_at") or r.get("created_at") or "").replace(
                "T", " "
            )[:16]
            self._mem_tree.insert(
                "",
                "end",
                iid=str(r.get("id")),
                values=(
                    str(r.get("id", ""))[:12],
                    r.get("type", ""),
                    r.get("scope", ""),
                    r.get("snippet") or r.get("title") or "",
                    ", ".join(r.get("tags", []) or []),
                    updated,
                ),
            )
        count = len(rows)
        text = "1 memory." if count == 1 else f"{count} memories."
        self._mem_status(text, kind="info")

    def _on_mem_select(self, _event=None) -> None:
        selection = self._mem_tree.selection()
        self._mem_delete_btn.configure(state="normal" if selection else "disabled")
        if not selection:
            return
        mid = selection[0]
        self._mem_selected_id = mid
        self._mem_detail.configure(state="normal")
        self._mem_detail.delete("1.0", "end")
        self._mem_detail.insert("end", "Loading content…", "dim")
        self._mem_detail.configure(state="disabled")
        if self._detail_job is not None:
            try:
                self.after_cancel(self._detail_job)
            except tk.TclError:
                pass
        self._detail_job = self.after(250, lambda: self._fetch_detail(mid))

    def _fetch_detail(self, mid: str) -> None:
        try:
            store = MemoryStore(Config.load())
            self._mem_queue.put(("detail", store.get(mid)))
        except Exception as exc:  # noqa: BLE001
            self._mem_queue.put(("detail_error", str(exc)))

    def _show_mem_detail(self, doc: dict) -> None:
        self._mem_detail.configure(state="normal")
        self._mem_detail.delete("1.0", "end")
        for key, value in doc.items():
            if key == "content":
                continue
            if value is None or value == "":
                continue
            self._mem_detail.insert("end", f"{key}: ", ("dim",))
            self._mem_detail.insert("end", f"{value}\n")
        content = doc.get("content")
        if content:
            self._mem_detail.insert("end", "--- content ---\n", ("dim",))
            self._mem_detail.insert("end", content)
        else:
            self._mem_detail.insert("end", "(no content in R2)", "warn")
        self._mem_detail.configure(state="disabled")

    def _on_delete_memory(self) -> None:
        mid = self._mem_selected_id
        if not mid:
            return
        if not messagebox.askyesno(
            "Delete memory",
            f"Delete memory {mid}?\nThis removes it from MongoDB and R2.",
            parent=self,
        ):
            return
        self._mem_status("Deleting…", kind="dim")
        threading.Thread(target=self._delete_memory, args=(mid,), daemon=True).start()

    def _delete_memory(self, mid: str) -> None:
        try:
            store = MemoryStore(Config.load())
            store.delete(mid)
            self._mem_queue.put(("deleted", mid))
        except Exception as exc:  # noqa: BLE001
            self._mem_queue.put(("error", f"Delete failed: {exc}"))

    def _copy_mem_id(self) -> None:
        mid = self._mem_selected_id
        if not mid:
            return
        self.clipboard_clear()
        self.clipboard_append(mid)
        self._mem_status(f"Copied id {mid}.", kind="ok")

    def _copy_mem_content(self) -> None:
        text = self._mem_detail.get("1.0", "end-1c")
        if not text.strip():
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self._mem_status("Copied content to clipboard.", kind="ok")

    # ── Status panel helpers ────────────────────────────────────────────
    def _set_status(self, text: str, kind: str = "info") -> None:
        tag = {"info": None, "ok": "ok", "err": "err", "warn": "warn", "dim": "dim"}[
            kind
        ]
        self.status.configure(state="normal")
        self.status.delete("1.0", "end")
        if tag:
            self.status.insert("1.0", text, tag)
        else:
            self.status.insert("1.0", text)
        self.status.configure(state="disabled")

    def _append_status(self, text: str, kind: str = "info") -> None:
        tag = {"info": None, "ok": "ok", "err": "err", "warn": "warn", "dim": "dim"}[
            kind
        ]
        self.status.configure(state="normal")
        current = self.status.get("1.0", "end-1c")
        if current.startswith(("Testing", "Ready.")):
            self.status.delete("1.0", "end")
        if tag:
            self.status.insert("end", text + "\n", tag)
        else:
            self.status.insert("end", text + "\n")
        self.status.configure(state="disabled")

    def _set_buttons_state(self, state: str) -> None:
        for btn in self._action_buttons:
            btn.configure(state=state)


def main() -> int:
    """Open the setup window. Returns 0."""
    try:
        app = SetupWindow()
        app.mainloop()
    except tk.TclError as exc:
        # No display / tkinter not available (e.g. missing python3-tk).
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
