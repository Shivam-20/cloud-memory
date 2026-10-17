"""FastMCP server: exposes the memory operations as MCP tools.

Run as a stdio server (the default for local MCP clients):

    memory-mcp

Each tool here mirrors a CLI subcommand so an LLM agent can call it
directly, while a human can run the equivalent CLI command.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import FastMCP

from .config import Config, ConfigError
from .store import MemoryStore

log = logging.getLogger(__name__)

# Single shared store per server process.
_store: Optional[MemoryStore] = None


def _store_obj() -> MemoryStore:
    global _store
    if _store is None:
        try:
            _store = MemoryStore(Config.load())
        except ConfigError as exc:
            # Surface as a clear error to the MCP client.
            raise RuntimeError(str(exc)) from exc
    return _store


def create_server() -> FastMCP:
    """Build and return the FastMCP app with all tools registered."""
    mcp = FastMCP("memory")

    # ── memory_store ─────────────────────────────────────────────────
    @mcp.tool()
    def memory_store(
        content: str,
        title: Optional[str] = None,
        type: str = "note",
        tags: Optional[List[str]] = None,
        scope: Optional[str] = None,
        project: Optional[str] = None,
        agent: Optional[str] = None,
        source: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Store a new memory. Writes a .md file to R2 and indexes it in MongoDB.

        Args:
            content: The memory body (markdown). Required.
            title: Short title. Defaults to the first line of content.
            type: One of note, fact, decision, task, preference, reference, code, conversation.
            tags: Optional list of tags.
            scope: global | project | agent | user (default: global).
            project: Project identifier (auto-detected from cwd if omitted by the client).
            agent: Which tool/agent is writing (e.g. "claude").
            source: Origin URL or file path.
            metadata: Freeform key/value extras.
        Returns the created memory (JSON).
        """
        return _json(
            _store_obj().store(
                content=content,
                title=title,
                type=type,
                tags=tags,
                scope=scope,
                project=project,
                agent=agent,
                source=source,
                metadata=metadata,
            )
        )

    # ── memory_search ────────────────────────────────────────────────
    @mcp.tool()
    def memory_search(
        query: str,
        tags: Optional[List[str]] = None,
        scope: Optional[str] = None,
        project: Optional[str] = None,
        type: Optional[str] = None,
        limit: int = 20,
        mode: str = "hybrid",
    ) -> str:
        """Search memories. Returns previews (metadata + snippet).

        Args:
            query: Search text. Empty query returns recent items.
            tags: Only match memories with any of these tags.
            scope / project / type: Optional filters.
            limit: Max results (1–200, default 20).
            mode: keyword (full-text), semantic (meaning / embeddings),
                or hybrid (default: both, RRF). Semantic/hybrid fall back to
                keyword if embeddings are off.
        """
        mode_v = (mode or "hybrid").strip().lower()
        if mode_v not in ("keyword", "semantic", "hybrid"):
            mode_v = "hybrid"
        return _json(
            _store_obj().search(
                query,
                tags=tags,
                scope=scope,
                project=project,
                type=type,
                limit=limit,
                mode=mode_v,
            )
        )

    # ── memory_get ───────────────────────────────────────────────────
    @mcp.tool()
    def memory_get(memory_id: str, include_content: bool = True) -> str:
        """Get a memory by id. Fetches full .md content from R2 by default.

        Args:
            memory_id: The memory id.
            include_content: If False, return metadata only (no R2 fetch).
        """
        return _json(_store_obj().get(memory_id, include_content=include_content))

    # ── memory_download ──────────────────────────────────────────────
    @mcp.tool()
    def memory_download(memory_id: str, url: bool = False) -> str:
        """Download a memory's .md content from R2, or get a presigned URL.

        Args:
            memory_id: The memory id.
            url: If True, return a presigned URL (default R2_PRESIGN_TTL) instead
                 of fetching the content inline.
        """
        return _json(_store_obj().download(memory_id, url=url))

    # ── memory_update ────────────────────────────────────────────────
    @mcp.tool()
    def memory_update(
        memory_id: str,
        content: Optional[str] = None,
        title: Optional[str] = None,
        type: Optional[str] = None,
        tags: Optional[List[str]] = None,
        scope: Optional[str] = None,
        project: Optional[str] = None,
        agent: Optional[str] = None,
        source: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Update an existing memory. Rewrites the R2 .md and updates the index.

        Only provided fields are changed; omitted fields keep their current value.
        """
        return _json(
            _store_obj().update(
                memory_id,
                content=content,
                title=title,
                type=type,
                tags=tags,
                scope=scope,
                project=project,
                agent=agent,
                source=source,
                metadata=metadata,
            )
        )

    # ── memory_delete ────────────────────────────────────────────────
    @mcp.tool()
    def memory_delete(memory_id: str) -> str:
        """Delete a memory from both MongoDB and R2."""
        return _json(_store_obj().delete(memory_id))

    # ── memory_archive / memory_unarchive ────────────────────────────
    @mcp.tool()
    def memory_archive(memory_id: str) -> str:
        """Archive a memory (soft-delete; content kept and recoverable)."""
        return _json(_store_obj().archive(memory_id))

    @mcp.tool()
    def memory_unarchive(memory_id: str) -> str:
        """Restore an archived memory to the active set."""
        return _json(_store_obj().unarchive(memory_id))

    # ── memory_list ──────────────────────────────────────────────────
    @mcp.tool()
    def memory_list(
        tags: Optional[List[str]] = None,
        scope: Optional[str] = None,
        project: Optional[str] = None,
        type: Optional[str] = None,
        status: str = "active",
        limit: int = 50,
    ) -> str:
        """List memories by filter (no full-text). Newest first.

        Args:
            tags / scope / project / type: Optional filters.
            status: "active" (default) | "archived" | "all".
            limit: Max results (1–500, default 50).
        """
        return _json(
            _store_obj().list(
                tags=tags, scope=scope, project=project, type=type,
                status=status, limit=limit,
            )
        )

    # ── memory_stats ─────────────────────────────────────────────────
    @mcp.tool()
    def memory_stats() -> str:
        """Aggregate counts by type / scope / project."""
        return _json(_store_obj().stats())

    return mcp


# ── Helpers ─────────────────────────────────────────────────────────────
def _json(obj: Any) -> str:
    """Serialise to a JSON string (FastMCP tool return values are strings)."""
    import json

    def _default(o: Any) -> Any:
        if isinstance(o, datetime):
            return o.isoformat()
        return str(o)

    return json.dumps(obj, default=_default, ensure_ascii=False)


# ── Entry point ─────────────────────────────────────────────────────────
def main() -> None:
    """Console-script entry: run the stdio MCP server."""
    logging.basicConfig(level=logging.INFO)
    try:
        create_server().run()
    except RuntimeError as exc:
        # Config/availability error surfaced at startup.
        import sys

        print(f"memory-mcp: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
