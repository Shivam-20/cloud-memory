"""Latency histogram, dependency failures, and backup counters."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from memory_mcp import metrics
from memory_mcp.web import app as app_mod


@pytest.fixture(autouse=True)
def _reset_metrics():
    metrics.reset_for_tests()
    yield
    metrics.reset_for_tests()


def _value(text: str, series: str) -> float:
    m = re.search(rf"^{re.escape(series)} (\S+)$", text, re.MULTILINE)
    assert m, f"series missing: {series}\n{text}"
    return float(m.group(1))


def test_measured_request_emits_duration_histogram():
    client = TestClient(app_mod.app)
    assert client.get("/api/health").status_code == 200
    text = metrics.prometheus_text()
    labels = 'method="GET",path="/api/health"'
    assert f"memory_http_request_duration_seconds_count{{{labels}}}" in text
    assert f'memory_http_request_duration_seconds_bucket{{{labels},le="+Inf"}}' in text
    assert (
        _value(text, f"memory_http_request_duration_seconds_count{{{labels}}}") >= 1
    )
    assert _value(text, f"memory_http_request_duration_seconds_sum{{{labels}}}") >= 0


def test_histogram_path_ids_are_normalized():
    metrics.observe_request("GET", "/api/memories/0123456789abcdef0123456789abcdef", 200, 3.0)
    text = metrics.prometheus_text()
    assert 'path="/api/memories/{id}"' in text
    assert "0123456789abcdef" not in text


def test_dependency_failure_counter_is_exposed():
    metrics.inc_dependency_failure("mongo")
    metrics.inc_dependency_failure("r2")
    text = metrics.prometheus_text()
    assert (
        _value(text, 'memory_dependency_failures_total{dependency="mongo"}') == 1
    )
    assert _value(text, 'memory_dependency_failures_total{dependency="r2"}') == 1


def test_readiness_failure_increments_dependency_counter(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_CONFIG_DIR", str(tmp_path))

    class _Cfg:
        def is_mongo_configured(self):
            return True

        def is_r2_configured(self):
            return True

    class _Diag:
        def __init__(self, ok):
            self.ok = ok

    monkeypatch.setattr(app_mod.Config, "load", staticmethod(lambda **_: _Cfg()))
    monkeypatch.setattr(app_mod, "diagnose_mongo", lambda cfg: _Diag(False))
    monkeypatch.setattr(
        app_mod, "R2Client", lambda cfg: type("R", (), {"diagnose": lambda s: _Diag(True)})()
    )
    client = TestClient(app_mod.app)
    assert client.get("/api/ready").status_code == 503
    text = metrics.prometheus_text()
    assert _value(text, 'memory_dependency_failures_total{dependency="mongo"}') == 1
    assert 'memory_dependency_failures_total{dependency="r2"}' not in text


def test_backup_counter_is_exposed():
    metrics.observe_backup("export", "ok")
    metrics.observe_backup("import", "error")
    text = metrics.prometheus_text()
    assert (
        _value(
            text,
            'memory_backup_operations_total{operation="export",outcome="ok"}',
        )
        == 1
    )
    assert (
        _value(
            text,
            'memory_backup_operations_total{operation="import",outcome="error"}',
        )
        == 1
    )
    snap = metrics.snapshot()
    assert snap["backups"] == {"export:ok": 1, "import:error": 1}
