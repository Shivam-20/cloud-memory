"""Register the memory MCP server (stdio) with installed LLM tools.

The MCP server is a local stdio process: ``python -m memory_mcp.server``
(console script ``memory-mcp``). This module writes the server entry into
each detected tool's config so the tool's agent can call ``memory_*`` tools
directly.

Usage (via the ``memory`` CLI)::

    memory mcp install          # register with every detected tool
    memory mcp uninstall        # remove from every detected tool
    memory mcp status           # show which tools have it registered
    memory mcp list-tools       # show all known tools + detection

Credentials are read from ``~/.config/memory/creds.db`` / ``config.toml`` or
env vars at server startup — they are never written into the MCP config.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SERVER_NAME = "memory"
SERVER_ARGS = ["-m", "memory_mcp.server"]


def server_command() -> str:
    """The python interpreter that can import the installed ``memory_mcp``."""
    return sys.executable or "python"


def server_entry() -> Dict[str, Any]:
    return {"command": server_command(), "args": list(SERVER_ARGS), "env": {}}


def _home() -> Path:
    return Path(os.environ.get("HOME", str(Path.home())))


# ── JSON config helpers ──────────────────────────────────────────────────
def _load_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (ValueError, OSError):
        return {}


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Preserve existing perms if present (many of these hold secrets).
    try:
        mode = path.stat().st_mode
    except OSError:
        mode = 0o600
    path.write_text(json.dumps(data, indent=2) + "\n")
    os.chmod(path, mode & 0o777)


def _merge_mcp_servers(path: Path, key: str = "mcpServers") -> bool:
    """Add ``SERVER_NAME`` to ``data[key]`` (a dict of name -> entry)."""
    data = _load_json(path)
    servers = data.get(key)
    if not isinstance(servers, dict):
        servers = {}
    if SERVER_NAME in servers:
        return False  # already present
    servers[SERVER_NAME] = server_entry()
    data[key] = servers
    _write_json(path, data)
    return True


def _remove_mcp_servers(path: Path, key: str = "mcpServers") -> bool:
    data = _load_json(path)
    servers = data.get(key)
    if isinstance(servers, dict) and SERVER_NAME in servers:
        del servers[SERVER_NAME]
        data[key] = servers
        _write_json(path, data)
        return True
    return False


def _has_mcp_servers(path: Path, key: str = "mcpServers") -> bool:
    data = _load_json(path)
    servers = data.get(key)
    return isinstance(servers, dict) and SERVER_NAME in servers


# ── Tool registry ────────────────────────────────────────────────────────
# Each tool: id, label, detect(), and install/uninstall/present callables.
# ``cli`` tools register via their own ``mcp add`` command; ``json`` tools get
# the entry written directly into their config file.

def _cli_install(cli: str, entry_extra: Optional[List[str]] = None) -> bool:
    """Run ``<cli> mcp add memory -- python -m memory_mcp.server``."""
    if shutil.which(cli) is None:
        return False
    args = [cli, "mcp", "add", SERVER_NAME, "--", server_command(), *SERVER_ARGS]
    if entry_extra:
        args += entry_extra
    try:
        subprocess.run(args, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


def _cli_uninstall(cli: str) -> bool:
    if shutil.which(cli) is None:
        return False
    try:
        subprocess.run(
            [cli, "mcp", "remove", SERVER_NAME],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            [cli, "mcp", "remove", SERVER_NAME, "--yes"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False
    return True


def _cli_present(cli: str) -> bool:
    if shutil.which(cli) is None:
        return False
    try:
        out = subprocess.run(
            [cli, "mcp", "list"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout or ""
    except OSError:
        return False
    return SERVER_NAME in out


def _json_tool(config: Path, key: str = "mcpServers") -> Dict[str, Any]:
    return {
        "install": lambda: _merge_mcp_servers(config, key),
        "uninstall": lambda: _remove_mcp_servers(config, key),
        "present": lambda: _has_mcp_servers(config, key),
    }


def _tool(id: str, label: str, detect: Callable[[], bool],
          install: Callable[[], bool], uninstall: Callable[[], bool],
          present: Callable[[], bool], config_hint: str = "") -> Dict[str, Any]:
    return {
        "id": id,
        "label": label,
        "detect": detect,
        "install": install,
        "uninstall": uninstall,
        "present": present,
        "config_hint": config_hint,
    }


def build_tools() -> List[Dict[str, Any]]:
    home = _home()
    claude_json = Path(os.environ.get("CLAUDE_CONFIG_DIR", home / ".claude.json"))
    tools: List[Dict[str, Any]] = []

    # Claude Code
    tools.append(_tool(
        "claude", "Claude Code",
        detect=lambda: shutil.which("claude") is not None or claude_json.exists(),
        install=lambda: _cli_install("claude") or _merge_mcp_servers(claude_json),
        uninstall=lambda: _cli_uninstall("claude") or _remove_mcp_servers(claude_json),
        present=lambda: _cli_present("claude") or _has_mcp_servers(claude_json),
        config_hint="~/.claude.json (mcpServers)",
    ))

    # OpenAI Codex
    codex_cfg = home / ".codex" / "config.toml"
    tools.append(_tool(
        "codex", "OpenAI Codex",
        detect=lambda: shutil.which("codex") is not None or (home / ".codex").exists(),
        install=lambda: _cli_install("codex") or _toml_mcp_install(codex_cfg),
        uninstall=lambda: _cli_uninstall("codex") or _toml_mcp_remove(codex_cfg),
        present=lambda: _cli_present("codex") or _toml_mcp_present(codex_cfg),
        config_hint="~/.codex/config.toml (mcp_servers.memory)",
    ))

    # Cursor
    cursor_cfg = home / ".cursor" / "mcp.json"
    tools.append(_tool(
        "cursor", "Cursor",
        detect=lambda: shutil.which("cursor") is not None or (home / ".cursor").exists(),
        **_json_tool(cursor_cfg),
        config_hint="~/.cursor/mcp.json",
    ))

    # Continue
    continue_cfg = home / ".continue" / "config.json"
    tools.append(_tool(
        "continue", "Continue",
        detect=lambda: (home / ".continue").exists(),
        install=lambda: _continue_install(continue_cfg),
        uninstall=lambda: _continue_remove(continue_cfg),
        present=lambda: _continue_present(continue_cfg),
        config_hint="~/.continue/config.json",
    ))

    # Cline / Roo (VS Code globalStorage)
    storage = home / ".config" / "Code" / "User" / "globalStorage"
    for ext, fname, label in (
        ("saoudrizwan.claude-dev", "cline_mcp_settings.json", "Cline"),
        ("rooveterinaryinc.roo-cline", "roo_cline_mcp_settings.json", "Roo"),
    ):
        cfg = storage / ext / fname
        tools.append(_tool(
            "cline" if ext.startswith("saoudrizwan") else "roo", label,
            detect=lambda p=cfg: p.exists() or (home / ".config" / "Code").exists(),
            **_json_tool(cfg),
            config_hint=str(cfg),
        ))

    # Kilocode
    kilo_cfg = home / ".kilocode" / "mcp.json"
    tools.append(_tool(
        "kilocode", "Kilocode",
        detect=lambda: (home / ".kilocode").exists(),
        **_json_tool(kilo_cfg),
        config_hint="~/.kilocode/mcp.json",
    ))

    # ZCode
    zcode_cfg = home / ".zcode" / "cli" / "config.json"
    tools.append(_tool(
        "zcode", "ZCode",
        detect=lambda: (home / ".zcode").exists(),
        install=lambda: _zcode_install(zcode_cfg),
        uninstall=lambda: _zcode_remove(zcode_cfg),
        present=lambda: _zcode_present(zcode_cfg),
        config_hint="~/.zcode/cli/config.json (mcp.servers)",
    ))

    return tools


# ── Continue (array under experimental.modelContextProtocolServers) ─────
def _continue_install(path: Path) -> bool:
    data = _load_json(path)
    exp = data.get("experimental") or {}
    servers = exp.get("modelContextProtocolServers") or []
    if not isinstance(servers, list):
        servers = []
    if any(s.get("transport", {}).get("args", []) == SERVER_ARGS for s in servers):
        return False
    servers.append({"transport": server_entry()})
    exp["modelContextProtocolServers"] = servers
    data["experimental"] = exp
    _write_json(path, data)
    return True


def _continue_remove(path: Path) -> bool:
    data = _load_json(path)
    exp = data.get("experimental") or {}
    servers = exp.get("modelContextProtocolServers") or []
    before = len(servers)
    exp["modelContextProtocolServers"] = [
        s for s in servers
        if s.get("transport", {}).get("args", []) != SERVER_ARGS
    ]
    data["experimental"] = exp
    if len(exp["modelContextProtocolServers"]) != before:
        _write_json(path, data)
        return True
    return False


def _continue_present(path: Path) -> bool:
    data = _load_json(path)
    servers = data.get("experimental", {}).get("modelContextProtocolServers") or []
    return any(s.get("transport", {}).get("args", []) == SERVER_ARGS for s in servers)


# ── ZCode (mcp.servers) ─────────────────────────────────────────────────
def _zcode_install(path: Path) -> bool:
    data = _load_json(path)
    mcp = data.get("mcp") or {}
    servers = mcp.get("servers") or {}
    if not isinstance(servers, dict):
        servers = {}
    if SERVER_NAME in servers:
        return False
    entry = server_entry()
    entry["type"] = "stdio"
    entry["enabled"] = True
    servers[SERVER_NAME] = entry
    mcp["servers"] = servers
    data["mcp"] = mcp
    _write_json(path, data)
    return True


def _zcode_remove(path: Path) -> bool:
    data = _load_json(path)
    servers = data.get("mcp", {}).get("servers") or {}
    if isinstance(servers, dict) and SERVER_NAME in servers:
        del servers[SERVER_NAME]
        data["mcp"]["servers"] = servers
        _write_json(path, data)
        return True
    return False


def _zcode_present(path: Path) -> bool:
    data = _load_json(path)
    servers = data.get("mcp", {}).get("servers") or {}
    return isinstance(servers, dict) and SERVER_NAME in servers


# ── Codex TOML (mcp_servers.memory) ─────────────────────────────────────
def _toml_mcp_install(path: Path) -> bool:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    text = path.read_text()
    if f"[mcp_servers.{SERVER_NAME}]" in text:
        return False
    block = (
        f'\n[mcp_servers.{SERVER_NAME}]\n'
        f'command = "{server_command()}"\n'
        f'args = [{", ".join(json.dumps(a) for a in SERVER_ARGS)}]\n'
    )
    path.write_text(text.rstrip() + block)
    return True


def _toml_mcp_remove(path: Path) -> bool:
    if not path.exists():
        return False
    import re
    text = path.read_text()
    new = re.sub(rf"\n?\[mcp_servers\.{re.escape(SERVER_NAME)}\][^\[]*", "", text)
    if new != text:
        path.write_text(new)
        return True
    return False


def _toml_mcp_present(path: Path) -> bool:
    return path.exists() and f"[mcp_servers.{SERVER_NAME}]" in path.read_text()


# ── High-level API ──────────────────────────────────────────────────────
def install_all(dry_run: bool = False) -> List[str]:
    installed: List[str] = []
    for t in build_tools():
        if not t["detect"]():
            continue
        if t["present"]():
            continue
        if dry_run:
            installed.append(f"{t['id']} (would install)")
            continue
        try:
            if t["install"]():
                installed.append(t["id"])
        except Exception:  # noqa: BLE001 — one bad tool must not break others
            installed.append(f"{t['id']} (error)")
    return installed


def uninstall_all(dry_run: bool = False) -> List[str]:
    removed: List[str] = []
    for t in build_tools():
        if not t["detect"]():
            continue
        if not t["present"]():
            continue
        if dry_run:
            removed.append(f"{t['id']} (would remove)")
            continue
        try:
            if t["uninstall"]():
                removed.append(t["id"])
        except Exception:  # noqa: BLE001
            removed.append(f"{t['id']} (error)")
    return removed


def status_all() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for t in build_tools():
        present = False
        try:
            present = t["present"]() if t["detect"]() else False
        except Exception:  # noqa: BLE001
            present = False
        out.append({
            "id": t["id"],
            "label": t["label"],
            "detected": t["detect"](),
            "registered": present,
            "config": t["config_hint"],
        })
    return out
