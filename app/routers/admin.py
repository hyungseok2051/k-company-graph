"""Admin surface: API keys, quota resets, the scheduled change-detection run.

Everything here is closed while ``KCG_ADMIN_TOKEN`` is unset, and every response
shows a key prefix only — a key value is returned exactly once, at creation.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import cache, db, security, watches as watch_service
from ..deps import get_sender, get_upstream
from ..http import UpstreamClient
from ..plans import PLANS, get_plan
from ..schemas import KeyCreated, KeyOut
from ..security import require_admin
from ..webhook import WebhookSender

router = APIRouter(prefix="/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])


class KeyCreateRequest(BaseModel):
    label: str = Field(default="", max_length=120, examples=["acme-prod"])
    plan: str = Field(default="free", examples=["starter"])
    api_key: str | None = Field(
        default=None,
        min_length=8,
        max_length=128,
        description="고객이 이미 가진 키(예: Polar 라이선스 키)를 그대로 등록할 때만 지정",
        examples=["KCG-XXXX-XXXX-XXXX"],
    )


class RunChecksRequest(BaseModel):
    limit: int = Field(default=50, ge=1, le=500)


def _key_out(row: db.ApiKey) -> KeyOut:
    return KeyOut(
        id=row.id,
        prefix=row.prefix,
        label=row.label,
        plan=row.plan,
        active=row.active,
        created_at=row.created_at.replace(microsecond=0).isoformat(),
        quota_period=row.quota_period or "",
        quota_used=row.quota_used or 0,
    )


@router.post("/keys", response_model=KeyCreated, status_code=201, summary="API 키 발급")
async def create_key(payload: KeyCreateRequest, session: Session = Depends(db.get_db)) -> KeyCreated:
    plan_id = payload.plan.lower()
    if plan_id not in PLANS:
        raise HTTPException(
            status_code=422,
            detail={"code": "unknown_plan", "message": f"플랜은 {', '.join(PLANS)} 중 하나입니다."},
        )
    if payload.api_key and security.find_key(session, payload.api_key.strip()) is not None:
        raise HTTPException(
            status_code=409,
            detail={"code": "api_key_exists", "message": "이미 등록된 키 값입니다."},
        )
    row, full = security.create_api_key(
        session, label=payload.label, plan=plan_id, provided=payload.api_key
    )
    return KeyCreated(
        id=row.id,
        api_key=full,
        prefix=row.prefix,
        label=row.label,
        plan=row.plan,
        created_at=row.created_at.replace(microsecond=0).isoformat(),
    )


@router.get("/keys", response_model=list[KeyOut], summary="API 키 목록 (키 값은 노출되지 않음)")
async def list_keys(session: Session = Depends(db.get_db)) -> list[KeyOut]:
    rows = session.scalars(select(db.ApiKey).order_by(db.ApiKey.created_at.desc())).all()
    return [_key_out(row) for row in rows]


@router.post("/keys/{key_id}/revoke", response_model=KeyOut, summary="API 키 폐기")
async def revoke_key(key_id: str, session: Session = Depends(db.get_db)) -> KeyOut:
    row = session.get(db.ApiKey, key_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "key_not_found", "message": "키를 찾을 수 없습니다."})
    row.active = False
    row.revoked_at = datetime.now(timezone.utc)
    session.flush()
    return _key_out(row)


@router.post("/keys/{key_id}/reset-quota", response_model=KeyOut, summary="월 쿼터 초기화")
async def reset_quota(key_id: str, session: Session = Depends(db.get_db)) -> KeyOut:
    row = session.get(db.ApiKey, key_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "key_not_found", "message": "키를 찾을 수 없습니다."})
    row.quota_used = 0
    row.quota_period = datetime.now(timezone.utc).strftime("%Y-%m")
    row.minute_count = 0
    session.flush()
    return _key_out(row)


@router.post("/checks/run", summary="활성 워치 전체 변경 감지 실행 (크론용)")
async def run_checks(
    payload: RunChecksRequest | None = None,
    session: Session = Depends(db.get_db),
    client: UpstreamClient = Depends(get_upstream),
    sender: WebhookSender = Depends(get_sender),
) -> dict[str, Any]:
    limit = (payload or RunChecksRequest()).limit
    watches = session.scalars(
        select(db.Watch).where(db.Watch.active.is_(True)).order_by(db.Watch.last_checked_at.asc().nulls_first()).limit(limit)
    ).all()
    summary: dict[str, Any] = {
        "checked": 0,
        "events": 0,
        "delivered": 0,
        "failed": 0,
        "errors": [],
    }
    for watch in watches:
        plan = get_plan(watch.api_key.plan if watch.api_key else "free")
        try:
            outcome = await watch_service.run_check(
                session, watch, plan=plan, client=client, sender=sender
            )
        except Exception as exc:  # keep one bad watch from stopping the batch
            summary["errors"].append({"watch_id": watch.id, "error": type(exc).__name__})
            continue
        summary["checked"] += 1
        summary["events"] += len(outcome.result.events)
        for delivery in outcome.result.deliveries:
            if delivery.status == "delivered":
                summary["delivered"] += 1
            else:
                summary["failed"] += 1
    session.commit()
    return summary


@router.post("/cache/clear", summary="TTL 캐시 비우기")
async def clear_cache() -> dict[str, Any]:
    cache.reset_all()
    return {"cleared": True, "at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}
