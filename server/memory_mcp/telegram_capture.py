"""Telegram capture via telegram-gateway (never poll api.telegram.org).

Gateway (https://tg.dev4help.in):
  GET  /v1/inbound/updates   Authorization: Bearer tgw_…
  POST /v1/inbound/ack       {"ids":[...]}
  POST /v1/telegram/sendMessage

Env:
  TELEGRAM_GATEWAY_URL, TELEGRAM_GATEWAY_API_TOKEN
  MEMORY_API_BASE, MEMORY_API_TOKEN
  TELEGRAM_ALLOW_CHAT_IDS  comma-separated chat ids (required)
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

DEFAULT_GATEWAY = "https://tg.dev4help.in"


class TelegramError(RuntimeError):
    pass


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _from_config(attr: str, default: str = "") -> str:
    try:
        from memory_mcp.config import Config

        val = getattr(Config.load(allow_partial=True), attr, None)
        if val is None or val == "":
            return default
        return str(val).strip() or default
    except Exception:  # noqa: BLE001
        return default


def _setting(env_name: str, attr: str, default: str = "") -> str:
    return _env(env_name) or _from_config(attr, default)


def allowed_chats() -> List[str]:
    raw = _setting("TELEGRAM_ALLOW_CHAT_IDS", "telegram_allow_chat_ids")
    return [p.strip() for p in raw.split(",") if p.strip()]


def _http(method: str, url: str, token: str, payload: Optional[dict] = None, timeout: int = 30) -> Any:
    data = None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode()
    except urllib.error.HTTPError as exc:
        err = exc.read().decode()[:400]
        raise TelegramError(f"HTTP {exc.code} {url}: {err}") from exc
    if not body:
        return {}
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return {"raw": body}


class GatewayClient:
    def __init__(self, base: str, token: str):
        self.base = base.rstrip("/")
        self.token = token

    def get_updates(self, after_id: str = "", limit: int = 20) -> List[Dict[str, Any]]:
        q = f"?limit={int(limit)}"
        if after_id:
            q += f"&after_id={urllib.parse.quote(after_id)}"
        body = _http("GET", f"{self.base}/v1/inbound/updates{q}", self.token)
        events = body.get("events") or body.get("result") or body.get("updates") or []
        if isinstance(body, list):
            events = body
        out = []
        for ev in events:
            if not isinstance(ev, dict):
                continue
            payload = ev.get("payload") or ev.get("update") or ev
            out.append({"id": str(ev.get("id") or ev.get("update_id") or ""), "payload": payload})
        return out

    def ack(self, ids: List[str]) -> None:
        ids = [i for i in ids if i]
        if not ids:
            return
        _http("POST", f"{self.base}/v1/inbound/ack", self.token, {"ids": ids})

    def send_message(self, chat_id: Any, text: str) -> None:
        _http(
            "POST",
            f"{self.base}/v1/telegram/sendMessage",
            self.token,
            {"chat_id": chat_id, "text": text[:3500]},
        )


class MemoryHttp:
    def __init__(self, base: str, token: str):
        self.base = base.rstrip("/")
        self.token = token

    def store(self, content: str, title: Optional[str] = None) -> Dict[str, Any]:
        body = _http(
            "POST",
            f"{self.base}/api/memories",
            self.token,
            {
                "content": content,
                "title": title or content.splitlines()[0][:80],
                "type": "note",
                "tags": ["telegram"],
                "source": "telegram",
            },
        )
        return body.get("memory") or body

    def search(self, query: str) -> List[Dict[str, Any]]:
        from urllib.parse import urlencode

        qs = urlencode({"q": query, "mode": "hybrid", "limit": 5})
        body = _http("GET", f"{self.base}/api/memories?{qs}", self.token)
        return body.get("rows") or []


def _chat_and_text(update: Dict[str, Any]) -> tuple[str, str, Any]:
    msg = update.get("message") or update.get("edited_message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    text = (msg.get("text") or msg.get("caption") or "").strip()
    return str(chat_id or ""), text, chat_id


def handle_update(
    update: Dict[str, Any],
    *,
    memory: MemoryHttp,
    send: Callable[[Any, str], None],
    allow: Optional[List[str]] = None,
) -> str:
    """Process one Telegram Update. Returns an action label."""
    chat_s, text, chat_id = _chat_and_text(update)
    if not chat_s or not text:
        return "ignore-empty"
    allow = allow if allow is not None else allowed_chats()
    if allow and chat_s not in allow and str(chat_id) not in allow:
        return "ignore-chat"
    low = text.lower()
    if low.startswith("/help"):
        send(
            chat_id,
            "memory bot\n/remember <text> — store a note\n"
            "/search <query> — hybrid search\n"
            "or send any text to remember it.",
        )
        return "help"
    if low.startswith("/search"):
        q = text.split(None, 1)[1] if " " in text else ""
        if not q:
            send(chat_id, "usage: /search <query>")
            return "search-usage"
        rows = memory.search(q)
        if not rows:
            send(chat_id, "no matches")
            return "search-empty"
        lines = [f"• {r.get('title') or r.get('id')}" for r in rows[:5]]
        send(chat_id, "\n".join(lines))
        return "search"
    body = text
    if low.startswith("/remember"):
        body = text.split(None, 1)[1] if " " in text else ""
        if not body:
            send(chat_id, "usage: /remember <text>")
            return "remember-usage"
    doc = memory.store(body)
    mid = (doc or {}).get("id") or "?"
    send(chat_id, f"saved {mid}")
    return "stored"


def run_forever(poll_sec: float = 2.0) -> None:
    gw = GatewayClient(
        _setting("TELEGRAM_GATEWAY_URL", "telegram_gateway_url", DEFAULT_GATEWAY),
        _setting("TELEGRAM_GATEWAY_API_TOKEN", "telegram_gateway_token"),
    )
    mem = MemoryHttp(
        _setting("MEMORY_API_BASE", "memory_api_base", "https://llmcontext.duckdns.org"),
        _setting("MEMORY_API_TOKEN", "memory_api_token"),
    )
    if not gw.token:
        raise TelegramError("Telegram gateway token is required (Settings → Telegram capture)")
    if not mem.token:
        raise TelegramError("Memory API token is required (Users → Tokens, then paste in Settings)")
    if not allowed_chats():
        raise TelegramError("Allowed chat IDs are required (Settings → Telegram capture)")
    after = ""
    while True:
        try:
            events = gw.get_updates(after_id=after)
            acked: List[str] = []
            for ev in events:
                handle_update(ev.get("payload") or {}, memory=mem, send=gw.send_message)
                if ev.get("id"):
                    acked.append(ev["id"])
                    after = ev["id"]
            if acked:
                gw.ack(acked)
        except TelegramError:
            time.sleep(max(poll_sec, 3.0))
        time.sleep(poll_sec)
