"""Fail closed before activating releases predating protected collaboration.

This file runs standalone from the deployment host. Never import or execute a
rollback target for the initial compatibility check.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path


MIN_PROTOCOL = 1


def check_release(root: Path) -> None:
    package = root / "server" / "memory_mcp"
    try:
        code = ast.parse((package / "collaboration.py").read_text(encoding="utf-8"))
        versions = [
            node.value.value for node in code.body
            if isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "PROTECTED_PROTOCOL"
            and isinstance(node.value, ast.Constant)
        ]
    except (OSError, SyntaxError, UnicodeError) as exc:
        raise ValueError("missing or invalid collaboration module") from exc
    if len(versions) != 1 or type(versions[0]) is not int or versions[0] < MIN_PROTOCOL:
        raise ValueError("incompatible collaboration protocol")
    for path in ("web/collaboration.py", "web/app.py", "web/auth.py", "access.py", "release_guard.py"):
        if not (package / path).is_file():
            raise ValueError(f"missing protected release component {path}")


def check_startup(db) -> None:
    """Check the installed Python package and the service's effective database."""
    from memory_mcp.collaboration import PROTECTED_PROTOCOL
    if type(PROTECTED_PROTOCOL) is not int or PROTECTED_PROTOCOL < MIN_PROTOCOL:
        raise ValueError("incompatible installed package")
    if db.system_restore_journal.find_one({"_id": "restore"}, {"_id": 1}):
        raise ValueError("system restore still in progress")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--startup", action="store_true")
    args = parser.parse_args()
    try:
        check_release(args.release)
    except ValueError as exc:
        parser.exit(1, f"Activation refused: {exc}. Select a privacy-compatible build.\n")
    if args.startup:
        try:
            from memory_mcp.mongo_db import get_db
            check_startup(get_db())
        except Exception:
            # Avoid printing exception text containing connection details.
            parser.exit(1, "Startup refused: verify installed release, MongoDB and restore journal.\n")
