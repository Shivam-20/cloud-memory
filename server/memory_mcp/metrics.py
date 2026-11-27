"""In-process Prometheus counters for the memory HTTP API.

No extra dependency: we emit Prometheus text format 0.0.4 by hand.
https://prometheus.io/docs/instrumenting/exposition_formats/
"""

from __future__ import annotations

import re
import threading
import time
from collections import defaultdict
from typing import Dict, List, Tuple

_lock = threading.Lock()
# (method, path, status) -> count
_requests: Dict[Tuple[str, str, str], int] = defaultdict(int)
_errors: Dict[str, int] = defaultdict(int)
_started = time.time()
_HEX = re.compile(r"/[0-9a-fA-F]{16,32}")

# Fixed latency buckets (seconds) — cardinality stays bounded by route count.
_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
# (method, path) -> {"sum": float, "count": int, "buckets": [cumulative per bucket]}
_durations: Dict[Tuple[str, str], Dict[str, object]] = {}
_dependency_failures: Dict[str, int] = defaultdict(int)
# (operation, outcome) -> count
_backups: Dict[Tuple[str, str], int] = defaultdict(int)


def reset_for_tests() -> None:
    with _lock:
        _requests.clear()
        _errors.clear()
        _durations.clear()
        _dependency_failures.clear()
        _backups.clear()
        global _started
        _started = time.time()


def _norm_path(path: str) -> str:
    p = (path or "/").split("?", 1)[0]
    p = _HEX.sub("/{id}", p)
    if len(p) > 80:
        p = p[:80]
    return p or "/"


def observe_request(
    method: str, path: str, status: int, duration_ms: float | None = None
) -> None:
    m = (method or "GET").upper()
    p = _norm_path(path)
    s = str(int(status))
    with _lock:
        _requests[(m, p, s)] += 1
        if int(status) >= 500:
            _errors["http_5xx"] += 1
        elif int(status) == 429:
            _errors["http_429"] += 1
        if duration_ms is not None:
            seconds = max(0.0, float(duration_ms) / 1000.0)
            rec = _durations.setdefault(
                (m, p), {"sum": 0.0, "count": 0, "buckets": [0] * len(_BUCKETS)}
            )
            rec["sum"] = float(rec["sum"]) + seconds
            rec["count"] = int(rec["count"]) + 1
            buckets = rec["buckets"]
            assert isinstance(buckets, list)
            for i, bound in enumerate(_BUCKETS):
                if seconds <= bound:
                    buckets[i] += 1


def inc_error(kind: str) -> None:
    with _lock:
        _errors[kind] += 1


def inc_dependency_failure(dependency: str) -> None:
    with _lock:
        _dependency_failures[dependency] += 1


def observe_backup(operation: str, outcome: str) -> None:
    with _lock:
        _backups[(operation, outcome)] += 1


def snapshot() -> Dict[str, object]:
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
