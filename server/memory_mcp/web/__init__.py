"""Web UI for the memory skill: a local FastAPI server + single-page app.

Launch with:
    memory setup --web
    memory ui
    python -m memory_mcp.web.run

The server binds to 127.0.0.1 (localhost only) and opens the user's default
browser. It reuses the existing Config / MemoryStore / R2Client logic — no
business logic is duplicated.

The FastAPI application object lives at ``memory_mcp.web.app:app`` (import it
explicitly rather than from this package root — ``app`` is both the submodule
name and would otherwise collide).
"""

__all__ = []
