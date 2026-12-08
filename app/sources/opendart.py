"""금융감독원 OpenDART (전자공시).

Two calls per company: 기업개황 (company.json) for the official corporate
identity, and 공시검색 (list.json) for recent filings. DART keys its data by
``corp_code`` (8-digit 고유번호), not by business number, so the mapping lives in
our own table and is verified against DART's ``bizr_no`` before it is trusted.

Deliberate omission: DART returns ``phn_no``/``fax_no``. They are dropped in
:func:`parse_company` — the product does not need them and this service never
ships contact data.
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
    yyyymmdd,
)

MARKET_LABELS = {"Y": "유가증권", "K": "코스닥", "N": "코넥스", "E": "기타"}

# OpenDART status codes worth distinguishing.
_STATUS_NO_DATA = "013"
_STATUS_BAD_KEY = {"010", "011", "012"}
_STATUS_RATE_LIMIT = {"020", "021"}


def _fail(started: float, status: str, message: str) -> SourceResult:
    return SourceResult(
        source="opendart",
        status=status,
        error=message,
        latency_ms=elapsed_ms(started),
        fetched_at=now_iso(),
    )


async def _call(ctx: FetchContext, endpoint: str, params: dict[str, Any], key: str) -> dict[str, Any]:
    result = await ctx.client.request(
        "GET",
        f"{config.OPENDART_BASE}/{endpoint}",
        params={**params, "crtfc_key": key},
        budget=ctx.budget,
    )
    return result.json_data or {}


def parse_company(payload: dict[str, Any], biz_no: str) -> SourceResult:
    """Parse ``company.json`` and verify it really is *biz_no*."""
    status = compact(payload.get("status"))
    if status == _STATUS_NO_DATA:
        return SourceResult(source="opendart", status="no_data", error="OpenDART에 등록된 기업이 아닙니다.")
    if status in _STATUS_BAD_KEY:
        return SourceResult(source="opendart", status="error", error="OpenDART 인증키가 유효하지 않습니다.")
    if status in _STATUS_RATE_LIMIT:
        return SourceResult(source="opendart", status="rate_limited", error="OpenDART 호출 한도를 초과했습니다.")
    if status not in {"", "000"}:
        return SourceResult(
            source="opendart",
            status="error",
            error=f"OpenDART 오류: {compact(payload.get('message')) or status}"[:200],
        )

    dart_biz = "".join(ch for ch in compact(payload.get("bizr_no")) if ch.isdigit())
    if dart_biz and dart_biz != biz_no:
        return SourceResult(
            source="opendart",
            status="no_data",
            error="연결된 OpenDART 고유번호가 이 사업자등록번호와 일치하지 않습니다.",
        )

    address = " ".join(
        part for part in (compact(payload.get("adres")),) if part
    ).strip()
    data = {
        "corp_code": compact(payload.get("corp_code")),
        "corp_name": compact(payload.get("corp_name")),
        "corp_name_eng": compact(payload.get("corp_name_eng")),
        "stock_name": compact(payload.get("stock_name")),
        "stock_code": compact(payload.get("stock_code")),
        "market": compact(payload.get("corp_cls")),
        "market_label": MARKET_LABELS.get(compact(payload.get("corp_cls")), ""),
        "ceo_name": compact(payload.get("ceo_nm")),
        "jurir_no": compact(payload.get("jurir_no")),
        "biz_no": dart_biz,
        "address": address,
        "homepage": compact(payload.get("hm_url")) or compact(payload.get("ir_url")),
        "industry_code": compact(payload.get("induty_code")),
        "founded_date": yyyymmdd(payload.get("est_dt")),
        "fiscal_month": compact(payload.get("acc_mt")),
        "checked_at": now_iso(),
        # phn_no / fax_no intentionally not copied.
    }
    return SourceResult(source="opendart", status="ok", data=data, fetched_at=now_iso())


def parse_disclosures(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    status = compact(payload.get("status"))
    if status == _STATUS_NO_DATA:
        return [], None
    if status in _STATUS_BAD_KEY:
        return [], "OpenDART 인증키가 유효하지 않습니다."
    if status in _STATUS_RATE_LIMIT:
        return [], "OpenDART 호출 한도를 초과했습니다."
    if status not in {"", "000"}:
        return [], f"OpenDART 공시검색 오류: {compact(payload.get('message')) or status}"[:200]

    parsed: list[dict[str, Any]] = []
    for row in items(payload) or payload.get("list") or []:
        rcept_no = compact(row.get("rcept_no"))
        if not rcept_no:
            continue
        parsed.append(
            {
                "rcept_no": rcept_no,
                "report_nm": compact(row.get("report_nm")),
                "rcept_dt": yyyymmdd(row.get("rcept_dt")),
                "flr_nm": compact(row.get("flr_nm")),
                "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}",
            }
        )
    parsed.sort(key=lambda item: item["rcept_dt"], reverse=True)
    return parsed, None


async def fetch(ctx: FetchContext) -> SourceResult:
    started = time.monotonic()
    corp_code = ctx.corp_code

    if ctx.demo:
        company_fixture = load_demo("opendart_company")
        list_fixture = load_demo("opendart_list") or {}
        if company_fixture and (compact(company_fixture.get("bizr_no")) in {"", ctx.biz_no}):
            result = parse_company(company_fixture, ctx.biz_no)
            if result.ok:
                disclosures, _ = parse_disclosures(list_fixture)
                result.data["disclosures"] = disclosures
                result.data["disclosure_count"] = len(disclosures)
            result.latency_ms = elapsed_ms(started)
            return result
        return SourceResult(source="opendart", status="no_data", error="데모 데이터에 없는 사업자번호입니다.", fetched_at=now_iso())

    key = config.opendart_key()
    if not key:
        return _fail(started, "unconfigured", "OPENDART_API_KEY가 설정되지 않았습니다.")
    if not corp_code:
        return SourceResult(
            source="opendart",
            status="no_data",
            error=(
                "OpenDART 고유번호(corp_code)가 연결되지 않았습니다. "
                "POST /v1/companies/{biz_no}/dart-link 로 8자리 고유번호를 연결하면 공시가 포함됩니다."
            ),
            latency_ms=elapsed_ms(started),
            fetched_at=now_iso(),
        )

    cache_key = f"opendart:{ctx.biz_no}:{corp_code}"

    async def factory() -> SourceResult:
        try:
            company_payload = await _call(ctx, "company.json", {"corp_code": corp_code}, key)
        except UpstreamError as exc:
            return _fail(started, exc.status, str(exc))
        result = parse_company(company_payload, ctx.biz_no)
        if not result.ok:
            return result

        end = date.today()
        begin = end - timedelta(days=config.disclosure_lookback_days())
        try:
            list_payload = await _call(
                ctx,
                "list.json",
                {
                    "corp_code": corp_code,
                    "bgn_de": begin.strftime("%Y%m%d"),
                    "end_de": end.strftime("%Y%m%d"),
                    "sort": "date",
                    "sort_mth": "desc",
                    "page_count": config.OPENDART_PAGE_COUNT,
                },
                key,
            )
            disclosures, disclosure_error = parse_disclosures(list_payload)
        except UpstreamError as exc:
            disclosures, disclosure_error = [], str(exc)

        result.data["disclosures"] = disclosures
        result.data["disclosure_count"] = len(disclosures)
        if disclosure_error:
            result.data["disclosure_error"] = disclosure_error
        result.latency_ms = elapsed_ms(started)
        return result

    return await cached_fetch(
        source="opendart",
        key=cache_key,
        ttl=config.cache_ttl("opendart"),
        factory=factory,
        refresh=ctx.refresh,
    )
