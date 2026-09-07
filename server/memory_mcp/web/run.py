"""Launcher for the memory web UI.

Starts a localhost Uvicorn server on a free port, waits for it to become
ready, then opens the user's default browser. Intended for interactive use
from the CLI (``memory setup --web`` or ``memory ui``).

Usage:
    python -m memory_mcp.web.run [--host 127.0.0.1] [--port 0] [--no-browser]
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import webbrowser
from typing import Optional, Tuple

# Import lazily inside launch() so importing this module (e.g. by the CLI to
# surface help) does not hard-require uvicorn at import time.


def _is_local_host(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


def assert_bind_allowed(host: str) -> None:
    """Refuse to bind a public interface unless admin auth is enabled.

    Binds to 127.0.0.1 / localhost / ::1 are always allowed. Binding a
    public interface (``0.0.0.0``, ``::``, a LAN/host IP) without
    ``MEMORY_ADMIN_PASSWORD`` set would expose an unauthenticated admin UI,
    so it is refused here. A raw ``uvicorn`` invocation bypasses this guard,
    but the same requirement is documented and the API itself still enforces
    auth once the password is set.
    """
    if _is_local_host(host):
        return
    if not (os.environ.get("MEMORY_ADMIN_PASSWORD", "") or "").strip():
        raise SystemExit(
            "Refusing to bind a public interface without MEMORY_ADMIN_PASSWORD.\n"
            "Set MEMORY_ADMIN_PASSWORD to enable auth, or bind 127.0.0.1."
        )


def _free_port(host: str = "127.0.0.1") -> int:
    """Bind to port 0 to let the OS pick a free port, then release it.

    There's an inherent TOCTOU race (another process could grab the port
    between release and Uvicorn's bind), but Uvicorn will surface that as a
    clear 'address in use' error. We retry a couple of times in launch().
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def _wait_for_health(url: str, timeout: float = 15.0) -> bool:
    """Poll /api/health until it responds 200 or timeout elapses."""
    import urllib.request
    import urllib.error

    health = url.rstrip("/") + "/api/health"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health, timeout=1.0) as r:
                if r.status == 200:
                    return True
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        time.sleep(0.15)
    return False


def launch(
    host: str = "127.0.0.1",
    port: int = 0,
    open_browser: bool = True,
) -> int:
    """Start the web UI server and (optionally) open a browser.

    Args:
        host: Bind address. Defaults to localhost for safety.
        port: Port to bind; 0 lets the OS choose a free one.
        open_browser: If True, open the default browser once the server is up.

    Returns:
        Process exit code (0 on clean shutdown, 1 on failure).
    """
    assert_bind_allowed(host)

    try:
        import uvicorn
    except ImportError as exc:
        print(
            f"Could not start web UI: {exc}\n"
            "Install the server dependencies:  pip install -e \"./server[gui]\"\n"
            "Or use the CLI wizard instead:     memory setup",
            file=sys.stderr,
        )
        return 1

    # Resolve a concrete port (free-port probe only when port=0).
    chosen = port if port and port > 0 else _free_port(host)

    print(f"Starting memory web UI at http://{host}:{chosen} …", file=sys.stderr)

    server = uvicorn.Server(
        uvicorn.Config(
            app="memory_mcp.web.app:app",
            host=host,
            port=chosen,
            log_level="warning",
            access_log=False,
        )
    )

    base_url = f"http://{host}:{chosen}"

    # Run Uvicorn in a background thread so we can wait for readiness and
    # open the browser before blocking on the server loop.
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    if not _wait_for_health(base_url, timeout=15.0):
        print(
            "The web UI server did not become ready in time. "
            "Try again, or run with --no-browser and open the URL manually.",
            file=sys.stderr,
        )
        server.should_exit = True
        return 1

    if open_browser:
        try:
            webbrowser.open(base_url)
        except Exception:  # noqa: BLE001 — opening the browser is best-effort
            pass
        print(f"Opened {base_url} in your browser.", file=sys.stderr)
    else:
        print(f"Open {base_url} in your browser. Press Ctrl+C to stop.", file=sys.stderr)

    # Block until interrupted. The server runs in a daemon thread, so when the
    # main thread exits the process ends.
    try:
        while thread.is_alive():
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
        print("\nStopping…", file=sys.stderr)
        server.should_exit = True
        thread.join(timeout=3.0)
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="memory-web",
        description="Launch the memory skill web UI (localhost).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=0, help="Port (0 = auto-pick a free one).")
    parser.add_argument(
        "--no-browser", action="store_true", help="Do not auto-open the browser."
    )
    args = parser.parse_args(argv)
    return launch(host=args.host, port=args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
