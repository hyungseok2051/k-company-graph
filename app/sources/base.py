"""Source adapter contract and shared parsing helpers.

Every adapter answers the same question: *what does this official source say
about this business number?* It never raises for an upstream problem — it
returns a :class:`SourceResult` whose ``status`` tells the merge layer whether
the data is missing, unconfigured, late or broken. That is what keeps one dead
source from turning a useful composite answer into a 500.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from .. import config
from ..cache import cache_for

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "demo"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


@dataclass
class SourceResult:
    source: str
    status: str  # ok | no_data | unconfigured | error | timeout | rate_limited | skipped
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    latency_ms: int = 0
    fetched_at: str | None = None
    cached: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def status_payload(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "label": config.SOURCE_LABELS.get(self.source, self.source),
            "ok": self.ok,
            "status": self.status,
            "cached": self.cached,
            "latency_ms": self.latency_ms,
            "fetched_at": self.fetched_at,
            "error": self.error,
            "attribution": config.ATTRIBUTION,
        }


@dataclass
class FetchContext:
    biz_no: str
    client: Any
    budget: Any
    corp_code: str | None = None
    name_hint: str | None = None
    refresh: bool = False
    demo: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


Adapter = Callable[[FetchContext], Awaitable[SourceResult]]


# --------------------------------------------------------------------------- #
# Caching wrapper (only successful / definitive answers are cached)
# --------------------------------------------------------------------------- #
async def cached_fetch(
    *,
    source: str,
    key: str,
    ttl: float,
    factory: Callable[[], Awaitable[SourceResult]],
    refresh: bool = False,
) -> SourceResult:
    cache = cache_for(source)
    if not refresh:
        hit = cache.peek(key)
        if hit is not None:
            cache.hits += 1
            return replace(hit[0], cached=True, latency_ms=0)
    async with cache.lock_for(key):
        if not refresh:
            hit = cache.peek(key)
            if hit is not None:
                cache.hits += 1
                return replace(hit[0], cached=True, latency_ms=0)
        cache.misses += 1
        result = await factory()
        if result.status in {"ok", "no_data"}:
            cache.set(key, result, ttl)
        return result


# --------------------------------------------------------------------------- #
# Demo fixtures
# --------------------------------------------------------------------------- #
def load_demo(name: str) -> dict[str, Any] | None:
    path = FIXTURE_DIR / f"{name}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# Tolerant parsing of data.go.kr / OpenDART envelopes
# --------------------------------------------------------------------------- #
def dig(payload: Any, *path: str) -> Any:
    node = payload
    for step in path:
        if isinstance(node, dict):
            node = node.get(step)
        else:
            return None
    return node


def result_code(payload: Any) -> str | None:
    """data.go.kr resultCode / OpenDART status, wherever the envelope puts it."""
    for candidate in (
        dig(payload, "response", "header", "resultCode"),
        dig(payload, "header", "resultCode"),
        dig(payload, "resultCode"),
        dig(payload, "status"),
    ):
        if candidate not in (None, ""):
            return str(candidate)
    return None


def result_message(payload: Any) -> str:
    for candidate in (
        dig(payload, "response", "header", "resultMsg"),
        dig(payload, "header", "resultMsg"),
        dig(payload, "resultMsg"),
        dig(payload, "message"),
    ):
        if candidate:
            return str(candidate)[:200]
    return ""


def _as_list(node: Any) -> list[dict[str, Any]]:
    if node is None:
        return []
    if isinstance(node, dict):
        # {"item": [...]}  /  {"item": {...}}  /  a bare item object
        if "item" in node:
            return _as_list(node["item"])
        return [node] if node else []
    if isinstance(node, list):
        rows: list[dict[str, Any]] = []
        for entry in node:
            rows.extend(_as_list(entry))
        return rows
    return []


def items(payload: Any) -> list[dict[str, Any]]:
    """Items from any of the envelope shapes these portals actually return."""
    for candidate in (
        dig(payload, "response", "body", "items"),
        dig(payload, "body", "items"),
        dig(payload, "items"),
        dig(payload, "response", "body", "items", "item"),
    ):
        rows = _as_list(candidate)
        if rows:
            return rows
    return []


def total_count(payload: Any) -> int | None:
    for candidate in (
        dig(payload, "response", "body", "totalCount"),
        dig(payload, "body", "totalCount"),
        dig(payload, "totalCount"),
        dig(payload, "total_count"),
    ):
        try:
            return int(candidate)
        except (TypeError, ValueError):
            continue
    return None


def compact(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def to_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit() or ch == "-")
    if not digits or digits == "-":
        return None
    try:
        return int(float(digits))
    except ValueError:
        return None


def yyyymmdd(value: Any) -> str:
    raw = compact(value).replace("-", "").replace(".", "")
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    return compact(value)
