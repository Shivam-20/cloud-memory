"""Reviewed captures. Raw bodies never enter validation responses or logs."""
import json
import os
from typing import Optional

from fastapi import HTTPException, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from ..access import AccessDenied
from ..capture import Blocked, Draft, Inbox, Missing, Selection, Strict, proposals, screen
from ..retrieval import actor_key
from ..store import Conflict, NotFound, StoreError

BASE = "/api/capture/drafts"


class Revision(Strict):
    revision: int = Field(ge=1)


class Approval(Revision):
    target_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    expected_version: Optional[int] = Field(default=None, ge=1)


class Summary(Strict):
    request_id: str
    ids: list[str] = Field(min_length=2, max_length=10)


def scan_values(value):
    if isinstance(value, str):
        screen(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            screen(key)
            scan_values(item)
    elif isinstance(value, list):
        for item in value:
            scan_values(item)


def register(app, store_factory, access_factory):
    def handle(request, raw, operation, key):
        try:
            access = access_factory(request)
            if access is None or access.identity is None:
                raise AccessDenied()
            identity = access.identity
            paired = set(identity.scopes or []) == {"capture:write"}
            if paired:
                access.require("capture:write")
                actor = getattr(identity, "capture_actor", None)
                if not actor or operation not in {"pair", "create", "extract"}:
                    raise AccessDenied()
            else:
                access.require("memory:write")
                actor = actor_key(access)
                if operation not in {"create", "extract"}:
                    access.require("memory:read")
            if operation == "pair":
                if not paired:
                    raise AccessDenied()
                return {"scope": "capture:write"}
            data = json.loads(raw or b"{}")
            if not isinstance(data, dict):
                raise ValueError()
            scan_values(data)
            inbox = Inbox(store_factory(), access, actor)
            if operation == "create":
                return inbox.create(Draft(**data))
            if operation == "list":
                return {"drafts": list(inbox.listing())}
            if operation == "extract":
                if os.getenv("MEMORY_CAPTURE_EXTRACTION") == "0":
                    raise AccessDenied()
                drafts = proposals(Selection(**data))
                return {"drafts": [inbox.create(draft) for draft in drafts]}
            if operation == "summary":
                from fastapi.responses import JSONResponse
                return JSONResponse(inbox.summary(key), headers={"Cache-Control": "private, no-store"})
            if operation == "consolidate":
                return inbox.consolidate(**Summary(**data).model_dump())
            if operation == "approve":
                return inbox.approve(key, **Approval(**data).model_dump())
            if operation == "edit":
                revision = Revision(revision=data.pop("revision", None)).revision
                return inbox.change(key, revision, data)
            revision = Revision(**data).revision
            if operation == "reject":
                return inbox.change(key, revision)
            return inbox.archive(key, revision, restore=operation == "restore")
        except Blocked as exc:
            raise HTTPException(422, str(exc)) from None
        except (ValueError, RecursionError, TypeError):
            raise HTTPException(422, "Invalid proposal or evidence") from None
        except AccessDenied:
            raise HTTPException(403, "Capture access denied") from None
        except (Missing, NotFound):
            raise HTTPException(404, "Unavailable or expired") from None
        except Conflict:
            raise HTTPException(409, "Review changed or in progress") from None
        except (StoreError, TimeoutError):
            raise HTTPException(503, "Storage unavailable") from None

    def add(method, path, operation):
        async def endpoint(request: Request):
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 600000:
                    raise HTTPException(413, "Selection too large")
                raw.extend(chunk)
            return await run_in_threadpool(handle, request, raw, operation, request.path_params.get("key"))

        app.add_api_route(path, endpoint, methods=[method], name="capture_" + operation)

    add("GET", "/api/capture/pair", "pair")
    add("POST", "/api/capture/extract", "extract")
    add("POST", "/api/capture/consolidate", "consolidate")
    add("GET", "/api/capture/summaries/{key}", "summary")
    add("GET", BASE, "list")
    add("POST", BASE, "create")
    add("PATCH", BASE + "/{key}", "edit")
    for action in ("approve", "reject", "archive", "restore"):
        add("POST", BASE + "/{key}/" + action, action)
