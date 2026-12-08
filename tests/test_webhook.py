"""Webhook signing, verification and delivery semantics."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app import config, webhook
from app.webhook import (
    DeliveryResult,
    InvalidCallbackURL,
    WebhookSender,
    encode_payload,
    signature,
    validate_callback_url,
    verify_signature,
)

SECRET = "whsec_test_0123456789abcdef"


def test_signature_roundtrip():
    body = '{"hello":"세계"}'.encode()
    header = signature(SECRET, body, timestamp=1_700_000_000)
    assert header.startswith("t=1700000000,v1=")
    assert verify_signature(SECRET, header, body, now=1_700_000_000)


def test_signature_rejects_tampered_body():
    body = b'{"amount":1000}'
    header = signature(SECRET, body, timestamp=1_700_000_000)
    assert not verify_signature(SECRET, header, b'{"amount":2000}', now=1_700_000_000)


def test_signature_rejects_other_secret_and_malformed_header():
    body = b"{}"
    header = signature(SECRET, body, timestamp=1_700_000_000)
    assert not verify_signature("other-secret", header, body, now=1_700_000_000)
    assert not verify_signature(SECRET, "garbage", body, now=1_700_000_000)
    assert not verify_signature(SECRET, "", body, now=1_700_000_000)


def test_signature_rejects_stale_timestamp():
    body = b"{}"
    old = signature(SECRET, body, timestamp=1_700_000_000)
    assert not verify_signature(SECRET, old, body, now=1_700_000_000 + 301)
    assert verify_signature(SECRET, old, body, now=1_700_000_000 + 299)


def test_payload_encoding_is_stable():
    one = {"b": 1, "a": "값"}
    two = {"a": "값", "b": 1}
    assert encode_payload(one) == encode_payload(two)
    assert encode_payload(one) == '{"a":"값","b":1}'.encode()


@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.example.com/kcg",
        "https://sub.example.co.kr:8443/path?x=1",
    ],
)
def test_accepts_public_https(url):
    assert validate_callback_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "ftp://example.com/x",
        "https://localhost/kcg",
        "https://127.0.0.1/kcg",
        "https://10.0.0.5/kcg",
        "https://192.168.0.10/kcg",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/kcg",
    ],
)
def test_rejects_unsafe_callback_urls(url):
    with pytest.raises(InvalidCallbackURL):
        validate_callback_url(url)


def test_http_allowed_only_when_explicitly_enabled(monkeypatch):
    with pytest.raises(InvalidCallbackURL):
        validate_callback_url("http://hooks.example.com/x")
    monkeypatch.setenv("KCG_ALLOW_HTTP_WEBHOOKS", "1")
    assert validate_callback_url("http://hooks.example.com/x") == "http://hooks.example.com/x"


def _sender(handler) -> WebhookSender:
    async def _no_sleep(_seconds):
        return None

    return WebhookSender(transport=httpx.MockTransport(handler), sleeper=_no_sleep)


def test_sender_returns_success_on_first_attempt():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        assert request.headers["X-KCG-Signature"].startswith("t=")
        return httpx.Response(202)

    sender = _sender(handler)
    result = asyncio.run(
        sender.send(
            url="https://hooks.example.com/x",
            payload={"type": "company.status_changed"},
            secret=SECRET,
            delivery_id="dlv_test",
        )
    )
    assert result == DeliveryResult(ok=True, attempts=1, status_code=202)
    assert len(calls) == 1


def test_sender_retries_then_gives_up():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    sender = _sender(handler)
    result = asyncio.run(
        sender.send(
            url="https://hooks.example.com/x",
            payload={"type": "contract.new"},
            secret=SECRET,
            delivery_id="dlv_test",
        )
    )
    assert result.ok is False
    assert result.attempts == config.webhook_max_attempts()
    assert result.status_code == 500


def test_sender_stops_on_410():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(410)

    sender = _sender(handler)
    result = asyncio.run(
        sender.send(
            url="https://hooks.example.com/x",
            payload={"type": "contract.new"},
            secret=SECRET,
            delivery_id="dlv_test",
        )
    )
    assert result.ok is False and result.attempts == 1
    assert "410" in (result.error or "")


def test_sender_reports_timeout_attempts():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("boom")

    sender = _sender(handler)
    result = asyncio.run(
        sender.send(
            url="https://hooks.example.com/x",
            payload={"type": "contract.new"},
            secret=SECRET,
            delivery_id="dlv_test",
        )
    )
    assert result.ok is False
    assert result.attempts == config.webhook_max_attempts()
    assert "전송 실패" in (result.error or "")


def test_sender_refuses_private_url_without_calling_out():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("must not be called")

    sender = _sender(handler)
    result = asyncio.run(
        sender.send(
            url="https://127.0.0.1/x",
            payload={"type": "contract.new"},
            secret=SECRET,
            delivery_id="dlv_test",
        )
    )
    assert result.ok is False and result.attempts == 0
