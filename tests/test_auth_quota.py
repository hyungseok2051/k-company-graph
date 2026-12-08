"""API-key authentication, plan gating, quota and admin protection."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app import db
from tests.helpers import BIZ_NO


def test_missing_key_is_401(client):
    response = client.get(f"/v1/companies/{BIZ_NO}")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_api_key"


def test_unknown_key_is_401(client):
    response = client.get(f"/v1/companies/{BIZ_NO}", headers={"X-API-Key": "kcg_live_deadbeef"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_revoked_key_is_403(client, make_key, admin_headers):
    key, key_id = make_key("starter")
    response = client.post(f"/v1/admin/keys/{key_id}/revoke", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["active"] is False
    blocked = client.get(f"/v1/companies/{BIZ_NO}", headers={"X-API-Key": key})
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "api_key_revoked"


def test_exhausted_quota_is_429(client, make_key):
    key, key_id = make_key("free")
    with db.session_scope() as session:
        row = session.get(db.ApiKey, key_id)
        row.quota_period = datetime.now(timezone.utc).strftime("%Y-%m")
        row.quota_used = 1000
    response = client.get(f"/v1/companies/{BIZ_NO}", headers={"X-API-Key": key})
    assert response.status_code == 429
    error = response.json()["error"]
    assert error["code"] == "quota_exceeded"
    assert error["limit"] == 1000
    assert error["upgrade_url"].startswith("https://")


def test_per_minute_rate_limit_is_enforced(client, make_key):
    key, key_id = make_key("free")
    minute = int(datetime.now(timezone.utc).timestamp() // 60)
    with db.session_scope() as session:
        row = session.get(db.ApiKey, key_id)
        row.minute_window = minute
        row.minute_count = 30  # free plan allows 30/min
    response = client.get("/v1/usage", headers={"X-API-Key": key})
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "rate_limited"
    assert response.headers["Retry-After"]


def test_usage_headers_are_returned(client, auth, upstream_keys, dart_map):
    response = client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert response.status_code == 200
    assert response.headers["X-Plan"] == "starter"
    assert int(response.headers["X-Quota-Limit"]) == 25_000
    assert int(response.headers["X-Quota-Remaining"]) < 25_000
    assert response.headers["X-RateLimit-Limit"] == "120"


def test_free_plan_cannot_read_disclosures(client, make_key, upstream_keys):
    key, _ = make_key("free")
    response = client.get(f"/v1/companies/{BIZ_NO}/disclosures", headers={"X-API-Key": key})
    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] == "plan_upgrade_required"
    assert error["required_plan"] == "starter"
    assert error["price_krw"] == 99_000
    assert error["price_usd"] == 75


def test_starter_cannot_bypass_cache(client, auth, upstream_keys):
    response = client.get(f"/v1/companies/{BIZ_NO}", params={"refresh": "true"}, headers=auth)
    assert response.status_code == 403
    assert response.json()["error"]["required_plan"] == "pro"


def test_admin_requires_configured_token(client):
    response = client.post("/v1/admin/keys", json={"label": "x", "plan": "starter"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "admin_disabled"


def test_admin_rejects_wrong_token(client, monkeypatch):
    monkeypatch.setenv("KCG_ADMIN_TOKEN", "correct-token")
    response = client.post(
        "/v1/admin/keys",
        json={"label": "x", "plan": "starter"},
        headers={"X-Admin-Token": "wrong-token"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_admin_token"


def test_admin_can_create_key_and_it_works(client, admin_headers, upstream_keys, dart_map):
    created = client.post(
        "/v1/admin/keys", json={"label": "acme", "plan": "pro"}, headers=admin_headers
    )
    assert created.status_code == 201
    body = created.json()
    assert body["api_key"].startswith("kcg_live_")
    assert body["plan"] == "pro"

    response = client.get(f"/v1/companies/{BIZ_NO}", headers={"X-API-Key": body["api_key"]})
    assert response.status_code == 200
    assert response.headers["X-Plan"] == "pro"

    listed = client.get("/v1/admin/keys", headers=admin_headers).json()
    assert any(item["id"] == body["id"] for item in listed)
    assert all("api_key" not in item for item in listed)


def test_admin_rejects_unknown_plan(client, admin_headers):
    response = client.post(
        "/v1/admin/keys", json={"label": "x", "plan": "enterprise"}, headers=admin_headers
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_plan"


def test_keys_are_stored_hashed_only(client, make_key):
    key, key_id = make_key("starter")
    with db.session_scope() as session:
        row = session.get(db.ApiKey, key_id)
        assert row.key_hash != key
        assert key not in (row.key_hash, row.prefix)
        assert len(row.key_hash) == 64
        assert row.prefix.startswith("kcg_live_")
    with db.session_scope() as session:
        everything = session.scalars(select(db.ApiKey)).all()
        assert all(key not in (item.key_hash + item.prefix) for item in everything)


def test_admin_can_reset_quota(client, make_key, admin_headers):
    key, key_id = make_key("free")
    with db.session_scope() as session:
        row = session.get(db.ApiKey, key_id)
        row.quota_used = 999
        row.quota_period = datetime.now(timezone.utc).strftime("%Y-%m")
    response = client.post(f"/v1/admin/keys/{key_id}/reset-quota", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["quota_used"] == 0
