"""Watch lifecycle and the change-detection run.

A check is one pass: re-read the company from the official sources, diff it
against the stored snapshot, store the events that are genuinely new, and sign
and deliver them. Everything a check touches is persisted, so a failed delivery
is visible in ``GET /v1/watches/{id}`` instead of vanishing into a log line.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import config, db, merge
from .diff import ChangeEvent, detect_changes, merge_snapshots
from .http import UpstreamClient
from .plans import Plan
from .redact import redact
from .schemas import ALL_EVENT_TYPES, CheckResult, DeliveryOut, EventOut
from .sources.base import now_iso
from .webhook import WebhookSender, validate_callback_url


class WatchLimitReached(Exception):
    def __init__(self, plan: Plan, used: int) -> None:
        super().__init__("watch_limit")
        self.plan = plan
        self.used = used


@dataclass
class CheckOutcome:
    result: CheckResult
    watch: db.Watch


def create_watch(
    session: Session,
    *,
    api_key_id: str,
    plan: Plan,
    biz_no: str,
    callback_url: str,
    events: list[str] | None,
) -> tuple[db.Watch, str]:
    try:
        validated_url = validate_callback_url(callback_url)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc

    used = session.scalar(
        select(func.count()).select_from(db.Watch).where(db.Watch.api_key_id == api_key_id)
    ) or 0
    if used >= plan.max_watches:
        raise WatchLimitReached(plan, int(used))

    secret = secrets.token_urlsafe(32)
    watch = db.Watch(
        api_key_id=api_key_id,
        biz_no=biz_no,
        callback_url=validated_url,
        events=list(events or ALL_EVENT_TYPES),
        secret=secret,
        active=True,
        snapshot={},
    )
    session.add(watch)
    session.flush()
    return watch, secret


async def baseline(
    session: Session,
    watch: db.Watch,
    *,
    plan: Plan,
    client: UpstreamClient,
) -> None:
    """Store the first snapshot so the watch announces only later changes."""
    try:
        bundle = await merge.build_bundle(
            session=session, client=client, biz_no=watch.biz_no, plan=plan, refresh=False
        )
    except (merge.CompanyNotFound, merge.SourcesUnconfigured) as exc:
        watch.last_error = redact(
            "기준 스냅샷을 만들지 못했습니다: "
            + ("사업자 정보를 찾을 수 없습니다." if isinstance(exc, merge.CompanyNotFound) else "소스 API 키가 설정되지 않았습니다.")
        )
        return
    assert bundle.profile is not None
    watch.snapshot = merge.snapshot_from_profile(bundle.profile)
    watch.last_checked_at = datetime.now(timezone.utc)
    watch.last_error = None


def _event_payload(watch: db.Watch, event: ChangeEvent, company_name: str) -> dict[str, Any]:
    payload = event.as_payload(watch_id=watch.id, biz_no=watch.biz_no, company_name=company_name)
    payload.update(
        {
            "api_version": config.API_VERSION,
            "created_at": now_iso(),
            "attribution": config.ATTRIBUTION,
            "livemode": not config.demo_mode(),
        }
    )
    return payload


async def run_check(
    session: Session,
    watch: db.Watch,
    *,
    plan: Plan,
    client: UpstreamClient,
    sender: WebhookSender,
    refresh: bool = True,
) -> CheckOutcome:
    checked_at = now_iso()
    try:
        bundle = await merge.build_bundle(
            session=session, client=client, biz_no=watch.biz_no, plan=plan, refresh=refresh
        )
    except (merge.CompanyNotFound, merge.SourcesUnconfigured) as exc:
        watch.last_error = redact(
            "조회 실패: "
            + ("사업자 정보를 찾을 수 없습니다." if isinstance(exc, merge.CompanyNotFound) else "소스 API 키가 설정되지 않았습니다.")
        )
        watch.last_checked_at = datetime.now(timezone.utc)
        watch.consecutive_failures = (watch.consecutive_failures or 0) + 1
        session.flush()
        sources = getattr(exc, "sources", [])
        return CheckOutcome(
            result=CheckResult(
                watch_id=watch.id,
                checked_at=checked_at,
                events=[],
                deliveries=[],
                sources=[s.status_payload() for s in sources],
                snapshot=watch.snapshot or {},
            ),
            watch=watch,
        )

    assert bundle.profile is not None
    profile = bundle.profile
    current = merge.snapshot_from_profile(profile)
    candidates = detect_changes(watch.snapshot or {}, current, enabled=watch.events or ALL_EVENT_TYPES)

    events: list[db.Event] = []
    deliveries: list[db.Delivery] = []
    company_name = profile.name or ""

    for candidate in candidates:
        exists = session.scalar(
            select(db.Event).where(
                db.Event.watch_id == watch.id, db.Event.fingerprint == candidate.fingerprint
            )
        )
        if exists is not None:
            continue
        event = db.Event(
            watch_id=watch.id,
            type=candidate.type,
            fingerprint=candidate.fingerprint,
            payload=candidate.data,
        )
        try:
            with session.begin_nested():  # a concurrent run may have inserted it
                session.add(event)
                session.flush()
        except IntegrityError:
            continue
        events.append(event)

        payload = _event_payload(watch, candidate, company_name)
        payload["id"] = event.id
        delivery = db.Delivery(
            watch_id=watch.id,
            event_id=event.id,
            event_type=event.type,
            status="pending",
            payload=payload,
        )
        session.add(delivery)
        session.flush()
        outcome = await sender.send(
            url=watch.callback_url,
            payload=payload,
            secret=watch.secret,
            delivery_id=delivery.id,
        )
        delivery.attempts = outcome.attempts
        delivery.response_code = outcome.status_code
        delivery.error = redact(outcome.error) if outcome.error else None
        delivery.status = "delivered" if outcome.ok else "failed"
        delivery.delivered_at = datetime.now(timezone.utc) if outcome.ok else None
        deliveries.append(delivery)

    watch.snapshot = merge_snapshots(watch.snapshot or {}, current)
    watch.last_checked_at = datetime.now(timezone.utc)
    watch.consecutive_failures = 0
    watch.last_error = None if not deliveries or all(d.status == "delivered" for d in deliveries) else watch.last_error
    session.flush()

    return CheckOutcome(
        result=CheckResult(
            watch_id=watch.id,
            checked_at=checked_at,
            events=[_event_out(e) for e in events],
            deliveries=[_delivery_out(d) for d in deliveries],
            sources=[r.status_payload() for r in bundle.sources],
            snapshot=watch.snapshot or {},
        ),
        watch=watch,
    )


async def send_test_event(
    watch: db.Watch, *, sender: WebhookSender
) -> tuple[dict[str, Any], DeliveryOut]:
    event = ChangeEvent(
        type="company.status_changed",
        fingerprint=f"test:{now_iso()}",
        data={"test": True, "field": "영업상태", "from": "계속사업자", "to": "폐업", "checked_at": now_iso()},
    )
    payload = _event_payload(watch, event, "")
    payload.update({"id": db.new_id("evt"), "test": True})
    delivery = db.Delivery(
        id=db.new_id("dlv"),
        watch_id=watch.id,
        event_id=payload["id"],
        event_type=event.type,
        status="pending",
        payload=payload,
    )
    outcome = await sender.send(
        url=watch.callback_url, payload=payload, secret=watch.secret, delivery_id=delivery.id
    )
    delivery.attempts = outcome.attempts
    delivery.response_code = outcome.status_code
    delivery.error = redact(outcome.error) if outcome.error else None
    delivery.status = "delivered" if outcome.ok else "failed"
    delivery.delivered_at = datetime.now(timezone.utc) if outcome.ok else None
    return payload, _delivery_out(delivery)


def watch_to_dict(watch: db.Watch, session: Session) -> dict[str, Any]:
    stats = session.execute(
        select(db.Delivery.status, func.count())
        .where(db.Delivery.watch_id == watch.id)
        .group_by(db.Delivery.status)
    ).all()
    return {
        "id": watch.id,
        "biz_no": watch.biz_no,
        "biz_no_formatted": f"{watch.biz_no[:3]}-{watch.biz_no[3:5]}-{watch.biz_no[5:]}",
        "callback_url": watch.callback_url,
        "events": list(watch.events or []),
        "active": watch.active,
        "created_at": _iso(watch.created_at),
        "last_checked_at": _iso(watch.last_checked_at),
        "last_error": redact(watch.last_error) if watch.last_error else None,
        "consecutive_failures": watch.consecutive_failures or 0,
        "snapshot": {
            "status": (watch.snapshot or {}).get("status"),
            "tax_type": (watch.snapshot or {}).get("tax_type"),
            "name": (watch.snapshot or {}).get("name"),
            "disclosure_ids": len((watch.snapshot or {}).get("disclosure_ids") or []),
            "contract_ids": len((watch.snapshot or {}).get("contract_ids") or []),
            "captured_at": (watch.snapshot or {}).get("captured_at"),
        },
        "delivery_stats": {status: count for status, count in stats},
    }


def _event_out(event: db.Event) -> EventOut:
    return EventOut(id=event.id, type=event.type, created_at=_iso(event.created_at), data=event.payload or {})


def _delivery_out(delivery: db.Delivery) -> DeliveryOut:
    return DeliveryOut(
        id=delivery.id,
        event_id=delivery.event_id,
        event_type=delivery.event_type,
        status=delivery.status,
        attempts=delivery.attempts,
        response_code=delivery.response_code,
        error=delivery.error,
        delivered_at=_iso(delivery.delivered_at),
    )


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat() if value else None
