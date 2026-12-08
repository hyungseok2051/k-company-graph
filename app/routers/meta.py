"""Meta endpoints: health, prices, source readiness, usage."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import config, db
from ..plans import PLANS, plan_list
from ..schemas import PlanOut, UsageOut
from ..security import KeyContext, require_api_key

router = APIRouter(tags=["meta"])


@router.get("/health", summary="헬스 체크 (키 불필요)")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": config.SERVICE_NAME,
        "version": config.SERVICE_VERSION,
        "api_version": config.API_VERSION,
        "time": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "demo_mode": config.demo_mode(),
        "sources": {
            "opendart": bool(config.opendart_key()),
            "nts": bool(config.data_go_kr_key()),
            "g2b": bool(config.data_go_kr_key()),
            "fsc": bool(config.data_go_kr_key()),
        },
    }


@router.get("/v1/plans", response_model=list[PlanOut], summary="요금제 (키 불필요)")
async def plans() -> list[PlanOut]:
    return [
        PlanOut(**plan, checkout_url=config.checkout_url(plan["id"]))
        for plan in plan_list()
    ]


@router.get("/v1/sources", summary="소스 준비 상태와 활용 신청 안내 (키 불필요)")
async def sources() -> dict[str, Any]:
    return {
        "attribution": config.ATTRIBUTION,
        "sources": [
            {
                "id": "nts",
                "name": config.SOURCE_LABELS["nts"],
                "configured": bool(config.data_go_kr_key()),
                "dataset": "국세청_사업자등록 상태조회 (odcloud)",
                "apply_url": "https://www.data.go.kr/data/15081808/openapi.do",
                "plan": "free",
            },
            {
                "id": "fsc",
                "name": config.SOURCE_LABELS["fsc"],
                "configured": bool(config.data_go_kr_key()),
                "dataset": "금융위원회_기업기본정보 (15043184)",
                "apply_url": "https://www.data.go.kr/data/15043184/openapi.do",
                "plan": "free",
            },
            {
                "id": "opendart",
                "name": config.SOURCE_LABELS["opendart"],
                "configured": bool(config.opendart_key()),
                "dataset": "OpenDART 기업개황 + 공시검색",
                "apply_url": "https://opendart.fss.or.kr/",
                "plan": "starter",
            },
            {
                "id": "g2b",
                "name": config.SOURCE_LABELS["g2b"],
                "configured": bool(config.data_go_kr_key()),
                "dataset": "조달청_나라장터 공공데이터개방표준서비스 (15058815)",
                "apply_url": "https://www.data.go.kr/data/15058815/openapi.do",
                "plan": "starter",
            },
        ],
    }


@router.get("/v1/usage", response_model=UsageOut, summary="내 키의 사용량")
async def usage(
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
) -> UsageOut:
    watches_used = session.scalar(
        select(func.count()).select_from(db.Watch).where(db.Watch.api_key_id == ctx.api_key.id)
    ) or 0
    row = ctx.api_key
    return UsageOut(
        plan=ctx.plan.id,
        plan_name=ctx.plan.name,
        quota_limit=ctx.plan.monthly_quota,
        quota_used=row.quota_used,
        quota_remaining=max(0, ctx.plan.monthly_quota - row.quota_used),
        quota_period=row.quota_period or "",
        requests_per_minute=ctx.plan.requests_per_minute,
        watches_used=int(watches_used),
        watches_limit=ctx.plan.max_watches,
    )
