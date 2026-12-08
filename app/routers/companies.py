"""Company endpoints: the unified lookup and its per-source drill-downs."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config, db, merge, security
from ..bizno import BizNoError, format_biz_no, normalize_biz_no
from ..deps import get_upstream
from ..http import UpstreamClient
from ..schemas import (
    BulkItem,
    BulkRequest,
    BulkResponse,
    CompanyResponse,
    ContractListResponse,
    DartLinkRequest,
    DartLinkResponse,
    DisclosureListResponse,
)
from ..security import KeyContext, require_api_key
from ..sources import fsc, g2b, nts, opendart
from ..sources.base import FetchContext, SourceResult
from ..http import Budget

router = APIRouter(prefix="/v1/companies", tags=["companies"])

SINGLE_SOURCE = {"opendart": opendart.fetch, "g2b": g2b.fetch, "fsc": fsc.fetch, "nts": nts.fetch}


def normalized(biz_no: str) -> str:
    try:
        return normalize_biz_no(biz_no)
    except BizNoError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc), "biz_no": str(biz_no)},
        ) from exc


def _set_source_headers(response: Response, results: list[SourceResult]) -> None:
    ok = sorted({r.source for r in results if r.ok})
    response.headers["X-Data-Sources"] = ",".join(ok) if ok else "none"
    response.headers["X-Data-Attribution"] = "OpenDART; NTS; data.go.kr(G2B, FSC)"
    response.headers["Cache-Control"] = "no-store"


def _not_found(biz_no: str, exc: merge.CompanyNotFound) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "code": "company_not_found",
            "message": "어느 소스에서도 이 사업자등록번호의 기업 정보를 찾지 못했습니다.",
            "biz_no": biz_no,
            "sources": [r.status_payload() for r in exc.sources],
        },
    )


def _unconfigured(exc: merge.SourcesUnconfigured) -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={
            "code": "sources_unconfigured",
            "message": "소스 API 키가 설정되지 않아 조회할 수 없습니다. .env 의 OPENDART_API_KEY / DATA_GO_KR_API_KEY 를 설정하세요.",
            "sources": [r.status_payload() for r in exc.sources],
        },
    )


@router.get(
    "/{biz_no}",
    response_model=CompanyResponse,
    summary="사업자등록번호 하나로 4개 공식 소스 통합 조회",
    description=(
        "국세청 상태, OpenDART 기업개황·공시, 금융위 기업개황, 나라장터 계약을 "
        "사업자등록번호 기준으로 병합합니다. 체크섬이 틀린 번호는 소스를 호출하지 않고 422로 거절합니다."
    ),
)
async def get_company(
    biz_no: str,
    request: Request,
    response: Response,
    refresh: bool = Query(default=False, description="캐시를 무시하고 실시간 조회 (Pro 이상)"),
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    client: UpstreamClient = Depends(get_upstream),
) -> CompanyResponse:
    digits = normalized(biz_no)
    if refresh:
        ctx.require("bypass_cache")
    try:
        bundle = await merge.build_bundle(
            session=session, client=client, biz_no=digits, plan=ctx.plan, refresh=refresh
        )
    except merge.CompanyNotFound as exc:
        raise _not_found(digits, exc) from exc
    except merge.SourcesUnconfigured as exc:
        raise _unconfigured(exc) from exc

    _set_source_headers(response, bundle.sources)
    return merge.to_response(
        bundle, request_id=request.state.request_id, plan=ctx.plan, demo=config.demo_mode()
    )


@router.get(
    "/{biz_no}/disclosures",
    response_model=DisclosureListResponse,
    summary="최근 공시 (OpenDART)",
)
async def get_disclosures(
    biz_no: str,
    response: Response,
    refresh: bool = Query(default=False),
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    client: UpstreamClient = Depends(get_upstream),
) -> DisclosureListResponse:
    digits = normalized(biz_no)
    ctx.require("disclosures")
    if refresh:
        ctx.require("bypass_cache")
    result = await _fetch_single(session, client, "opendart", digits, ctx, refresh)
    if result.status == "no_data" and "corp_code" in (result.error or "").lower():
        raise HTTPException(
            status_code=409,
            detail={
                "code": "dart_not_linked",
                "message": result.error,
                "hint": f"POST /v1/companies/{format_biz_no(digits)}/dart-link 로 고유번호를 연결하세요.",
            },
        )
    _raise_for_source(result)
    data = result.data
    _set_source_headers(response, [result])
    return DisclosureListResponse(
        biz_no=digits,
        biz_no_formatted=format_biz_no(digits),
        corp_code=data.get("corp_code"),
        disclosures=data.get("disclosures") or [],
        source=result.status_payload(),
        attribution=config.ATTRIBUTION,
    )


@router.get(
    "/{biz_no}/contracts",
    response_model=ContractListResponse,
    summary="최근 나라장터 계약 (G2B)",
)
async def get_contracts(
    biz_no: str,
    response: Response,
    refresh: bool = Query(default=False),
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    client: UpstreamClient = Depends(get_upstream),
) -> ContractListResponse:
    digits = normalized(biz_no)
    ctx.require("contracts")
    if refresh:
        ctx.require("bypass_cache")
    result = await _fetch_single(session, client, "g2b", digits, ctx, refresh)
    _raise_for_source(result)
    _set_source_headers(response, [result])
    return ContractListResponse(
        biz_no=digits,
        biz_no_formatted=format_biz_no(digits),
        contracts=result.data.get("contracts") or [],
        window=result.data.get("window") or {},
        source=result.status_payload(),
        attribution=config.ATTRIBUTION,
    )


@router.post(
    "/{biz_no}/dart-link",
    response_model=DartLinkResponse,
    summary="OpenDART 고유번호 연결 (사업자번호 대조 후 저장)",
    description=(
        "OpenDART는 사업자등록번호가 아니라 8자리 고유번호로 공시를 찾습니다. "
        "이 엔드포인트는 고유번호로 기업개황을 조회해 사업자번호가 일치할 때만 저장합니다."
    ),
)
async def link_dart(
    biz_no: str,
    payload: DartLinkRequest,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    client: UpstreamClient = Depends(get_upstream),
) -> DartLinkResponse:
    digits = normalized(biz_no)
    ctx.require("disclosures")
    corp_code = payload.corp_code.strip()
    if not corp_code.isdigit() or len(corp_code) != 8:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_corp_code", "message": "OpenDART 고유번호는 8자리 숫자입니다."},
        )
    key = config.opendart_key()
    if not key:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "source_unconfigured",
                "message": "OPENDART_API_KEY가 설정되지 않았습니다.",
                "source": "opendart",
            },
        )
    try:
        result = await client.request(
            "GET",
            f"{config.OPENDART_BASE}/company.json",
            params={"corp_code": corp_code, "crtfc_key": key},
            budget=Budget(),
        )
    except Exception as exc:  # UpstreamError and friends
        raise HTTPException(
            status_code=502,
            detail={"code": "upstream_error", "message": f"OpenDART 조회에 실패했습니다: {type(exc).__name__}"},
        ) from exc

    parsed = opendart.parse_company(result.json_data or {}, digits)
    if not parsed.ok:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "dart_link_mismatch",
                "message": parsed.error or "이 고유번호는 해당 사업자등록번호와 연결되지 않습니다.",
                "biz_no": digits,
                "corp_code": corp_code,
            },
        )

    row = session.get(db.DartMap, digits) or db.DartMap(biz_no=digits, corp_code=corp_code)
    row.corp_code = corp_code
    row.corp_name = parsed.data.get("corp_name", "")
    row.source = "api"
    row.verified_at = datetime.now(timezone.utc)
    session.add(row)
    session.flush()
    return DartLinkResponse(
        biz_no=digits,
        corp_code=corp_code,
        corp_name=row.corp_name,
        stock_code=parsed.data.get("stock_code") or None,
        verified_at=row.verified_at.replace(microsecond=0).isoformat(),
    )


@router.post(
    "/bulk",
    response_model=BulkResponse,
    summary="사업자번호 최대 20건 일괄 조회 (Business)",
)
async def bulk_lookup(
    payload: BulkRequest,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    client: UpstreamClient = Depends(get_upstream),
) -> BulkResponse:
    ctx.require("bulk_lookup")
    ordered: list[tuple[str, str | None, dict | None]] = []
    unique: list[str] = []
    for raw in payload.biz_nos:
        try:
            digits = normalize_biz_no(raw)
        except BizNoError as exc:
            ordered.append((raw, None, {"code": exc.code, "message": str(exc)}))
            continue
        if digits not in unique:
            unique.append(digits)
        ordered.append((raw, digits, None))

    security.consume(session, ctx, cost=max(0, len(unique) - 1))

    built: dict[str, BulkItem] = {}
    for digits in unique:
        try:
            bundle = await merge.build_bundle(
                session=session, client=client, biz_no=digits, plan=ctx.plan, refresh=False
            )
            built[digits] = BulkItem(biz_no=digits, ok=True, profile=bundle.profile)
        except merge.CompanyNotFound:
            built[digits] = BulkItem(
                biz_no=digits,
                ok=False,
                error={"code": "company_not_found", "message": "기업 정보를 찾지 못했습니다."},
            )
        except merge.SourcesUnconfigured:
            built[digits] = BulkItem(
                biz_no=digits,
                ok=False,
                error={"code": "sources_unconfigured", "message": "소스 API 키가 설정되지 않았습니다."},
            )

    items: list[BulkItem] = []
    for raw, digits, error in ordered:
        if error is not None:
            items.append(BulkItem(biz_no=raw, ok=False, error=error))
        elif digits is not None:
            items.append(built[digits])
    return BulkResponse(items=items, attribution=config.ATTRIBUTION)


# --------------------------------------------------------------------------- #
async def _fetch_single(
    session: Session,
    client: UpstreamClient,
    source: str,
    biz_no: str,
    ctx: KeyContext,
    refresh: bool,
) -> SourceResult:
    mapping = session.get(db.DartMap, biz_no)
    fetch_ctx = FetchContext(
        biz_no=biz_no,
        client=client,
        budget=Budget(),
        corp_code=mapping.corp_code if mapping else None,
        refresh=refresh or ctx.plan.bypass_cache,
        demo=config.demo_mode(),
    )
    return await asyncio.wait_for(SINGLE_SOURCE[source](fetch_ctx), timeout=config.upstream_budget() + 2)


def _raise_for_source(result: SourceResult) -> None:
    if result.status == "ok":
        return
    if result.status == "unconfigured":
        raise HTTPException(
            status_code=503,
            detail={
                "code": "source_unconfigured",
                "message": result.error or "소스 API 키가 설정되지 않았습니다.",
                "source": result.source,
            },
        )
    if result.status == "no_data":
        raise HTTPException(
            status_code=404,
            detail={
                "code": "no_data",
                "message": result.error or "해당 소스에 데이터가 없습니다.",
                "source": result.source,
            },
        )
    if result.status == "rate_limited":
        raise HTTPException(
            status_code=429,
            detail={
                "code": "upstream_rate_limited",
                "message": result.error or "업스트림 호출 한도를 초과했습니다.",
                "source": result.source,
            },
        )
    raise HTTPException(
        status_code=502,
        detail={
            "code": "upstream_error",
            "message": result.error or "업스트림 오류입니다.",
            "source": result.source,
        },
    )
