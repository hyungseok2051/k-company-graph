"""API keys, plan quotas and admin access.

Keys are random 32-byte tokens; only a SHA-256 hash is stored, so a database
copy never yields a working key. Quota is counted per calendar month per key,
plus a per-minute rate limit so one caller cannot drain a month in a minute.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Depends, Header, HTTPException, Request, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from . import config, db
from .plans import Plan, get_plan

KEY_PREFIX = "kcg_live_"


def generate_api_key() -> tuple[str, str, str]:
    """Return ``(full_key, sha256_hash, display_prefix)``. The key is shown once."""
    full = KEY_PREFIX + secrets.token_hex(20)
    return full, hash_key(full), full[: len(KEY_PREFIX) + 8]


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def create_api_key(
    session: Session,
    label: str = "",
    plan: str = "free",
    provided: str | None = None,
) -> tuple[db.ApiKey, str]:
    """Create a key row. ``provided`` registers a customer-supplied key value
    (for example a Polar.sh license key) instead of generating a random one;
    only its hash is stored, exactly like a generated key."""
    if provided:
        full = provided.strip()
        digest = hash_key(full)
        prefix = full[:12]
    else:
        full, digest, prefix = generate_api_key()
    row = db.ApiKey(key_hash=digest, prefix=prefix, label=label[:120], plan=plan, active=True)
    session.add(row)
    session.flush()
    return row, full


def find_key(session: Session, presented: str) -> db.ApiKey | None:
    digest = hash_key(presented)
    return session.scalar(select(db.ApiKey).where(db.ApiKey.key_hash == digest))


@dataclass
class KeyContext:
    api_key: db.ApiKey
    plan: Plan

    @property
    def plan_id(self) -> str:
        return self.plan.id

    def require(self, feature: str) -> None:
        """403 with an upgrade hint when the plan lacks *feature*."""
        allowed = {
            "disclosures": self.plan.disclosures,
            "contracts": self.plan.contracts,
            "webhooks": self.plan.webhooks,
            "bypass_cache": self.plan.bypass_cache,
            "bulk_lookup": self.plan.bulk_lookup,
        }.get(feature, True)
        if not allowed:
            raise HTTPException(status_code=403, detail=_upgrade_body(feature))


def _upgrade_body(feature: str) -> dict:
    from .plans import upgrade_hint

    return upgrade_hint(feature)


def _month_bounds(now: datetime) -> tuple[str, datetime]:
    period = now.strftime("%Y-%m")
    if now.month == 12:
        reset = datetime(now.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        reset = datetime(now.year, now.month + 1, 1, tzinfo=timezone.utc)
    return period, reset


def _unauthorized(message: str, code: str) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail={
            "code": code,
            "message": message,
            "hint": "X-API-Key 헤더에 발급받은 키를 넣으세요. 키 발급: /v1/plans 안내 참고.",
        },
        headers={"WWW-Authenticate": "ApiKey"},
    )


async def require_api_key(
    request: Request,
    response: Response,
    session: Session = Depends(db.get_db),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> KeyContext:
    """Authenticate, rate-limit and metering for one billable request."""
    if not x_api_key:
        raise _unauthorized("API 키가 없습니다.", "missing_api_key")
    row = find_key(session, x_api_key.strip())
    if row is None:
        raise _unauthorized("등록되지 않은 API 키입니다.", "invalid_api_key")
    if not row.active:
        raise HTTPException(
            status_code=403,
            detail={"code": "api_key_revoked", "message": "폐기된 API 키입니다."},
        )
    ctx = KeyContext(api_key=row, plan=get_plan(row.plan))

    now = datetime.now(timezone.utc)
    period, reset_at = _month_bounds(now)

    # Per-minute rate limit (fixed window).
    minute = int(now.timestamp() // 60)
    if row.minute_window != minute:
        row.minute_window = minute
        row.minute_count = 0
    row.minute_count += 1
    if row.minute_count > ctx.plan.requests_per_minute:
        retry_after = 60 - int(now.timestamp() % 60)
        raise HTTPException(
            status_code=429,
            detail={
                "code": "rate_limited",
                "message": f"분당 {ctx.plan.requests_per_minute}회 한도를 넘었습니다.",
                "retry_after_seconds": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )

    # Monthly quota.
    if row.quota_period != period:
        row.quota_period = period
        row.quota_used = 0
    if row.quota_used >= ctx.plan.monthly_quota:
        raise _quota_exceeded(ctx, row.quota_used)
    row.quota_used += 1
    session.execute(update(db.ApiKey).where(db.ApiKey.id == row.id).values(
        quota_period=row.quota_period,
        quota_used=row.quota_used,
        minute_window=row.minute_window,
        minute_count=row.minute_count,
    ))

    _set_usage_headers(response, ctx, row, reset_at)
    request.state.api_key_id = row.id
    request.state.plan_id = ctx.plan_id
    return ctx


def _set_usage_headers(
    response: Response, ctx: KeyContext, row: db.ApiKey, reset_at: datetime
) -> None:
    remaining = max(0, ctx.plan.monthly_quota - row.quota_used)
    response.headers["X-Quota-Limit"] = str(ctx.plan.monthly_quota)
    response.headers["X-Quota-Remaining"] = str(remaining)
    response.headers["X-Quota-Resets-At"] = reset_at.date().isoformat()
    response.headers["X-RateLimit-Limit"] = str(ctx.plan.requests_per_minute)
    response.headers["X-RateLimit-Remaining"] = str(
        max(0, ctx.plan.requests_per_minute - row.minute_count)
    )
    response.headers["X-Plan"] = ctx.plan_id


def _quota_exceeded(ctx: KeyContext, used: int, now: datetime | None = None) -> HTTPException:
    now = now or datetime.now(timezone.utc)
    period, reset_at = _month_bounds(now)
    return HTTPException(
        status_code=429,
        detail={
            "code": "quota_exceeded",
            "message": f"{ctx.plan.name} 플랜의 월 {ctx.plan.monthly_quota:,}회 한도를 모두 사용했습니다.",
            "used": used,
            "limit": ctx.plan.monthly_quota,
            "period": period,
            "resets_at": reset_at.isoformat(),
            "upgrade_url": "https://kcompanygraph.example/pricing",
        },
        headers={"Retry-After": str(int((reset_at - now).total_seconds()))},
    )


def consume(session: Session, ctx: KeyContext, cost: int = 1) -> None:
    """Charge extra quota units inside a handler (bulk lookups, watch checks)."""
    if cost <= 0:
        return
    row = ctx.api_key
    if row.quota_used + cost > ctx.plan.monthly_quota:
        raise _quota_exceeded(ctx, row.quota_used)
    row.quota_used += cost
    session.execute(
        update(db.ApiKey)
        .where(db.ApiKey.id == row.id)
        .values(quota_used=row.quota_used)
    )


async def require_admin(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    expected = config.admin_token()
    if not expected:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "admin_disabled",
                "message": "KCG_ADMIN_TOKEN이 설정되지 않아 관리자 기능이 잠겨 있습니다.",
            },
        )
    if not x_admin_token or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_admin_token", "message": "관리자 토큰이 올바르지 않습니다."},
        )


def quota_period_after(days: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m")
