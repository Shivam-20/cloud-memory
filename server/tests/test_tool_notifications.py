"""Tests for MCP tool listChanged capability and change notifications."""

from __future__ import annotations

import asyncio
from typing import Any, List

import pytest
from fastapi.testclient import TestClient

import anyio

from memory_mcp.server import create_server
from memory_mcp.web import app as app_mod
from memory_mcp.web.api_tokens import TokenStore
from mcp.shared.subscriptions import ToolsListChanged


def test_mcp_initialize_advertises_tool_list_changed() -> None:
    """The lowlevel server initialization options must advertise tools.list_changed=True."""
    server = create_server()
    lowlevel = getattr(server, "_lowlevel_server", None)
    assert lowlevel is not None
    init_opts = lowlevel.create_initialization_options()
    assert init_opts.capabilities.tools is not None
    assert init_opts.capabilities.tools.list_changed is True


def test_mcp_http_initialize_returns_tool_list_changed() -> None:
    """Remote MCP HTTP initialize response must include tools.listChanged: True."""
    ts = TokenStore()
    _rec, plaintext = ts.create(name="test-notif-tok", scopes=["memory:read"], created_by="admin")

    with TestClient(app_mod.app) as client:
        res = client.post(
            "/api/mcp/",
            headers={"Authorization": f"Bearer {plaintext}"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0"},
                },
            },
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert "result" in data, data
        caps = data["result"]["capabilities"]
        assert "tools" in caps
        assert caps["tools"]["listChanged"] is True


def test_notify_tool_list_changed_publishes_event() -> None:
    """notify_tool_list_changed publishes ToolsListChanged to the subscription bus."""
    async def _run() -> None:
        server = create_server()
        events: List[Any] = []

        class MockBus:
            async def publish(self, event: Any) -> None:
                events.append(event)

        server._subscriptions = MockBus()  # type: ignore[assignment]
        await server.notify_tool_list_changed()  # type: ignore[attr-defined]

        assert len(events) == 1
        assert isinstance(events[0], ToolsListChanged)

    anyio.run(_run)


def test_dynamic_tool_add_and_remove_triggers_notification() -> None:
    """Adding and removing tools on the MCPServer triggers notification scheduling."""
    async def _run() -> None:
        server = create_server()
        events: List[Any] = []

        class MockBus:
            async def publish(self, event: Any) -> None:
                events.append(event)

        server._subscriptions = MockBus()  # type: ignore[assignment]

        def temp_tool(name: str) -> str:
            return f"hello {name}"

        server.add_tool(temp_tool, name="temp_tool", description="temporary tool")
        await anyio.sleep(0.02)
        assert len(events) == 1
        assert isinstance(events[0], ToolsListChanged)

        server.remove_tool("temp_tool")
        await anyio.sleep(0.02)
        assert len(events) == 2
        assert isinstance(events[1], ToolsListChanged)

    anyio.run(_run)
