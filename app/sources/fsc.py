"""금융위원회 기업기본정보 — 기업개요조회 (getCorpOutline_V2).

Fills the corporate-registry side of the profile: 법인등록번호, 영문명, 대표자,
설립일, 소재지, 상장시장, 종업원 수, 표준산업분류, 홈페이지.

The operation is documented with ``crno``/``corpNm``; ``bzno`` (10-digit business
number) is accepted as well and is what this adapter prefers. Every row is
filtered again on the returned ``bzno`` so a name search can never attach another
company's data.

Contact fields (``enpTlno`` / ``enpFxno``) are not copied into our output.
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
    items,
    load_demo,
    now_iso,
    result_code,
    result_message,
    to_int,
    total_count,
    yyyymmdd,
)

_OK_CODES = {"00", "0"}
_NO_DATA_CODES = {"03", "3"}


def _fail(started: float, status: str, message: str) -> SourceResult:
    return SourceResult(
        source="fsc",
        status=status,
        error=message,
        latency_ms=elapsed_ms(started),
        fetched_at=now_iso(),
    )


def _digits(value: Any) -> str:
    return "".join(ch for ch in compact(value) if ch.isdigit())


def parse_row(row: dict[str, Any]) -> dict[str, Any]:
    address_parts = [compact(row.get("enpBsadr")), compact(row.get("enpDtadr"))]
    address = " ".join(part for part in address_parts if part)
    return {
        "crno": _digits(row.get("crno")),
        "corp_name": compact(row.get("corpNm")),
        "corp_name_eng": compact(row.get("corpEnsnNm")),
        "representative": compact(row.get("enpRprFnm")),
        "market_label": compact(row.get("corpRegMrktDcdNm")),
        "market_code": compact(row.get("corpRegMrktDcd")),
        "address": address,
        "founded_date": yyyymmdd(row.get("enpEstbDt")),
        "employee_count": to_int(row.get("enpEmpeCnt")),
        "homepage": compact(row.get("enpHmpgUrl")),
        "industry": compact(row.get("sicNm")),
        "main_business": compact(row.get("enpMainBizNm")),
        "fiscal_month": compact(row.get("enpStacMm")),
        "checked_at": now_iso(),
        # enpTlno / enpFxno intentionally not copied.
    }


def select_row(rows: list[dict[str, Any]], biz_no: str) -> dict[str, Any] | None:
    for row in rows:
        if isinstance(row, dict) and _digits(row.get("bzno")) == biz_no:
            return row
    return None


async def _call(ctx: FetchContext, key: str, params: dict[str, Any]) -> dict[str, Any]:
    result = await ctx.client.request(
        "GET",
        config.FSC_CORP_URL,
        params={
            "serviceKey": key,
            "pageNo": 1,
            "numOfRows": 10,
            "resultType": "json",
            **params,
        },
        budget=ctx.budget,
    )
    return result.json_data or {}


async def fetch(ctx: FetchContext) -> SourceResult:
    started = time.monotonic()
    if ctx.demo:
        fixture = load_demo("fsc")
        if fixture:
            rows = items(fixture)
            row = select_row(rows, ctx.biz_no)
            if row is None:
                return SourceResult(source="fsc", status="no_data", error="금융위 기업정보에 없는 사업자번호입니다.", fetched_at=now_iso())
            return SourceResult(
                source="fsc",
                status="ok",
                data=parse_row(row),
                latency_ms=elapsed_ms(started),
                fetched_at=now_iso(),
            )
        return SourceResult(source="fsc", status="no_data", error="데모 기업정보가 없습니다.", fetched_at=now_iso())

    key = config.data_go_kr_key()
    if not key:
        return _fail(started, "unconfigured", "DATA_GO_KR_API_KEY가 설정되지 않았습니다.")

    cache_key = f"fsc:{ctx.biz_no}"

    async def factory() -> SourceResult:
        try:
            payload = await _call(ctx, key, {"bzno": ctx.biz_no})
        except UpstreamError as exc:
            return _fail(started, exc.status, str(exc))

        code = result_code(payload)
        if code in _NO_DATA_CODES:
            return SourceResult(source="fsc", status="no_data", error="금융위 기업정보에 조회 결과가 없습니다.", fetched_at=now_iso())
        if code not in _OK_CODES:
            message = result_message(payload) or "금융위 기업정보 API가 요청을 거부했습니다."
            return _fail(started, "error", message[:200])

        rows = items(payload)
        row = select_row(rows, ctx.biz_no)

        if row is None and ctx.name_hint:
            # Some deployments ignore bzno; fall back to a name search and
            # still require the returned bzno to match exactly.
            try:
                payload = await _call(ctx, key, {"corpNm": ctx.name_hint})
            except UpstreamError as exc:
                return _fail(started, exc.status, str(exc))
            rows = items(payload)
            row = select_row(rows, ctx.biz_no)

        if row is None:
            count = total_count(payload) or 0
            reason = "금융위 기업정보에 이 사업자번호가 없습니다." if count else "금융위 기업정보에 조회 결과가 없습니다."
            return SourceResult(source="fsc", status="no_data", error=reason, fetched_at=now_iso())

        return SourceResult(
            source="fsc",
            status="ok",
            data=parse_row(row),
            latency_ms=elapsed_ms(started),
            fetched_at=now_iso(),
        )

    return await cached_fetch(
        source="fsc",
        key=cache_key,
        ttl=config.cache_ttl("fsc"),
        factory=factory,
        refresh=ctx.refresh,
    )
