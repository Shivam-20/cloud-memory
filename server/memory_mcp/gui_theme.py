# ruff: noqa: EXE002  (module not executable; ntfs mount ignores chmod)
"""ttk theme palettes for the memory setup GUI.

Two palettes (light/dark) drive the whole app. `apply_theme()` switches a
running root between them by re-styling every widget class in one place, so
the rest of the GUI never hardcodes colors — it reads from the current
palette via `palette()` (defaults to the most recently applied theme).
"""

from __future__ import annotations

LIGHT: dict[str, str] = {
    "bg": "#f7f7f9",
    "panel": "#ffffff",
    "fg": "#1f2328",
    "muted": "#59636e",
    "accent": "#0969da",
    "accent_fg": "#ffffff",
    "accent_hover": "#0a5dc2",
    "success": "#1a7f37",
    "danger": "#cf222e",
    "warn": "#9a6700",
    "border": "#d0d7de",
    "selection": "#b6d7ff",
    "entry": "#ffffff",
    "header": "#eef1f4",
    "chip_ok": "#e6f4ea",
    "chip_fail": "#fde8e8",
    "chip_idle": "#eef1f4",
}

DARK: dict[str, str] = {
    "bg": "#1c2128",
    "panel": "#24292f",
    "fg": "#e6edf3",
    "muted": "#8b949e",
    "accent": "#2f81f7",
    "accent_fg": "#ffffff",
    "accent_hover": "#2a74e0",
    "success": "#3fb950",
    "danger": "#f85149",
    "warn": "#d29922",
    "border": "#3d444d",
    "selection": "#1f6feb",
    "entry": "#0d1117",
    "header": "#2d333b",
    "chip_ok": "#143d1f",
    "chip_fail": "#4a1d1d",
    "chip_idle": "#2d333b",
}

PALETTES = {"light": LIGHT, "dark": DARK}

# The palette currently applied (set by apply_theme; light before any call).
_current: dict[str, str] = LIGHT


def palette(name: str | None = None) -> dict[str, str]:
    """Return the palette dict for ``name``, or the currently applied one."""
    return PALETTES.get(name, _current)


def apply_theme(root, name: str) -> None:
    """Apply (or live-switch) a named theme across the whole app."""
    global _current
    _current = PALETTES[name]
    p = _current
    root.configure(bg=p["bg"])
    root.tk_setPalette(
        background=p["bg"],
        foreground=p["fg"],
        activeBackground=p["selection"],
        activeForeground=p["fg"],
        selectBackground=p["selection"],
        selectForeground=p["fg"],
    )
    style = _style(root)
    _configure_style(style, p)


def _style(root):
    from tkinter import ttk

    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    return style


def _configure_style(style, p: dict[str, str]) -> None:
    """(Re)style every ttk widget class from the palette."""
    style.configure(
        ".", background=p["bg"], foreground=p["fg"], bordercolor=p["border"]
    )

    style.configure("TFrame", background=p["bg"], bordercolor=p["border"])
    style.configure("Panel.TFrame", background=p["panel"])
    style.configure("TLabel", background=p["bg"], foreground=p["fg"])
    style.configure("Panel.TLabel", background=p["panel"], foreground=p["fg"])
    style.configure("Muted.TLabel", background=p["bg"], foreground=p["muted"])
    style.configure("PanelMuted.TLabel", background=p["panel"], foreground=p["muted"])
    style.configure("Bold.TLabel", font=("TkDefaultFont", 10, "bold"))

    style.configure(
        "TButton",
        background=p["panel"],
        foreground=p["fg"],
        bordercolor=p["border"],
        focuscolor=p["accent"],
        padding=(10, 4),
    )
    style.map(
        "TButton",
        background=[
            ("pressed", p["selection"]),
            ("active", p["header"]),
            ("disabled", p["bg"]),
        ],
        foreground=[("disabled", p["muted"])],
    )
    style.configure(
        "Accent.TButton",
        background=p["accent"],
        foreground=p["accent_fg"],
        bordercolor=p["accent"],
        padding=(10, 4),
    )
    style.map(
        "Accent.TButton",
        background=[
            ("pressed", p["accent_hover"]),
            ("active", p["accent_hover"]),
            ("disabled", p["border"]),
        ],
        foreground=[("disabled", p["muted"])],
    )
    style.configure(
        "Danger.TButton",
        background=p["chip_fail"],
        foreground=p["danger"],
        bordercolor=p["danger"],
        padding=(10, 4),
    )
    style.map(
        "Danger.TButton",
        background=[("pressed", p["danger"]), ("active", p["chip_fail"])],
        foreground=[("pressed", p["accent_fg"])],
    )

    style.configure(
        "TEntry",
        fieldbackground=p["entry"],
        foreground=p["fg"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        insertcolor=p["fg"],
        padding=4,
    )
    style.map(
        "TEntry",
        bordercolor=[
            ("focus", p["accent"]),
            ("invalid", p["danger"]),
        ],
        lightcolor=[("focus", p["accent"])],
        darkcolor=[("focus", p["accent"])],
    )
    style.configure(
        "Invalid.TEntry",
        fieldbackground=p["entry"],
        foreground=p["fg"],
        bordercolor=p["danger"],
        lightcolor=p["danger"],
        darkcolor=p["danger"],
        padding=4,
    )
    style.configure(
        "TCheckbutton",
        background=p["bg"],
        foreground=p["fg"],
    )
    style.map(
        "TCheckbutton",
        background=[("active", p["bg"])],
    )

    style.configure(
        "TNotebook",
        background=p["bg"],
        bordercolor=p["border"],
        tabmargins=(4, 4, 4, 0),
    )
    style.configure(
        "TNotebook.Tab",
        background=p["header"],
        foreground=p["muted"],
        padding=(16, 6),
        borderwidth=0,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", p["panel"]), ("active", p["selection"])],
        foreground=[("selected", p["fg"])],
    )

    style.configure(
        "Treeview",
        background=p["panel"],
        fieldbackground=p["panel"],
        foreground=p["fg"],
        bordercolor=p["border"],
        rowheight=24,
    )
    style.map(
        "Treeview",
        background=[("selected", p["selection"])],
        foreground=[("selected", p["fg"])],
    )
    style.configure(
        "Treeview.Heading",
        background=p["header"],
        foreground=p["fg"],
        relief="flat",
        padding=4,
    )
    style.map("Treeview.Heading", background=[("active", p["selection"])])

    style.configure(
        "Horizontal.TProgressbar",
        background=p["accent"],
        troughcolor=p["header"],
        bordercolor=p["border"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
    )

    style.configure(
        "TCombobox",
        fieldbackground=p["entry"],
        background=p["panel"],
        foreground=p["fg"],
        arrowcolor=p["muted"],
        bordercolor=p["border"],
        padding=4,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", p["entry"])],
        foreground=[("readonly", p["fg"])],
        bordercolor=[("focus", p["accent"])],
    )

    style.configure(
        "TSpinbox",
        fieldbackground=p["entry"],
        foreground=p["fg"],
        background=p["panel"],
        arrowcolor=p["muted"],
        bordercolor=p["border"],
        padding=4,
    )
    style.map(
        "TSpinbox",
        bordercolor=[("focus", p["accent"])],
    )

    style.configure(
        "Tooltip.TLabel",
        background=p["entry"],
        foreground=p["fg"],
        bordercolor=p["border"],
        relief="solid",
        padding=(6, 3),
        font=("TkDefaultFont", 9),
    )
