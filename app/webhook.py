"""Signed webhook delivery.

Security model (the part customers will audit):

* every watch gets its own 32-byte secret, returned once at creation;
* the signature covers ``"{timestamp}.{raw_body}"`` with HMAC-SHA256, sent as
  ``X-KCG-Signature: t=<ts>,v1=<hex>`` — the same shape Stripe uses, so verifying
  it is a five-line function in any language;
* ``X-KCG-Delivery`` makes retries idempotent;
* callback URLs must be https, and private/loopback hosts are refused even if a
  customer asks for them (an SSRF guard, not a policy opinion).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import config
from .redact import redact

TOLERANCE_SECONDS = 300
_BLOCKED_HOSTS = {"localhost", "localhost.localdomain", "metadata.google.internal", "127.0.0.1", "::1"}


class InvalidCallbackURL(ValueError):
    pass


def validate_callback_url(url: str) -> str:
    if not url or not str(url).strip():
        raise InvalidCallbackURL("callback_url이 비어 있습니다.")
    parts = urlsplit(str(url).strip())
    if parts.scheme not in {"http", "https"}:
        raise InvalidCallbackURL("callback_url은 https URL이어야 합니다.")
    if parts.scheme == "http" and not config.allow_http_webhooks():
        raise InvalidCallbackURL(
            "웹훅 수신 주소는 https여야 합니다. 로컬 테스트는 KCG_ALLOW_HTTP_WEBHOOKS=1 로 허용합니다."
        )
    host = (parts.hostname or "").lower()
    if not host:
        raise InvalidCallbackURL("callback_url에 호스트가 없습니다.")
    if host in _BLOCKED_HOSTS:
        raise InvalidCallbackURL("내부/로컬 주소로는 웹훅을 보낼 수 없습니다.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
    ):
        raise InvalidCallbackURL("사설/루프백 IP로는 웹훅을 보낼 수 없습니다.")
    return str(url).strip()


def signature(secret: str, body: bytes, timestamp: int | None = None) -> str:
    ts = int(timestamp if timestamp is not None else time.time())
    mac = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify_signature(
    secret: str,
    header: str,
    body: bytes,
    *,
    tolerance: int = TOLERANCE_SECONDS,
    now: int | None = None,
) -> bool:
    if not header or not secret:
        return False
    timestamp = None
    provided = None
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError:
                return False
        elif key == "v1":
            provided = value
    if timestamp is None or not provided:
        return False
    current = int(now if now is not None else time.time())
    if abs(current - timestamp) > tolerance:
        return False
    expected = hmac.new(
        secret.encode("utf-8"), f"{timestamp}.".encode("utf-8") + body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, provided)


def encode_payload(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


@dataclass
class DeliveryResult:
    ok: bool
    attempts: int
    status_code: int | None = None
    error: str | None = None


class WebhookSender:
    """Delivers one signed event with bounded retries."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, sleeper=None) -> None:
        self._transport = transport
        self._sleeper = sleeper or asyncio.sleep

    async def send(
        self,
        *,
        url: str,
        payload: dict[str, Any],
        secret: str,
        delivery_id: str,
    ) -> DeliveryResult:
        try:
            validate_callback_url(url)
        except InvalidCallbackURL as exc:
            return DeliveryResult(ok=False, attempts=0, error=str(exc))

        body = encode_payload(payload)
        event_type = str(payload.get("type", ""))
        attempts = config.webhook_max_attempts()
        last_error: str | None = None
        last_status: int | None = None

        async with httpx.AsyncClient(
            timeout=config.webhook_timeout(), transport=self._transport, follow_redirects=False
        ) as client:
            for attempt in range(1, attempts + 1):
                headers = {
                    "Content-Type": "application/json; charset=utf-8",
                    "User-Agent": config.USER_AGENT,
                    "X-KCG-Event": event_type,
                    "X-KCG-Delivery": delivery_id,
                    "X-KCG-Signature": signature(secret, body),
                }
                try:
                    response = await client.post(url, content=body, headers=headers)
                except (httpx.TimeoutException, httpx.HTTPError) as exc:
                    last_error = f"전송 실패: {type(exc).__name__}"
                    last_status = None
                else:
                    last_status = response.status_code
                    if 200 <= response.status_code < 300:
                        return DeliveryResult(ok=True, attempts=attempt, status_code=last_status)
                    if response.status_code in {410, 404}:
                        # Endpoint is gone; retrying will not help.
                        return DeliveryResult(
                            ok=False,
                            attempts=attempt,
                            status_code=last_status,
                            error=f"수신 측이 {response.status_code}로 거부했습니다.",
                        )
                    last_error = f"수신 측 응답 {response.status_code}"
                if attempt < attempts:
                    await self._sleeper(min(2.0, 0.25 * (2 ** (attempt - 1))))
        return DeliveryResult(
            ok=False, attempts=attempts, status_code=last_status, error=redact(last_error or "전송 실패")
        )
