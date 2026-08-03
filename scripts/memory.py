#!/usr/bin/env python3
"""Thin shim so the skill can be invoked as `python scripts/memory.py ...`.

Resolves the installed `memory_mcp` package and forwards to its CLI. If the
package isn't importable (e.g. not pip-installed), it falls back to running
the package source from the sibling `server/` directory.
"""

import sys
from pathlib import Path

try:
    from memory_mcp.cli import main
except ImportError:
    # Add server/ to sys.path so the package is importable without install.
    server_dir = Path(__file__).resolve().parent.parent / "server"
    if server_dir.is_dir():
        sys.path.insert(0, str(server_dir))
    try:
        from memory_mcp.cli import main
    except ImportError as exc:
        sys.exit(f"memory: cannot find memory_mcp package. Install with `pip install -e ./server`. ({exc})")

if __name__ == "__main__":
    # memctl.sh uses the sentinel arg "__mcp_server__" to launch the MCP server
    # (not the CLI) from this shim without needing a separate console script.
    if len(sys.argv) > 1 and sys.argv[1] == "__mcp_server__":
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        from memory_mcp.server import main as server_main
        server_main()
    else:
        main()
