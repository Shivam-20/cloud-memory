"""Opt-in workspace selection on the client machine only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from .config import config_dir
from .organization import workspace_slug


class BindingError(ValueError):
    pass


def binding_file() -> Path:
    return config_dir() / "workspace-bindings.json"


def remote_key(remote: str) -> str:
    """Normalize network origins without retaining credentials or URL parameters."""
    invalid = BindingError("Use an HTTPS or SSH remote with a repository path")
    value = remote.strip()
    if "://" not in value:
        match = re.fullmatch(r"(?:[^@/:]+@)?([\w.-]+):(.+)", value)
        if not match or match[1].lower() in ("file", "https", "ssh"):
            raise invalid
        value = f"ssh://{match[1]}/{match[2]}"
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        raise invalid from None
    if not host or url.scheme not in ("https", "ssh"):
        raise invalid
    path = url.path.strip("/").removesuffix(".git")
    if (not path or any(part in ("", ".", "..") for part in path.split("/"))
            or any(ch.isspace() for ch in host + path)):
        raise invalid
    if host == "github.com":
        path = path.casefold()
    if port is not None and (url.scheme, port) not in (("ssh", 22), ("https", 443)):
        host = f"{host}:{port}"
    return f"{host}/{path}"


def _git(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args], capture_output=True, text=True, timeout=3, check=True,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def _checkout() -> str:
    root = _git("rev-parse", "--show-toplevel")
    return str(Path(root or ".").resolve())


def _origin() -> str:
    raw = _git("config", "--local", "--get", "remote.origin.url")
    return remote_key(raw) if raw else ""


def _read() -> dict[str, dict[str, list[str]]]:
    try:
        data = json.loads(binding_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"checkout": {}, "repository": {}}
    except (OSError, ValueError) as exc:
        raise BindingError("Cannot read workspace-bindings.json") from exc
    if (not isinstance(data, dict) or set(data) != {"checkout", "repository"}
            or any(not isinstance(group, dict) for group in data.values())
            or any(not isinstance(names, list) or not names
                   or any(not isinstance(name, str) or not name.strip() for name in names)
                   for group in data.values() for names in group.values())):
        raise BindingError("Invalid workspace-bindings.json")
    return data


def change(workspace: str, *, local: bool = False, remote: str | None = None,
           remove: bool = False) -> dict:
    name = workspace.strip()
    if not workspace_slug(name):
        raise BindingError("A workspace is required")
    if local and remote is not None:
        raise BindingError("Choose --local or --remote")
    kind = "checkout" if local else "repository"
    key = _checkout() if local else (remote_key(remote) if remote is not None else _origin())
    if not key:
        raise BindingError("No Git origin. Use --local for this directory or specify --remote")
    data = _read()
    names = set(data[kind].get(key, []))
    if remove:
        if name not in names:
            raise BindingError("No matching workspace binding")
        names.remove(name)
    else:
        names.add(name)
    if names:
        data[kind][key] = sorted(names)
    else:
        del data[kind][key]
    dest = binding_file()
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = NamedTemporaryFile("w", dir=dest.parent, encoding="utf-8", delete=False)
    try:
        with tmp:
            json.dump(data, tmp, sort_keys=True, indent=2)
        os.replace(tmp.name, dest)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return {"kind": kind, "workspaces": sorted(names), "ambiguous": len(names) > 1}


def resolve() -> tuple[str, str] | None:
    data = _read()
    for kind, lookup in (("checkout", _checkout), ("repository", _origin)):
        if not data[kind]:
            continue
        names = data[kind].get(lookup(), [])
        if len(names) > 1:
            raise BindingError("Multiple workspace bindings. Specify --workspace or use workspace-unbind")
        if names:
            return names[0], kind
    return None
