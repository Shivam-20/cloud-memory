import json
from time import perf_counter
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from memory_mcp import cli
from memory_mcp.context import build_context, ContextInputError


@pytest.mark.parametrize("params", [
    {}, {"workspace": " "}, {"workspace": "aa", "project": "bb"},
    {"workspace": "aa", "token_budget": 255}, {"project": "bb", "token_budget": 16001},
])
def test_invalid(store, params):
    with pytest.raises(ContextInputError):
        build_context(store[0], "task", **params)


def test_unicode_and_cli(store, monkeypatch):
    db, _ = store
    db.store(content="port " + "🪐" * 500, title="Rule", project="alpha")
    result = build_context(db, "port", workspace="alpha", token_budget=256)
    assert result["truncated"] and result["brief"].endswith("…")
    assert 252 <= result["token_count"] == len(result["brief"].encode()) <= 256
    monkeypatch.setattr(cli, "_store", lambda: db)
    run = CliRunner().invoke(cli.app, ["context", "port", "--workspace", "alpha",
                                      "--token-budget", "256"])
    assert run.exit_code == 0, run.output
    assert json.loads(run.stdout) == result


def test_duplicate_and_missing(store):
    db, r2 = store
    db.store(content="deploy missing", project="alpha")
    r2.objects.clear()
    for _ in range(2):
        db.store(content="deploy same", project="alpha")
    result = build_context(db, "deploy", project="alpha")
    assert result["warnings"] and len(result["sources"]) == 1
    assert "deploy same" in result["brief"]


def test_read_cap(store, monkeypatch):
    db, r2 = store
    for i in range(12):
        db.store(content=f"setup {i}", project="alpha")
    reads = []
    original = r2.get_md
    def read(key):
        reads.append(key)
        return original(key)
    monkeypatch.setattr(r2, "get_md", read)
    result = build_context(db, "setup", workspace="alpha")
    assert result["truncated"] and len(reads) == len(result["sources"]) == 8


def test_context_benchmark(store):
    db, _ = store
    required = {}
    for workspace in ("alpha", "beta", "gamma"):
        for i in range(10):
            query = f"issue{i:02d}"
            row = db.store(content=f"{query} {workspace}", project=workspace)
            required[workspace, query] = row["id"]
    elapsed = []
    sizes = []
    with patch.object(db._r2, "get_md", wraps=db._r2.get_md) as read:
        for (workspace, query), expected in required.items():
            start = perf_counter()
            result = build_context(db, query, workspace=workspace)
            elapsed.append((perf_counter() - start) * 1000)
            sizes.append(len(json.dumps(result).encode()))
            assert [s["id"] for s in result["sources"]] == [expected]
        assert read.call_count == 30
    print(f"30 tasks, p95 {sorted(elapsed)[28]:.2f} ms, max JSON {max(sizes)} bytes")
    assert build_context(db, "unmatched", workspace="alpha")["brief"] == ""


def test_archived_and_embedding_failure(store, monkeypatch):
    db, _ = store
    old = db.store(content="oauth old", project="alpha")
    db.archive(old["id"])
    current = db.store(content="oauth current", project="alpha")
    monkeypatch.setattr(db, "_embedder", object())
    def unavailable(*args):
        raise RuntimeError("offline")
    monkeypatch.setattr(db, "_semantic_search", unavailable)
    result = build_context(db, "oauth", workspace="alpha")
    assert [s["id"] for s in result["sources"]] == [current["id"]]


def test_exact_budget_and_paragraph_boundary(store):
    db, _ = store
    db.store(content="oauth " + "a" * 200 + "\n\n" + "b" * 200,
             title="Example", project="alpha")
    size = build_context(db, "oauth", workspace="alpha")["token_count"]
    full = build_context(db, "oauth", workspace="alpha", token_budget=size)
    assert not full["truncated"] and full["token_count"] == size
    shorter = build_context(db, "oauth", workspace="alpha", token_budget=size - 1)
    assert shorter["truncated"] and shorter["brief"].endswith("a…")


def test_priority_pin_and_workspace(store):
    db, _ = store
    db.store(content="other secret", project="beta", pinned=True)
    pin = db.store(content="rule " * 500, title="Rule", project="alpha", pinned=True)
    normal = db.store(content="oauth normal", project="alpha")
    critical = db.store(content="oauth critical", project="alpha", importance="critical")
    result = build_context(db, "oauth", workspace="alpha", token_budget=1000)
    assert [s["id"] for s in result["sources"]] == [pin["id"], critical["id"], normal["id"]]
    assert result["sources"][0]["reason"] == "workspace pin"
    assert len(result["brief"].split("\n\n")[0].encode()) <= 250
    assert result["token_count"] <= 1000
    db.update(pin["id"], pinned=False)
    assert build_context(db, "unmatched", workspace="alpha")["brief"] == ""


def test_priority_history_and_legacy(store):
    db, _ = store
    mid = db.store(content="oauth", project="alpha")["id"]
    db._coll.update_one({"_id": mid}, {"$unset": {"importance": "", "pinned": ""}})
    assert db.get(mid)["importance"] == "normal"
    db.update(mid, importance="important", pinned=True)
    db.update(mid, title="Changed")
    assert db.get(mid)["pinned"] is True
    db.restore(mid, 1)
    assert not db.get(mid)["pinned"] and db.get(mid)["importance"] == "normal"


def test_pins_reserve_task_reads(store):
    db, _ = store
    for i in range(12):
        db.store(content=f"pin {i}", project="alpha", pinned=True)
    db.store(content="oauth task", project="alpha")
    result = build_context(db, "oauth", workspace="alpha")
    assert "oauth task" in result["brief"]
    assert len(result["sources"]) <= 8


def test_priority_cli_and_expiry(store, monkeypatch):
    db, _ = store
    monkeypatch.setattr(cli, "_store", lambda: db)
    runner = CliRunner()
    run = runner.invoke(cli.app, ["store", "--content", "a rule", "--workspace", "alpha",
                                  "--pin", "--importance", "critical", "--expires-at",
                                  "2099-01-01T00:00:00Z"])
    assert run.exit_code == 0, run.output
    mid = json.loads(run.stdout)["id"]
    result = build_context(db, "missing", workspace="alpha", token_budget=256)
    assert result["sources"][0]["importance"] == "critical"
    assert result["sources"][0]["expires_at"].startswith("2099")
    assert result["token_count"] <= 64
    assert runner.invoke(cli.app, ["update", mid, "--unpin"]).exit_code == 0
    assert db.get(mid)["pinned"] is False
    db.update(mid, pinned=True, expires_at="2000-01-01T00:00:00Z")
    assert not build_context(db, "rule", workspace="alpha")["sources"]


def test_invalid_priority_before_r2(store):
    from memory_mcp.store import StoreError
    db, r2 = store
    for fields in ({"pinned": "false"}, {"importance": "high"}, {"expires_at": "tomorrow"}):
        with pytest.raises(StoreError):
            db.store(content="test", **fields)
    assert not r2.objects
