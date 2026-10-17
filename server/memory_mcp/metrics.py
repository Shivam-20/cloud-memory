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


def reset_for_tests() -> None:
    with _lock:
        _requests.clear()
        _errors.clear()
        global _started
        _started = time.time()


def _norm_path(path: str) -> str:
    p = (path or "/").split("?", 1)[0]
    p = _HEX.sub("/{id}", p)
    if len(p) > 80:
        p = p[:80]
    return p or "/"


def observe_request(method: str, path: str, status: int) -> None:
    key = ((method or "GET").upper(), _norm_path(path), str(int(status)))
    with _lock:
        _requests[key] += 1
        if int(status) >= 500:
            _errors["http_5xx"] += 1
        elif int(status) == 429:
            _errors["http_429"] += 1


def inc_error(kind: str) -> None:
    with _lock:
        _errors[kind] += 1


def snapshot() -> Dict[str, object]:
    with _lock:
        total = sum(_requests.values())
        return {
            "uptime_seconds": round(time.time() - _started, 1),
            "requests_total": total,
            "http_429": _errors.get("http_429", 0),
            "http_5xx": _errors.get("http_5xx", 0),
            "errors": dict(_errors),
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
        lines.append("# HELP memory_uptime_seconds Process uptime")
        lines.append("# TYPE memory_uptime_seconds gauge")
        lines.append(f"memory_uptime_seconds {time.time() - _started:.1f}")
    lines.append("")
    return "\n".join(lines)
