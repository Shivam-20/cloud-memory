"""MCP server: exposes the memory operations as MCP tools.

Run as a stdio server (the default for local MCP clients):

    memory-mcp

Each tool here mirrors a CLI subcommand so an LLM agent can call it
directly, while a human can run the equivalent CLI command.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from mcp.server import MCPServer

from .access import (
    MemoryAccessContext,
    assert_write_allowed,
    can_access,
    memory_constraint,
    memory_owner,
    memory_write_owner,
)
from .config import Config, ConfigError
from . import organization
from .store import MemoryStore, NotFound

log = logging.getLogger(__name__)

# Single shared store per server process.
_store: Optional[MemoryStore] = None

_request_identity: ContextVar[Optional[object]] = ContextVar(
    "memory_request_identity", default=None
)
_remote_request: ContextVar[bool] = ContextVar(
    "memory_remote_request", default=False
)


def current_identity() -> Optional[object]:
    """Authenticated identity for the active remote request, if any."""
    return _request_identity.get()


def remote_identity() -> bool:
    """Whether the active tool call arrived through the remote HTTP MCP proxy."""
    return _remote_request.get()


def set_request_identity(identity: object) -> Tuple[Any, Any]:
    """Bind request identity for remote MCP execution."""
    return _request_identity.set(identity), _remote_request.set(True)


def reset_request_identity(tokens: Tuple[Any, Any]) -> None:
    """Restore the pre-request context after the remote MCP call finishes."""
    identity_token, remote_token = tokens
    _request_identity.reset(identity_token)
    _remote_request.reset(remote_token)


def _access_context() -> Optional[MemoryAccessContext]:
    identity = _require_identity()
    return MemoryAccessContext(identity) if identity is not None else None


def _require_identity() -> Optional[object]:
    """Remote calls fail closed; local stdio calls stay unrestricted."""
    identity = current_identity()
    if remote_identity() and identity is None:
        raise PermissionError("Unauthorized")
    return identity


def _visible_memory(memory_id: str):
    """Fetch a memory and enforce the caller's ownership/allowlist policy."""
    identity = _require_identity()
    store = _store_obj()
    doc = store.get(memory_id, include_content=False, access=_access_context())
    if not can_access(identity, doc):
        raise PermissionError("Memory not found or not accessible")
    return store, doc, identity


def _store_obj() -> MemoryStore:
    global _store
    if _store is None:
        try:
            _store = MemoryStore(Config.load())
        except ConfigError as exc:
            # Surface as a clear error to the MCP client.
            raise RuntimeError(str(exc)) from exc
    return _store


def create_server() -> MCPServer:
    """Build and return the MCP app with all tools registered."""
    mcp = MCPServer("memory")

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
        workspace: Optional[str] = None,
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
        identity = _require_identity()
        store = _store_obj()
        values = {
            "project": project,
            "scope": scope or store.default_scope,
            "tags": list(tags or []),
        }
        resolved_workspace = store.resolve_workspace_input(workspace, project)
        if organization.auth_enabled():
            values.update(organization.canonical_fields(resolved_workspace, list(tags or [])))
        assert_write_allowed(identity, values)
        return _json(
            store.store(
                content=content,
                title=title,
                type=type,
                tags=tags,
                scope=scope,
                project=project,
                workspace=workspace,
                agent=agent,
                source=source,
                metadata=metadata,
                owner=memory_write_owner(identity),
                access=_access_context(),
            )
        )

    # ── memory_search ────────────────────────────────────────────────
    @mcp.tool()
    def memory_search(
        query: str,
        tags: Optional[List[str]] = None,
        scope: Optional[str] = None,
        project: Optional[str] = None,
        workspace: Optional[str] = None,
        tag_match: str = "any",
        type: Optional[str] = None,
        limit: int = 20,
        mode: str = "hybrid",
        include_archived_workspaces: bool = False,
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
        identity = _require_identity()
        return _json(
            _store_obj().search(
                query,
                tags=tags,
                scope=scope,
                project=project,
                workspace=workspace,
                tag_match=tag_match,
                type=type,
                limit=limit,
                mode=mode_v,
                include_archived_workspaces=include_archived_workspaces,
                owner=memory_owner(identity),
                constraint=memory_constraint(identity),
                access=_access_context(),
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
        store, _doc, _identity = _visible_memory(memory_id)
        return _json(store.get(memory_id, include_content=include_content, access=_access_context()))

    # ── memory_download ──────────────────────────────────────────────
    @mcp.tool()
    def memory_download(memory_id: str, url: bool = False) -> str:
        """Download a memory's .md content from R2, or get a presigned URL.

        Args:
            memory_id: The memory id.
            url: If True, return a presigned URL (default R2_PRESIGN_TTL) instead
                 of fetching the content inline.
        """
        store, _doc, _identity = _visible_memory(memory_id)
        return _json(store.download(memory_id, url=url, access=_access_context()))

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
        workspace: Optional[str] = None,
        agent: Optional[str] = None,
        source: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Update an existing memory. Rewrites the R2 .md and updates the index.

        Only provided fields are changed; omitted fields keep their current value.
        """
        store, doc, identity = _visible_memory(memory_id)
        resolved_workspace = store.resolve_workspace_input(
            workspace if workspace is not None else doc.get("workspace_slug"),
            project if project is not None else (
                doc.get("project") if "workspace_slug" not in doc else None
            ),
        )
        values = {
            "project": project if project is not None else doc.get("project"),
            "scope": scope if scope is not None else doc.get("scope"),
            "tags": list(tags if tags is not None else (doc.get("tags") or [])),
        }
        if organization.auth_enabled():
            values.update(organization.canonical_fields(resolved_workspace, values["tags"]))
        assert_write_allowed(identity, values)
        return _json(
            store.update(
                memory_id,
                content=content,
                title=title,
                type=type,
                tags=tags,
                scope=scope,
                project=project,
                workspace=workspace,
                agent=agent,
                source=source,
                metadata=metadata,
                access=_access_context(),
            )
        )

    # ── memory_delete ────────────────────────────────────────────────
    @mcp.tool()
    def memory_delete(memory_id: str) -> str:
        """Delete a memory from both MongoDB and R2."""
        store, _doc, _identity = _visible_memory(memory_id)
        return _json(store.delete(memory_id, access=_access_context()))

    # ── memory_archive / memory_unarchive ────────────────────────────
    @mcp.tool()
    def memory_archive(memory_id: str) -> str:
        """Archive a memory (soft-delete; content kept and recoverable)."""
        store, _doc, _identity = _visible_memory(memory_id)
        return _json(store.archive(memory_id, access=_access_context()))

    @mcp.tool()
    def memory_unarchive(memory_id: str) -> str:
        """Restore an archived memory to the active set."""
        store, _doc, _identity = _visible_memory(memory_id)
        return _json(store.unarchive(memory_id, access=_access_context()))

    # ── memory_list ──────────────────────────────────────────────────
    @mcp.tool()
    def memory_list(
        tags: Optional[List[str]] = None,
        scope: Optional[str] = None,
        project: Optional[str] = None,
        workspace: Optional[str] = None,
        tag_match: str = "any",
        type: Optional[str] = None,
        status: str = "active",
        limit: int = 50,
        include_archived_workspaces: bool = False,
    ) -> str:
        """List memories by filter (no full-text). Newest first.

        Args:
            tags / scope / project / type: Optional filters.
            status: "active" (default) | "archived" | "all".
            limit: Max results (1–500, default 50).
        """
        identity = _require_identity()
        return _json(
            _store_obj().list(
                tags=tags, tag_match=tag_match, scope=scope, project=project, workspace=workspace, type=type,
                status=status, limit=limit,
                include_archived_workspaces=include_archived_workspaces,
                owner=memory_owner(identity),
                constraint=memory_constraint(identity),
                access=_access_context(),
            )
        )

    # ── memory_stats ─────────────────────────────────────────────────
    @mcp.tool()
    def memory_stats(
        workspace: Optional[str] = None,
        include_archived_workspaces: bool = False,
    ) -> str:
        """Aggregate counts by type / scope / project, optionally filtered by workspace."""
        identity = _require_identity()
        return _json(
            _store_obj().stats(
                workspace=workspace,
                include_archived_workspaces=include_archived_workspaces,
                owner=memory_owner(identity),
                constraint=memory_constraint(identity),
                access=_access_context(),
            )
        )

    # ── Tool Change Capability & Notifications ───────────────────────
    # Advertise tools.listChanged per MCP specification and provide
    # notification broadcasting for dynamic tool additions / removals.
    try:
        from mcp.server.lowlevel.server import NotificationOptions

        lowlevel = getattr(mcp, "_lowlevel_server", None)
        if lowlevel is not None:
            orig_init = lowlevel.create_initialization_options

            def _custom_init_options(
                notification_options: Optional[NotificationOptions] = None,
                experimental_capabilities: Optional[Dict[str, Any]] = None,
                extensions: Optional[Dict[str, Any]] = None,
            ) -> Any:
                if notification_options is None:
                    notification_options = NotificationOptions(tools_changed=True)
                else:
                    notification_options.tools_changed = True
                return orig_init(
                    notification_options, experimental_capabilities, extensions
                )

            lowlevel.create_initialization_options = _custom_init_options
    except Exception:
        log.debug("create_server: could not set tools_changed notification capability", exc_info=True)

    async def notify_tool_list_changed() -> None:
        """Broadcast notifications/tools/list_changed to all active subscribers and sessions."""
        try:
            from mcp.shared.subscriptions import ToolsListChanged
            bus = getattr(mcp, "_subscriptions", None)
            if bus is not None:
                await bus.publish(ToolsListChanged())
        except Exception:
            log.debug("notify_tool_list_changed: bus publish failed", exc_info=True)

    def _schedule_tool_list_changed_notification() -> None:
        try:
            import asyncio
            loop = asyncio.get_running_loop()
            loop.create_task(notify_tool_list_changed())
        except RuntimeError:
            pass

    orig_add_tool = mcp.add_tool
    orig_remove_tool = mcp.remove_tool

    def _add_tool_with_notify(*args: Any, **kwargs: Any) -> Any:
        res = orig_add_tool(*args, **kwargs)
        _schedule_tool_list_changed_notification()
        return res

    def _remove_tool_with_notify(*args: Any, **kwargs: Any) -> Any:
        res = orig_remove_tool(*args, **kwargs)
        _schedule_tool_list_changed_notification()
        return res

    mcp.add_tool = _add_tool_with_notify  # type: ignore[method-assign]
    mcp.remove_tool = _remove_tool_with_notify  # type: ignore[method-assign]
    mcp.notify_tool_list_changed = notify_tool_list_changed  # type: ignore[attr-defined]

    return mcp


# ── Helpers ─────────────────────────────────────────────────────────────
def _json(obj: Any) -> str:
    """Serialise to a JSON string (MCP tool return values are strings)."""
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
