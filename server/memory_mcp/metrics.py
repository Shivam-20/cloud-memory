"""In-process Prometheus counters for the memory HTTP API.

No extra dependency: we emit Prometheus text format 0.0.4 by hand.
https://prometheus.io/docs/instrumenting/exposition_formats/
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections import defaultdict
from typing import Dict, List, Tuple

_lock = threading.Lock()
_log = logging.getLogger(__name__)
_COLLECTION = "http_metrics"
# (method, path, status) -> count
_requests: Dict[Tuple[str, str, str], int] = defaultdict(int)
_errors: Dict[str, int] = defaultdict(int)
_started = time.time()
_ROUTE_PATTERNS = None
_ROUTE_PARAM = re.compile(r"\{([^{}]+)\}")
_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})

# Fixed latency buckets (seconds) — cardinality stays bounded by route count.
_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
# (method, path) -> {"sum": float, "count": int, "buckets": [cumulative per bucket]}
_durations: Dict[Tuple[str, str], Dict[str, object]] = {}
_dependency_failures: Dict[str, int] = defaultdict(int)
# (operation, outcome) -> count
_backups: Dict[Tuple[str, str], int] = defaultdict(int)


def _shared_collection():
    """Return shared metrics collection, or None when Mongo isn't configured."""
    from memory_mcp.mongo_db import StoreUnavailable, ensure_once, get_db

    try:
        get_db()
    except StoreUnavailable:
        return None
    return ensure_once("http_metrics_setup", lambda _db: None)[_COLLECTION]


def _series_id(kind: str, *labels: str) -> str:
    raw = "\\0".join((kind, *labels))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _record(kind: str, labels: tuple[str, ...], increments: dict[str, int | float]) -> None:
    """Best-effort atomic counter update; metrics must never break a request."""
    try:
        coll = _shared_collection()
        if coll is None:
            return
        fields = {f"values.{key}": value for key, value in increments.items()}
        coll.update_one(
            {"_id": _series_id(kind, *labels)},
            {"$setOnInsert": {"kind": kind, "labels": list(labels)}, "$inc": fields},
            upsert=True,
        )
    except Exception:  # noqa: BLE001
        _log.debug("metrics: shared write failed", exc_info=True)


def _load_shared() -> bool:
    """Replace local metric maps with shared totals when Mongo is configured."""
    try:
        coll = _shared_collection()
        if coll is None:
            return False
        docs = list(coll.find({}))
    except Exception:  # noqa: BLE001
        _log.debug("metrics: shared read failed", exc_info=True)
        return False
    with _lock:
        _requests.clear()
        _errors.clear()
        _durations.clear()
        _dependency_failures.clear()
        _backups.clear()
        for doc in docs:
            kind, labels, values = doc.get("kind"), doc.get("labels", []), doc.get("values", {})
            if kind == "request" and len(labels) == 3:
                _requests[tuple(labels)] = int(values.get("count", 0))
            elif kind == "error" and len(labels) == 1:
                _errors[labels[0]] = int(values.get("count", 0))
            elif kind == "duration" and len(labels) == 2:
                buckets = [int(values.get(f"bucket_{i}", 0)) for i in range(len(_BUCKETS))]
                _durations[tuple(labels)] = {"sum": float(values.get("sum", 0)), "count": int(values.get("count", 0)), "buckets": buckets}
            elif kind == "dependency" and len(labels) == 1:
                _dependency_failures[labels[0]] = int(values.get("count", 0))
            elif kind == "backup" and len(labels) == 2:
                _backups[tuple(labels)] = int(values.get("count", 0))
    return True


def reset_for_tests() -> None:
    with _lock:
        _requests.clear()
        _errors.clear()
        _durations.clear()
        _dependency_failures.clear()
        _backups.clear()
        global _started
        _started = time.time()
    try:
        coll = _shared_collection()
        if coll is not None:
            coll.delete_many({})
    except Exception:  # noqa: BLE001
        pass


def _norm_path(path: str) -> str:
    """Map requests to registered route templates; unknown URLs share one series."""
    global _ROUTE_PATTERNS
    p = (path or "/").split("?", 1)[0]
    if _ROUTE_PATTERNS is None:
        try:
            from memory_mcp.web.app import app

            _ROUTE_PATTERNS = [
                (route.path_regex, route.path_format)
                for route in app.routes
                if hasattr(route, "path_regex") and hasattr(route, "path_format")
            ]
        except Exception:  # noqa: BLE001
            _ROUTE_PATTERNS = []
    for pattern, template in _ROUTE_PATTERNS:
        if pattern.fullmatch(p):
            # Keep the historic `{id}` label for identifier routes while
            # routing through the registered template to bound cardinality.
            stable_template = _ROUTE_PARAM.sub(
                lambda match: "{id}" if match.group(1).endswith("_id") else match.group(0),
                template,
            )
            return stable_template[:80]
    return "/other"


def observe_request(
    method: str, path: str, status: int, duration_ms: float | None = None
) -> None:
    raw_method = (method or "GET").upper()
    m = raw_method if raw_method in _METHODS else "OTHER"
    p = _norm_path(path)
    code = int(status)
    s = str(code) if 100 <= code <= 599 else "other"
    _record("request", (m, p, s), {"count": 1})
    error_kind = "http_5xx" if int(status) >= 500 else "http_429" if int(status) == 429 else None
    with _lock:
        _requests[(m, p, s)] += 1
        if error_kind:
            _errors[error_kind] += 1
        if duration_ms is not None:
            seconds = max(0.0, float(duration_ms) / 1000.0)
            rec = _durations.setdefault(
                (m, p), {"sum": 0.0, "count": 0, "buckets": [0] * len(_BUCKETS)}
            )
            rec["sum"] = float(rec["sum"]) + seconds
            rec["count"] = int(rec["count"]) + 1
            buckets = rec["buckets"]
            assert isinstance(buckets, list)
            bucket_incs = {f"bucket_{i}": 1 for i, bound in enumerate(_BUCKETS) if seconds <= bound}
    if error_kind:
        _record("error", (error_kind,), {"count": 1})
    if duration_ms is not None:
        _record("duration", (m, p), {"sum": seconds, "count": 1, **bucket_incs})


def inc_error(kind: str) -> None:
    name = kind if kind in {"http_429", "http_5xx"} else "other"
    _record("error", (name,), {"count": 1})
    with _lock:
        _errors[name] += 1


def inc_dependency_failure(dependency: str) -> None:
    name = dependency if dependency in {"mongo", "r2"} else "other"
    _record("dependency", (name,), {"count": 1})
    with _lock:
        _dependency_failures[name] += 1


def observe_backup(operation: str, outcome: str) -> None:
    op = operation if operation in {"export", "import"} else "other"
    result = outcome if outcome in {"ok", "error"} else "other"
    _record("backup", (op, result), {"count": 1})
    with _lock:
        _backups[(op, result)] += 1


def snapshot() -> Dict[str, object]:
    _load_shared()
    with _lock:
        total = sum(_requests.values())
        return {
            "uptime_seconds": round(time.time() - _started, 1),
            "requests_total": total,
            "http_429": _errors.get("http_429", 0),
            "http_5xx": _errors.get("http_5xx", 0),
            "errors": dict(_errors),
            "dependency_failures": dict(_dependency_failures),
            "backups": {
                f"{op}:{outcome}": n for (op, outcome), n in _backups.items()
            },
        }


def prometheus_text() -> str:
    _load_shared()
    lines: List[str] = []
    lines.append("# HELP memory_http_requests_total HTTP requests by method, path, status")
    lines.append("# TYPE memory_http_requests_total counter")
    with _lock:
        if not _requests:
            lines.append('memory_http_requests_total{method="GET",path="/api/health",status="200"} 0')
        else:
            for (method, path, status), n in sorted(_requests.items()):
                pl = path.replace("\\", "\\\\").replace('"', '\\"')
                lines.append(
                    f'memory_http_requests_total{{method="{method}",path="{pl}",status="{status}"}} {n}'
                )
        lines.append("# HELP memory_http_errors_total Classified HTTP errors")
        lines.append("# TYPE memory_http_errors_total counter")
        for kind, n in sorted(_errors.items()) or [("none", 0)]:
            lines.append(f'memory_http_errors_total{{kind="{kind}"}} {n}')
        lines.append(
            "# HELP memory_http_request_duration_seconds HTTP request duration"
        )
        lines.append("# TYPE memory_http_request_duration_seconds histogram")
        for (method, path), rec in sorted(_durations.items()):
            pl = path.replace("\\", "\\\\").replace('"', '\\"')
            labels = f'method="{method}",path="{pl}"'
            buckets = rec["buckets"]
            assert isinstance(buckets, list)
            for bound, n in zip(_BUCKETS, buckets):
                lines.append(
                    f"memory_http_request_duration_seconds_bucket{{{labels},le=\"{bound}\"}} {n}"
                )
            lines.append(
                f'memory_http_request_duration_seconds_bucket{{{labels},le="+Inf"}} {rec["count"]}'
            )
            lines.append(
                f"memory_http_request_duration_seconds_sum{{{labels}}} {float(rec['sum']):.6f}"
            )
            lines.append(
                f"memory_http_request_duration_seconds_count{{{labels}}} {rec['count']}"
            )
        lines.append(
            "# HELP memory_dependency_failures_total Failed dependency readiness checks"
        )
        lines.append("# TYPE memory_dependency_failures_total counter")
        for dep, n in sorted(_dependency_failures.items()) or [("none", 0)]:
            lines.append(
                f'memory_dependency_failures_total{{dependency="{dep}"}} {n}'
            )
        lines.append("# HELP memory_backup_operations_total Backup export/import outcomes")
        lines.append("# TYPE memory_backup_operations_total counter")
        for (op, outcome), n in sorted(_backups.items()) or [(("none", "none"), 0)]:
            lines.append(
                f'memory_backup_operations_total{{operation="{op}",outcome="{outcome}"}} {n}'
            )
        lines.append("# HELP memory_uptime_seconds Process uptime")
        lines.append("# TYPE memory_uptime_seconds gauge")
        lines.append(f"memory_uptime_seconds {time.time() - _started:.1f}")
    lines.append("")
    return "\n".join(lines)
