import pytest

from memory_mcp import server
from memory_mcp.access import (
    AccessDenied,
    assert_write_allowed,
    can_access,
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
        value = doc.get(key)
        if isinstance(expected, dict) and "$in" in expected:
            allowed = expected["$in"]
            if isinstance(value, list):
                if not set(value) & set(allowed):
                    return False
            elif value not in allowed:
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
