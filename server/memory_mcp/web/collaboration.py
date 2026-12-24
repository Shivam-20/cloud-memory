"""HTTP adapter for the isolated collaboration pilot."""
from typing import Annotated, Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..access import AccessDenied
from ..collaboration import Collaboration, Conflict, enabled
from .api_tokens import AuthIdentity, TokenStore
from .users import ROLE_SCOPES, user_by_principal


def resolve(principal: str) -> AuthIdentity | None:
    """Resolve a user session or active source token, independently of user names."""
    if principal.startswith("token:"):
        token = TokenStore().get(principal[6:])
        if not token or token.status != "active":
            return None
        return AuthIdentity(
            kind="token", name=token.name, token_id=token.id, scopes=token.scopes,
            memory_access=token.memory_access, workspace_access=token.workspace_access,
            allowed_workspaces=token.allowed_workspaces, allowed_projects=token.allowed_projects,
            allowed_tags=token.allowed_tags, allowed_tag_slugs=token.allowed_tag_slugs,
            allowed_memory_scopes=token.allowed_memory_scopes, scope_acl=bool(token.scope_acl),
        )
    user = user_by_principal(principal)
    if not user or user.disabled:
        return None
    return AuthIdentity(
        kind="admin" if user.role == "admin" else "user", name=user.username,
        principal_id=user.principal_id, scopes=ROLE_SCOPES[user.role], permissions=user.permissions,
        memory_access="all", workspace_access=user.workspace_access,
        allowed_workspaces=user.allowed_workspaces,
    )


Short = Annotated[str, Field(min_length=1, max_length=150)]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    principal: Short | None = None
    role: Literal["viewer", "editor", "manager"] | None = None
    operation: Short | None = None
    id: Short | None = None
    legacy_id: Short | None = None
    content: str | None = Field(None, max_length=100_000)
    version: int | None = Field(None, ge=1)
    query: str | None = Field(None, max_length=500)
    visibility: Literal["personal", "shared"] | None = None
    tags: list[Short] | None = Field(None, max_length=50)
    preview: Short | None = None


def register(app, store_factory, access_factory):
    @app.post("/api/collaboration/{workspace}/{action}")
    def collaboration(request: Request, workspace: str, action: str, body: Command):
        def response(code, **values):
            return JSONResponse({"ok": code == 200, **values}, status_code=code,
                                headers={"Cache-Control": "private, no-store"})

        if not enabled():
            return response(404, error="Unavailable")
        access = access_factory(request)
        if not access or not access.identity:
            return response(403, error="Authentication required")
        if action != "simulate" and body.legacy_id is not None:
            return response(400, error="Legacy records support simulation only")
        store = store_factory()
        service = Collaboration(store._db, workspace, resolve, legacy_store=store)
        try:
            args = body.model_dump(exclude_none=True, exclude={"principal", "role", "operation"})
            if action in {"bootstrap", "invite", "remove", "accept"}:
                result = service.membership(access, action, body.principal, body.role)
            elif action == "simulate":
                result = service.simulate(access, body.principal, body.operation, **args)
            else:
                result = service.execute(access, action, **args)
            return response(200, result=result)
        except AccessDenied:
            return response(403, error="Protected resource unavailable")
        except Conflict as exc:
            return response(409, error=str(exc))
        except ValueError:
            return response(400, error="Invalid record")
