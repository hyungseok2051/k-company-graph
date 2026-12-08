"""Health, pricing and OpenAPI contract."""

from __future__ import annotations

import pytest

from app import config


def test_health_is_public_and_reports_source_readiness(client, monkeypatch):
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "dummy-key-value-for-test")
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "K-Company Graph"
    assert body["sources"]["nts"] is True
    assert body["sources"]["opendart"] is False
    assert "dummy-key-value-for-test" not in response.text


def test_plans_carry_krw_and_usd_prices(client):
    response = client.get("/v1/plans")
    assert response.status_code == 200
    plans = {plan["id"]: plan for plan in response.json()}
    assert (plans["starter"]["price_krw"], plans["starter"]["price_usd"]) == (99_000, 75)
    assert (plans["pro"]["price_krw"], plans["pro"]["price_usd"]) == (299_000, 225)
    assert (plans["business"]["price_krw"], plans["business"]["price_usd"]) == (499_000, 375)
    assert plans["free"]["price_krw"] == 0


def test_plans_gate_features_by_tier(client):
    plans = {plan["id"]: plan for plan in client.get("/v1/plans").json()}
    assert plans["free"]["webhooks"] is True and plans["free"]["disclosures"] is False
    assert plans["starter"]["disclosures"] is True
    assert plans["pro"]["bypass_cache"] is True
    assert plans["business"]["bulk_lookup"] is True
    assert plans["free"]["max_watches"] == 1


def test_sources_endpoint_lists_official_datasets_without_keys(client):
    response = client.get("/v1/sources")
    assert response.status_code == 200
    body = response.json()
    ids = {source["id"] for source in body["sources"]}
    assert ids == {"nts", "fsc", "opendart", "g2b"}
    assert all(source["configured"] is False for source in body["sources"])
    assert "OpenDART" in body["attribution"]


def test_root_lists_entrypoints(client):
    body = client.get("/").json()
    assert body["docs"] == "/docs"
    assert body["service"] == "K-Company Graph"


def test_openapi_document_is_valid(client):
    openapi_spec_validator = pytest.importorskip("openapi_spec_validator")
    spec = client.get("/openapi.json").json()
    validate = getattr(openapi_spec_validator, "validate_spec", None) or getattr(
        openapi_spec_validator, "validate", None
    )
    validate(spec)  # raises on an invalid document
    assert spec["info"]["title"] == "K-Company Graph"
    paths = spec["paths"]
    assert "/v1/companies/{biz_no}" in paths
    assert "/v1/watches" in paths
    assert "/v1/admin/keys" in paths


def test_openapi_does_not_document_secret_parameters(client):
    spec = client.get("/openapi.json").json()
    dumped = str(spec).lower()
    assert "crtfc_key" not in dumped
    assert "servicekey" not in dumped
    # The API-key header is documented, its value never is.
    assert "x-api-key" in dumped


def test_usage_requires_key_and_reports_quota(client, auth):
    assert client.get("/v1/usage").status_code == 401
    response = client.get("/v1/usage", headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["plan"] == "starter"
    from app.plans import get_plan

    assert body["quota_limit"] == get_plan("starter").monthly_quota
    assert body["quota_used"] >= 1
    assert body["watches_limit"] == 20
