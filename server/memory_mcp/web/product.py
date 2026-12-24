"""HTTP adapters for retrieval, checkpoints and personal digests."""
from typing import Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from .. import continuity, digest, retrieval, today
from ..access import AccessDenied
from ..config import ConfigError
from ..store import StoreError, NotFound
from ..r2 import R2Error


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Vote(Strict):
    retrieval_id: str
    memory_id: str
    vote: Literal["useful", "irrelevant", "outdated"]


class Record(Strict):
    workspace: str
    template: str
    fields: dict[str, str]
    preview: bool = False


class Resume(Strict):
    current: dict | None = None
    token_budget: int = 3000


class Subscription(Strict):
    workspace: str
    zone: str
    hour: int
    enabled: bool = True


def register(app, store_factory, access_factory):
    def call(request, fn, *args, **kwargs):
        def reply(code, **values):
            return JSONResponse({"ok": code == 200, **values}, status_code=code,
                                headers={"Cache-Control": "no-store"})
        access = access_factory(request)
        try:
            if access is None or access.identity is None:
                raise AccessDenied()
            access.require("memory:read")
            result = fn(store_factory(), *args, access=access, **kwargs)
            return reply(200, **(result or {"empty": True}))
        except AccessDenied:
            return reply(403, error="Access denied")
        except ConfigError:
            return reply(503, error="Storage isn't set up yet. Open Settings to connect it.")
        except ValidationError:
            return reply(400, error="Invalid input")
        except ValueError as exc:
            return reply(400, error=str(exc))
        except (NotFound, StoreError, R2Error):
            return reply(409, error="Record unavailable or changed")

    @app.post("/api/context/feedback")
    def feedback(request: Request, body: Vote):
        return call(request, retrieval.feedback, **body.model_dump())

    @app.get("/api/context/audit")
    def audit(request: Request, workspace: str | None = None, memory_id: str | None = None,
              since: str | None = None, client: str | None = None, skip: int = 0, limit: int = 50):
        return call(request, retrieval.audit, workspace=workspace, memory_id=memory_id,
                    since=since, client=client, skip=skip, limit=limit)

    @app.post("/api/handoffs")
    def save(request: Request, body: dict, preview: bool = False):
        return call(request, continuity.save, body, preview=preview)

    @app.get("/api/handoffs")
    def sessions(request: Request, workspace: str):
        return call(request, continuity.sessions, workspace)

    @app.get("/api/handoffs/{checkpoint_id}")
    def resume(request: Request, checkpoint_id: str, token_budget: int = 3000):
        return call(request, continuity.resume, checkpoint_id, token_budget=token_budget, client="http")

    @app.post("/api/handoffs/{checkpoint_id}/resume")
    def compare(request: Request, checkpoint_id: str, body: Resume):
        return call(request, continuity.resume, checkpoint_id, client="http", **body.model_dump())

    @app.post("/api/handoffs/{checkpoint_id}/complete")
    def complete(request: Request, checkpoint_id: str):
        return call(request, continuity.complete, checkpoint_id)

    @app.get("/api/templates")
    def templates(request: Request):
        return call(request, lambda store, access: {
            "templates": continuity.TEMPLATES, "schema_version": 1})

    @app.post("/api/records")
    def record(request: Request, body: Record):
        return call(request, continuity.record, **body.model_dump())

    @app.get("/api/onboard")
    def onboard(request: Request, workspace: str, token_budget: int = 3000):
        return call(request, continuity.onboard, workspace, token_budget=token_budget, client="http")

    @app.get("/api/today")
    def today_report(request: Request):
        return call(request, today.report)

    @app.get("/api/digest")
    def digest_report(request: Request, workspace: str):
        return call(request, digest.report, workspace)

    @app.get("/api/digest/schedule")
    def subscription_status(request: Request, workspace: str):
        return call(request, digest.status, workspace)

    @app.post("/api/digest/schedule")
    def schedule(request: Request, body: Subscription):
        return call(request, digest.schedule, **body.model_dump())

    @app.post("/api/digest/due")
    def delivery(request: Request, workspace: str):
        return call(request, digest.due, workspace)
