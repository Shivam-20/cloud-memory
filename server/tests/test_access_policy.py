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
