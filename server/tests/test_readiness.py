"""Readiness vs liveness, and redacted operational error responses."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from memory_mcp.web import app as app_mod


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))
    return TestClient(app_mod.app)


def _wire(monkeypatch, *, mongo=None, r2=None):
    """Patch config + dependency probes. Exceptions in the probes propagate."""

    class _Cfg:
        def is_mongo_configured(self):
            return True

        def is_r2_configured(self):
            return True

    class _Diag:
        def __init__(self, ok):
            self.ok = ok

    monkeypatch.setattr(
        app_mod.Config, "load", staticmethod(lambda **_: _Cfg())
    )
    if mongo is not None:
        monkeypatch.setattr(app_mod, "diagnose_mongo", mongo)
    if r2 is not None:
        monkeypatch.setattr(
            app_mod,
            "R2Client",
            lambda cfg: type("FakeR2", (), {"diagnose": lambda self: _Diag(r2)})(),
        )
    return _Diag


def test_ready_ok_when_dependencies_are_up(client, monkeypatch):
    _wire(monkeypatch, mongo=lambda cfg: type("D", (), {"ok": True})(), r2=True)
    r = client.get("/api/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["checks"]["mongo"] == {"ok": True, "code": "mongo_ok"}
    assert body["checks"]["r2"] == {"ok": True, "code": "r2_ok"}


def test_ready_503_when_mongo_down_but_health_stays_200(client, monkeypatch):
    _wire(monkeypatch, mongo=lambda cfg: type("D", (), {"ok": False})(), r2=True)
    r = client.get("/api/ready")
    assert r.status_code == 503
    body = r.json()
    assert body["ok"] is False
    assert body["checks"]["mongo"] == {"ok": False, "code": "mongo_unavailable"}
    assert body["checks"]["r2"]["ok"] is True
    assert client.get("/api/health").status_code == 200


def test_ready_503_when_r2_down_but_health_stays_200(client, monkeypatch):
    _wire(monkeypatch, mongo=lambda cfg: type("D", (), {"ok": True})(), r2=False)
    r = client.get("/api/ready")
    assert r.status_code == 503
    assert r.json()["checks"]["r2"] == {"ok": False, "code": "r2_unavailable"}
    assert client.get("/api/health").status_code == 200


def test_ready_redacts_backend_exceptions(client, monkeypatch):
    secret = "mongodb://admin:hunter2@cluster.example"

    def boom(cfg):
        raise RuntimeError(secret)

    def r2_boom(self):
        raise RuntimeError(secret)

    _wire(monkeypatch, mongo=boom)
    monkeypatch.setattr(
        app_mod, "R2Client", lambda cfg: type("R", (), {"diagnose": r2_boom})()
    )
    r = client.get("/api/ready")
    assert r.status_code == 503
    assert "hunter2" not in r.text
    assert "mongodb://" not in r.text
    assert "RuntimeError" not in r.text
    assert "cluster.example" not in r.text


def test_status_hides_raw_exception_text(client, monkeypatch):
    secret = "postgres://admin:hunter2@db.example"

    def boom(cfg):
        raise RuntimeError(secret)

    def r2_boom(self):
        raise RuntimeError(secret)

    _wire(monkeypatch, mongo=boom)
    monkeypatch.setattr(
        app_mod, "R2Client", lambda cfg: type("R", (), {"diagnose": r2_boom})()
    )
    r = client.get("/api/status")
    assert r.status_code == 200
    status = r.json()["status"]
    assert status["mongo"]["ok"] is False
    assert status["r2"]["ok"] is False
    assert "hunter2" not in r.text
    assert "postgres://" not in r.text


def test_export_unexpected_failure_is_redacted_500(client, monkeypatch):
    from memory_mcp import backup

    secret = "mongodb://admin:hunter2@db.example"

    def boom(cfg, store=None):
        raise RuntimeError(secret)

    monkeypatch.setattr(backup, "export_bytes", boom)
    monkeypatch.setattr(app_mod, "_store", lambda: object())
    monkeypatch.setattr(app_mod.Config, "load", staticmethod(lambda: object()))

    r = client.get("/api/export")
    assert r.status_code == 500
    body = r.json()
    assert body["ok"] is False
    assert body["error"] == "Export failed"
    assert body["request_id"]
    assert "hunter2" not in r.text
    assert "RuntimeError" not in r.text


def test_import_unexpected_failure_is_redacted_500(client, monkeypatch):
    from memory_mcp import backup

    secret = "mongodb://admin:hunter2@db.example"

    def boom(cfg, data, store=None, *, strict=True):
        raise RuntimeError(secret)

    monkeypatch.setattr(backup, "import_bytes", boom)
    monkeypatch.setattr(app_mod, "_store", lambda: object())
    monkeypatch.setattr(app_mod.Config, "load", staticmethod(lambda: object()))

    r = client.post("/api/import", content=b"PK\x03\x04not-a-real-zip")
    assert r.status_code == 500
    body = r.json()
    assert body["error"] == "Import failed"
    assert body["request_id"]
    assert "hunter2" not in r.text
    assert "RuntimeError" not in r.text
