import pytest

from memory_mcp import server
from memory_mcp.access import (
    AccessDenied,
    assert_write_allowed,
    can_access,
    assert_operation_scope,
    memory_constraint,
    memory_owner,
)


def identity(**overrides):
    values = dict(
        kind="token",
        memory_access="own",
        allowed_projects=[],
        allowed_tags=[],
        allowed_memory_scopes=[],
        owner="tok_alice",
    )
    values.update(overrides)
    return type(
        "Identity",
        (),
        {
            **values,
            "memory_owner": lambda self: (
                None if self.memory_access == "all" else self.owner
            ),
        },
    )()


def test_own_token_cannot_access_foreign_owner() -> None:
    assert not can_access(identity(), {"owner": "tok_bob"})


def test_own_token_can_access_its_memory() -> None:
    assert can_access(identity(), {"owner": "tok_alice"})


def test_all_token_can_access_foreign_owner() -> None:
    assert memory_owner(identity(memory_access="all")) is None
    assert can_access(identity(memory_access="all"), {"owner": "tok_bob"})


def test_allowlist_becomes_mongo_constraint() -> None:
    assert memory_constraint(
        identity(allowed_projects=["alpha"], allowed_tags=["work"])
    ) == {"project": {"$in": ["alpha"]}, "tags": {"$in": ["work"]}}


def test_allowlists_reject_foreign_project() -> None:
    assert not can_access(identity(allowed_projects=["alpha"]), {"owner": "tok_alice", "project": "beta"})


def test_allowlisted_tags_match_any_tag() -> None:
    assert can_access(
        identity(allowed_tags=["work", "shared"]),
        {"owner": "tok_alice", "tags": ["shared", "other"]},
    )


def test_assert_write_allowed_rejects_outside_allowlist() -> None:
    with pytest.raises(AccessDenied):
        assert_write_allowed(
            identity(allowed_projects=["alpha"]),
            {"project": "beta", "scope": "global", "tags": []},
        )


def test_assert_write_allowed_accepts_inside_allowlist() -> None:
    assert_write_allowed(
        identity(allowed_projects=["alpha"], allowed_tags=["work"]),
        {"project": "alpha", "scope": "global", "tags": ["work"]},
    )


def test_remote_context_defaults_fail_closed_but_local_is_unrestricted() -> None:
    assert server.current_identity() is None
    assert server.remote_identity() is False


# ── Pin the two policy implementations together ──────────────────────────
# ``memory_constraint()`` builds a Mongo ``$match`` and ``within_limits()``
# evaluates the same policy in Python. They are intentionally two
# implementations (Mongo for queries, Python for point reads); the pairing
# tests assert they never disagree about which documents a caller may see.
from typing import Any, Dict, List  # noqa: E402

from memory_mcp.access import scope_acl_branches, within_limits  # noqa: E402
from memory_mcp.web.api_tokens import AuthIdentity  # noqa: E402


def _match(cond: Dict[str, Any], doc: Dict[str, Any]) -> bool:
    """Evaluate the subset of Mongo $match operators that access.py emits."""
    for key, expected in cond.items():
        if key == "$or":
            if not any(_match(branch, doc) for branch in expected):
                return False
            continue
        if key == "$and":
            if not all(_match(branch, doc) for branch in expected):
                return False
            continue
        value = doc.get(key)
        if isinstance(expected, dict):
            if "$in" in expected:
                allowed = expected["$in"]
                if isinstance(value, list):
                    if not set(value) & set(allowed):
                        return False
                elif value not in allowed:
                    return False
            if "$exists" in expected and ((key in doc) != expected["$exists"]):
                return False
            if "$gte" in expected and (value is None or value < expected["$gte"]):
                return False
        elif value != expected:
            return False
    return True


def _assert_constraint_and_predicate_agree(
    ident: AuthIdentity, docs: List[Dict[str, Any]]
) -> None:
    constraint = memory_constraint(ident)
    for doc in docs:
        via_mongo = _match(constraint, doc) if constraint else True
        via_python = within_limits(ident, doc)
        assert via_mongo == via_python, (
            f"divergence on {doc}: mongo={via_mongo} python={via_python}"
        )


def _allowlist_identity() -> AuthIdentity:
    return AuthIdentity(
        kind="token",
        name="t",
        scopes=["memory:read"],
        token_id="tok_1",
        memory_access="all",
        allowed_projects=["alpha"],
        allowed_tags=["x"],
        allowed_memory_scopes=["global"],
    )


def test_allowlist_constraint_and_predicate_agree() -> None:
    ident = _allowlist_identity()
    docs = [
        {"project": "alpha", "tags": ["x"], "scope": "global"},  # all pass
        {"project": "alpha", "tags": ["y"], "scope": "global"},  # tags fail
        {"project": "beta", "tags": ["x"], "scope": "global"},  # project fails
        {"project": "alpha", "tags": ["x"], "scope": "user"},  # scope fails
        {"project": None, "tags": ["x"], "scope": "global"},  # null project fails
        {"project": "alpha", "tags": ["x", "y"], "scope": "global"},  # overlap passes
    ]
    _assert_constraint_and_predicate_agree(ident, docs)
    assert within_limits(ident, docs[0]) is True
    assert within_limits(ident, docs[2]) is False


def test_scope_acl_constraint_and_predicate_agree() -> None:
    # ACL-only: no project allowlist, so project-scope memories fail closed.
    ident = AuthIdentity(
        kind="token",
        name="acl-bot",
        scopes=["memory:read"],
        token_id="tok_1",
        memory_access="all",
        scope_acl=True,
    )
    docs = [
        {"scope": "global"},
        {"scope": "project", "project": "alpha"},
        {"scope": "agent", "agent": "acl-bot"},
        {"scope": "agent", "agent": "someone-else"},
        {"scope": "user", "owner": "tok_1"},
        {"scope": "user", "owner": "tok_other"},
        {"scope": "bogus"},
    ]
    branches = memory_constraint(ident)["$or"]
    assert {"scope": "global"} in branches
    _assert_constraint_and_predicate_agree(ident, docs)
    assert within_limits(ident, docs[0]) is True
    # Empty project allowlist matches nothing — fail closed, in both impls.
    assert within_limits(ident, docs[1]) is False
    assert within_limits(ident, docs[2]) is True
    assert within_limits(ident, docs[3]) is False
    assert within_limits(ident, docs[4]) is True
    assert within_limits(ident, docs[5]) is False
    assert within_limits(ident, docs[6]) is False


def test_scope_acl_combined_with_project_allowlist_agree() -> None:
    """A project allowlist still ANDs on top of the ACL for both impls.

    Notably, allowlist semantics (pre-ACL behavior) hide projectless docs,
    so a global memory without a project stays hidden — in both impls.
    """
    ident = AuthIdentity(
        kind="token",
        name="acl-bot",
        scopes=["memory:read"],
        token_id="tok_1",
        memory_access="all",
        allowed_projects=["alpha"],
        scope_acl=True,
    )
    docs = [
        {"scope": "global", "project": "alpha"},  # visible
        {"scope": "global"},  # projectless → allowlist hides it
        {"scope": "project", "project": "alpha"},  # visible
        {"scope": "project", "project": "beta"},  # wrong project
        {"scope": "agent", "agent": "acl-bot", "project": "alpha"},  # visible
        {"scope": "user", "owner": "tok_1"},  # owner ok but projectless → hidden
    ]
    _assert_constraint_and_predicate_agree(ident, docs)
    assert within_limits(ident, docs[0]) is True
    assert within_limits(ident, docs[1]) is False
    assert within_limits(ident, docs[2]) is True
    assert within_limits(ident, docs[3]) is False
    assert within_limits(ident, docs[4]) is True
    assert within_limits(ident, docs[5]) is False


def test_canonical_constraint_combines_workspace_tags_and_unassigned(monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    ident = AuthIdentity(
        kind="token",
        name="limited",
        scopes=["memory:read"],
        token_id="tok_1",
        memory_access="all",
        workspace_access="selected",
        allowed_workspaces=["alpha", "__unassigned__"],
        allowed_tags=["Work"],
        allowed_tag_slugs=["work"],
    )
    docs = [
        {"workspace_slug": "alpha", "tag_slugs": ["work"], "organization_schema_version": 1},
        {"workspace_slug": "beta", "tag_slugs": ["work"], "organization_schema_version": 1},
        {"workspace_slug": None, "tag_slugs": ["work"], "organization_schema_version": 1},
        {"tag_slugs": ["work"], "organization_schema_version": 1},
        {"workspace_slug": "alpha", "tag_slugs": ["other"], "organization_schema_version": 1},
        {"workspace_slug": "alpha", "tag_slugs": ["work"], "organization_schema_version": 0},
    ]
    _assert_constraint_and_predicate_agree(ident, docs)
    assert [within_limits(ident, doc) for doc in docs] == [True, False, True, False, False, False]


def test_operation_scopes_are_independent_of_workspace_and_ownership() -> None:
    ident = AuthIdentity(
        kind="token", name="read-only", scopes=["memory:read"],
        memory_access="all", workspace_access="all",
    )
    assert_operation_scope(ident, "memory:read") is None
    for scope in ("memory:write", "memory:delete"):
        with pytest.raises(AccessDenied, match=scope):
            assert_operation_scope(ident, scope)


def test_canonical_selected_empty_fails_closed_but_all_ignores_list(monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    selected = AuthIdentity(
        kind="user", name="viewer", scopes=["memory:read"], memory_access="all",
        workspace_access="selected", allowed_workspaces=[],
    )
    assert not within_limits(selected, {"workspace_slug": "alpha", "organization_schema_version": 1})
    all_access = AuthIdentity(
        kind="token", name="all", scopes=["memory:read"], memory_access="all",
        workspace_access="all", allowed_workspaces=["alpha"],
    )
    assert within_limits(all_access, {"workspace_slug": "beta", "organization_schema_version": 1})
    assert memory_constraint(all_access) is None


def test_canonical_scope_acl_is_anded_with_workspace_access(monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    ident = AuthIdentity(
        kind="token", name="acl-bot", scopes=["memory:read"], token_id="tok_1",
        memory_access="all", workspace_access="selected",
        allowed_workspaces=["alpha"], scope_acl=True,
    )
    docs = [
        {"scope": "global", "workspace_slug": "alpha", "organization_schema_version": 1},
        {"scope": "global", "workspace_slug": "beta", "organization_schema_version": 1},
        {"scope": "project", "workspace_slug": "alpha", "organization_schema_version": 1},
        {"scope": "agent", "agent": "acl-bot", "workspace_slug": "alpha", "organization_schema_version": 1},
        {"scope": "agent", "agent": "other", "workspace_slug": "alpha", "organization_schema_version": 1},
        {"scope": "user", "owner": "tok_1", "workspace_slug": "alpha", "organization_schema_version": 1},
    ]
    _assert_constraint_and_predicate_agree(ident, docs)
    assert [within_limits(ident, doc) for doc in docs] == [True, False, True, True, False, True]


def test_canonical_constraint_includes_ownership_and_management_permissions(monkeypatch) -> None:
    monkeypatch.setenv("MEMORY_ORG_AUTH", "1")
    ident = AuthIdentity(
        kind="token", name="own", scopes=["memory:read"], token_id="tok_1",
        memory_access="own", workspace_access="all",
    )
    docs = [
        {"owner": "tok_1", "workspace_slug": "alpha"},
        {"owner": "tok_2", "workspace_slug": "alpha"},
    ]
    constraint = memory_constraint(ident)
    assert constraint == {"owner": "tok_1"}
    assert _match(constraint, docs[0]) and not _match(constraint, docs[1])
    manager = AuthIdentity(
        kind="user", name="manager", scopes=["memory:read"],
        permissions=["workspace:manage"], memory_access="all",
    )
    assert manager.has_scope("workspace:manage")


def test_flag_off_adds_no_acl_and_admin_sees_all() -> None:
    off = AuthIdentity(
        kind="token",
        name="t",
        scopes=["memory:read"],
        token_id="tok_1",
        memory_access="all",
    )
    assert scope_acl_branches(off) is None
    assert "$or" not in (memory_constraint(off) or {})
    assert within_limits(off, {"scope": "user", "owner": "tok_9"}) is True

    admin = AuthIdentity(kind="admin", name="admin", scopes=[])
    assert memory_constraint(admin) is None
    assert within_limits(admin, {"scope": "user", "owner": "tok_9"}) is True
