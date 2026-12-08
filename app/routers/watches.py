"""Watchlist + change-webhook endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config, db, security, watches as watch_service
from ..bizno import BizNoError, normalize_biz_no
from ..deps import get_sender, get_upstream
from ..http import UpstreamClient
from ..schemas import (
    CheckResult,
    DeliveryOut,
    EventOut,
    WatchCreate,
    WatchCreated,
    WatchOut,
    WatchUpdate,
)
from ..security import KeyContext, require_api_key
from ..webhook import WebhookSender

router = APIRouter(prefix="/v1/watches", tags=["watches"])


def _owned(session: Session, watch_id: str, ctx: KeyContext) -> db.Watch:
    watch = session.get(db.Watch, watch_id)
    if watch is None or watch.api_key_id != ctx.api_key.id:
        raise HTTPException(
            status_code=404,
            detail={"code": "watch_not_found", "message": "해당 워치를 찾을 수 없습니다."},
        )
    return watch


@router.post(
    "",
    response_model=WatchCreated,
    status_code=201,
    summary="사업자번호 변경 감시 등록 (웹훅)",
    description=(
        "등록 시점의 상태를 기준 스냅샷으로 저장하고, 그 이후의 영업상태·과세유형·법인명·주소 변경, "
        "새 공시, 새 나라장터 계약을 서명된 웹훅으로 보냅니다. "
        "secret은 이 응답에서만 노출되므로 서명 검증에 사용할 곳에 보관하세요."
    ),
)
async def create_watch(
    payload: WatchCreate,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    client: UpstreamClient = Depends(get_upstream),
) -> WatchCreated:
    ctx.require("webhooks")
    try:
        digits = normalize_biz_no(payload.biz_no)
    except BizNoError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc), "biz_no": payload.biz_no},
        ) from exc

    try:
        watch, secret = watch_service.create_watch(
            session,
            api_key_id=ctx.api_key.id,
            plan=ctx.plan,
            biz_no=digits,
            callback_url=str(payload.callback_url),
            events=list(payload.events) if payload.events else None,
        )
    except watch_service.WatchLimitReached as exc:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "watch_limit_reached",
                "message": f"{exc.plan.name} 플랜은 워치를 최대 {exc.plan.max_watches}개까지 등록할 수 있습니다.",
                "used": exc.used,
                "limit": exc.plan.max_watches,
                "upgrade_url": "https://kcompanygraph.example/pricing",
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail={"code": "invalid_callback_url", "message": str(exc)}
        ) from exc

    await watch_service.baseline(session, watch, plan=ctx.plan, client=client)
    data = watch_service.watch_to_dict(watch, session)
    data["secret"] = secret
    return WatchCreated(**data)


@router.get("", response_model=list[WatchOut], summary="내 워치 목록")
async def list_watches(
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    active: bool | None = Query(default=None),
) -> list[WatchOut]:
    stmt = select(db.Watch).where(db.Watch.api_key_id == ctx.api_key.id).order_by(db.Watch.created_at.desc())
    if active is not None:
        stmt = stmt.where(db.Watch.active == active)
    rows = session.scalars(stmt).all()
    return [WatchOut(**watch_service.watch_to_dict(w, session)) for w in rows]


@router.get("/{watch_id}", response_model=WatchOut, summary="워치 상세")
async def get_watch(
    watch_id: str,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
) -> WatchOut:
    watch = _owned(session, watch_id, ctx)
    return WatchOut(**watch_service.watch_to_dict(watch, session))


@router.patch("/{watch_id}", response_model=WatchOut, summary="워치 수정 (일시정지·주소·이벤트)")
async def update_watch(
    watch_id: str,
    payload: WatchUpdate,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
) -> WatchOut:
    ctx.require("webhooks")
    watch = _owned(session, watch_id, ctx)
    if payload.callback_url is not None:
        from ..webhook import validate_callback_url

        try:
            watch.callback_url = validate_callback_url(str(payload.callback_url))
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail={"code": "invalid_callback_url", "message": str(exc)}
            ) from exc
    if payload.events is not None:
        watch.events = list(payload.events)
    if payload.active is not None:
        watch.active = payload.active
    session.flush()
    return WatchOut(**watch_service.watch_to_dict(watch, session))


@router.delete("/{watch_id}", summary="워치 삭제")
async def delete_watch(
    watch_id: str,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
) -> dict[str, Any]:
    watch = _owned(session, watch_id, ctx)
    session.delete(watch)
    return {"id": watch_id, "deleted": True}


@router.post("/{watch_id}/check", response_model=CheckResult, summary="지금 변경 감지 실행")
async def check_watch(
    watch_id: str,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    client: UpstreamClient = Depends(get_upstream),
    sender: WebhookSender = Depends(get_sender),
) -> CheckResult:
    ctx.require("webhooks")
    watch = _owned(session, watch_id, ctx)
    security.consume(session, ctx, cost=1)  # a check is a second billed unit
    outcome = await watch_service.run_check(
        session, watch, plan=ctx.plan, client=client, sender=sender
    )
    return outcome.result


@router.post("/{watch_id}/test", response_model=DeliveryOut, summary="테스트 이벤트 전송")
async def test_watch(
    watch_id: str,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    sender: WebhookSender = Depends(get_sender),
) -> DeliveryOut:
    ctx.require("webhooks")
    watch = _owned(session, watch_id, ctx)
    _, delivery = await watch_service.send_test_event(watch, sender=sender)
    session.add(
        db.Delivery(
            id=delivery.id,
            watch_id=watch.id,
            event_id=delivery.event_id,
            event_type=delivery.event_type,
            status=delivery.status,
            attempts=delivery.attempts,
            response_code=delivery.response_code,
            error=delivery.error,
            payload={"test": True},
        )
    )
    return delivery


@router.get("/{watch_id}/events", response_model=list[EventOut], summary="감지된 변경 이벤트")
async def list_events(
    watch_id: str,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[EventOut]:
    _owned(session, watch_id, ctx)
    rows = session.scalars(
        select(db.Event).where(db.Event.watch_id == watch_id).order_by(db.Event.created_at.desc()).limit(limit)
    ).all()
    return [
        EventOut(
            id=row.id,
            type=row.type,
            created_at=row.created_at.replace(microsecond=0).isoformat(),
            data=row.payload or {},
        )
        for row in rows
    ]


@router.get("/{watch_id}/deliveries", response_model=list[DeliveryOut], summary="웹훅 전송 기록")
async def list_deliveries(
    watch_id: str,
    ctx: KeyContext = Depends(require_api_key),
    session: Session = Depends(db.get_db),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[DeliveryOut]:
    _owned(session, watch_id, ctx)
    rows = session.scalars(
        select(db.Delivery)
        .where(db.Delivery.watch_id == watch_id)
        .order_by(db.Delivery.created_at.desc())
        .limit(limit)
    ).all()
    return [
        DeliveryOut(
            id=row.id,
            event_id=row.event_id,
            event_type=row.event_type,
            status=row.status,
            attempts=row.attempts,
            response_code=row.response_code,
            error=row.error,
            delivered_at=row.delivered_at.replace(microsecond=0).isoformat() if row.delivered_at else None,
        )
        for row in rows
    ]
