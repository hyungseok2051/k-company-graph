"""조달청 나라장터(G2B) 계약정보 — 공공데이터개방표준서비스.

Chosen over 나라장터 계약정보서비스 because its 행안부 개방표준 schema carries
``rprsntCorpBizrno`` (the supplier's business number). That makes matching exact:
one business number in, that supplier's public contracts out — no fuzzy name
matching, no scraping.

Portal limits respected here: the contract-info operation only accepts a short
contract-date window (the portal tightened it to 1 day on 2026-11-10), so the
adapter scans a small window (default 3 days, hard cap 7) and pages at most
``G2B_MAX_PAGES`` times. The window is reported in the response so a caller
knows exactly what "new contract" means for this source.

Personal data note: supplier representative / contact fields in the payload are
never copied into our output.
"""

from __future__ import annotations

import time
from datetime import date, timedelta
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
)

_OK_CODES = {"00", "0"}
_NO_DATA_CODES = {"03", "3"}


def _fail(started: float, status: str, message: str) -> SourceResult:
    return SourceResult(
        source="g2b",
        status=status,
        error=message,
        latency_ms=elapsed_ms(started),
        fetched_at=now_iso(),
    )


def _digits(value: Any) -> str:
    return "".join(ch for ch in compact(value) if ch.isdigit())


def parse_contract(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "cntrct_no": compact(row.get("cntrctNo")),
        "unty_cntrct_no": compact(row.get("untyCntrctNo")),
        "name": compact(row.get("cntrctNm")),
        "contract_date": compact(row.get("cntrctCnclsDate")),
        "amount_krw": to_int(row.get("cntrctAmt")),
        "business_div": compact(row.get("bsnsDivNm")),
        "method": compact(row.get("cntrctCnclsMthdNm")),
        "agency": compact(row.get("dminsttNm")) or compact(row.get("cntrctInsttNm")),
    }


def select_contracts(rows: list[dict[str, Any]], biz_no: str) -> list[dict[str, Any]]:
    """Keep only rows whose supplier business number is exactly *biz_no*."""
    selected: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if _digits(row.get("rprsntCorpBizrno")) != biz_no:
            continue
        contract = parse_contract(row)
        if contract["cntrct_no"] or contract["unty_cntrct_no"]:
            selected.append(contract)
    # Newest first, deterministic for diffing.
    selected.sort(key=lambda item: (item["contract_date"], item["cntrct_no"]), reverse=True)
    return selected


def _window(days: int) -> tuple[date, date]:
    end = date.today()
    begin = end - timedelta(days=max(1, days) - 1)
    return begin, end


async def _call(ctx: FetchContext, key: str, begin: date, end: date, page: int) -> dict[str, Any]:
    result = await ctx.client.request(
        "GET",
        config.G2B_CONTRACT_URL,
        params={
            "serviceKey": key,
            "pageNo": page,
            "numOfRows": config.G2B_PAGE_ROWS,
            "type": "json",
            "cntrctCnclsBgnDate": begin.strftime("%Y%m%d"),
            "cntrctCnclsEndDate": end.strftime("%Y%m%d"),
        },
        budget=ctx.budget,
    )
    return result.json_data or {}


async def fetch(ctx: FetchContext) -> SourceResult:
    started = time.monotonic()
    days = config.g2b_lookback_days()
    begin, end = _window(days)
    window_info = {
        "begin": begin.isoformat(),
        "end": end.isoformat(),
        "days": days,
        "match_key": "rprsntCorpBizrno",
    }

    if ctx.demo:
        fixture = load_demo("g2b_contracts")
        if fixture:
            rows = items(fixture)
            selected = select_contracts(rows, ctx.biz_no)
            return SourceResult(
                source="g2b",
                status="ok",
                data={
                    "contracts": selected,
                    "matched": len(selected),
                    "scanned": len(rows),
                    "window": window_info,
                    "checked_at": now_iso(),
                },
                latency_ms=elapsed_ms(started),
                fetched_at=now_iso(),
            )
        return SourceResult(source="g2b", status="no_data", error="데모 계약 데이터가 없습니다.", fetched_at=now_iso())

    key = config.data_go_kr_key()
    if not key:
        return _fail(started, "unconfigured", "DATA_GO_KR_API_KEY가 설정되지 않았습니다.")

    cache_key = f"g2b:{ctx.biz_no}:{begin.isoformat()}:{end.isoformat()}"

    async def factory() -> SourceResult:
        scanned_rows: list[dict[str, Any]] = []
        total: int | None = None
        page = 1
        try:
            while page <= config.G2B_MAX_PAGES:
                payload = await _call(ctx, key, begin, end, page)
                code = result_code(payload)
                if code in _NO_DATA_CODES:
                    break
                if code not in _OK_CODES:
                    message = result_message(payload) or "나라장터 API가 요청을 거부했습니다."
                    status = "rate_limited" if code in {"22", "30"} else "error"
                    return _fail(started, status, message[:200])
                batch = items(payload)
                if not batch:
                    break
                scanned_rows.extend(batch)
                if total is None:
                    total = total_count(payload)
                if total is not None and len(scanned_rows) >= total:
                    break
                page += 1
        except UpstreamError as exc:
            return _fail(started, exc.status, str(exc))

        selected = select_contracts(scanned_rows, ctx.biz_no)
        return SourceResult(
            source="g2b",
            status="ok",
            data={
                "contracts": selected,
                "matched": len(selected),
                "scanned": len(scanned_rows),
                "window": window_info,
                "checked_at": now_iso(),
            },
            latency_ms=elapsed_ms(started),
            fetched_at=now_iso(),
        )

    return await cached_fetch(
        source="g2b",
        key=cache_key,
        ttl=config.cache_ttl("g2b"),
        factory=factory,
        refresh=ctx.refresh,
    )
