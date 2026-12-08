"""국세청 사업자등록 상태조회 (data.go.kr, odcloud).

The authoritative answer to "is this business number alive, and how is it
taxed?" — 계속사업자 / 휴업 / 폐업 plus 과세유형. Everything else in the merged
profile is context; this is the field customers act on.
"""

from __future__ import annotations

import time
from typing import Any

from .. import config
from ..http import UpstreamError
from .base import (
    FetchContext,
    SourceResult,
    cached_fetch,
    compact,
    elapsed_ms,
    load_demo,
    now_iso,
    to_int,
    yyyymmdd,
)

STATUS_LABELS = {"01": "계속사업자", "02": "휴업", "03": "폐업"}


def _error_result(started: float, status: str, message: str) -> SourceResult:
    return SourceResult(
        source="nts",
        status=status,
        error=message,
        latency_ms=elapsed_ms(started),
        fetched_at=now_iso(),
    )


async def _call(ctx: FetchContext, key: str) -> dict[str, Any]:
    result = await ctx.client.request(
        "POST",
        config.NTS_STATUS_URL,
        params={"serviceKey": key, "returnType": "JSON"},
        json_body={"b_no": [ctx.biz_no]},
        budget=ctx.budget,
    )
    return result.json_data or {}


def parse_status(payload: dict[str, Any]) -> SourceResult:
    """Parse an odcloud ``nts-businessman/v1/status`` response."""
    status_code = compact(payload.get("status_code"))
    if status_code and status_code != "OK":
        message = compact(payload.get("message") or payload.get("msg")) or "국세청 API가 요청을 거부했습니다."
        return SourceResult(source="nts", status="error", error=message[:200])

    rows = payload.get("data")
    if not isinstance(rows, list) or not rows:
        return SourceResult(
            source="nts",
            status="no_data",
            error="국세청 응답에 사업자 정보가 없습니다.",
        )

    row = rows[0] if isinstance(rows[0], dict) else {}
    b_stt = compact(row.get("b_stt"))
    b_stt_cd = compact(row.get("b_stt_cd"))
    tax_type = compact(row.get("tax_type"))
    if not b_stt and not tax_type:
        return SourceResult(
            source="nts",
            status="no_data",
            error="국세청에 등록되지 않은 사업자등록번호입니다.",
        )

    data = {
        "biz_no": compact(row.get("b_no")) or "",
        "status": b_stt or STATUS_LABELS.get(b_stt_cd, ""),
        "status_code": b_stt_cd,
        "tax_type": tax_type,
        "tax_type_code": compact(row.get("tax_type_cd")),
        "closure_date": yyyymmdd(row.get("end_dt")) or None,
        "tax_type_change_date": yyyymmdd(row.get("tax_type_change_dt")) or None,
        "invoice_apply_date": yyyymmdd(row.get("invoice_apply_dt")) or None,
        "unit_taxation": compact(row.get("utcc_yn")) == "Y",
        "checked_at": now_iso(),
    }
    return SourceResult(source="nts", status="ok", data=data, fetched_at=now_iso())


async def fetch(ctx: FetchContext) -> SourceResult:
    started = time.monotonic()
    if ctx.demo:
        fixture = load_demo("nts")
        if fixture and compact((fixture.get("data") or [{}])[0].get("b_no")) in {"", ctx.biz_no}:
            result = parse_status(fixture)
            result.latency_ms = elapsed_ms(started)
            return result
        return SourceResult(source="nts", status="no_data", error="데모 데이터에 없는 사업자번호입니다.", fetched_at=now_iso())

    key = config.data_go_kr_key()
    if not key:
        return _error_result(started, "unconfigured", "DATA_GO_KR_API_KEY가 설정되지 않았습니다.")

    async def factory() -> SourceResult:
        try:
            payload = await _call(ctx, key)
        except UpstreamError as exc:
            return _error_result(started, exc.status, str(exc))
        result = parse_status(payload)
        result.latency_ms = elapsed_ms(started)
        result.fetched_at = result.fetched_at or now_iso()
        return result

    return await cached_fetch(
        source="nts",
        key=f"nts:{ctx.biz_no}",
        ttl=config.cache_ttl("nts"),
        factory=factory,
        refresh=ctx.refresh,
    )


def closure_year(payload: dict[str, Any]) -> int | None:
    """Helper used by tests/diagnostics."""
    return to_int(payload.get("closure_date"))
