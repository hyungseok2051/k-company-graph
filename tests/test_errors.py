"""HTTP error contract: stable codes, request ids, and no internals."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.helpers import BIZ_NO


def test_unknown_path_returns_error_envelope(client):
    response = client.get("/v1/nope")
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "not_found"
    assert body["request_id"].startswith("req_")


def test_method_not_allowed_shape(client, auth):
    response = client.delete(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_validation_error_lists_fields(client, auth):
    response = client.post("/v1/watches", json={"biz_no": BIZ_NO}, headers=auth)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert any("callback_url" in ".".join(str(part) for part in detail["loc"]) for detail in error["details"])


def test_unknown_event_type_is_rejected(client, auth):
    response = client.post(
        "/v1/watches",
        json={"biz_no": BIZ_NO, "callback_url": "https://hooks.example.com/x", "events": ["company.exploded"]},
        headers=auth,
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_invalid_json_body(client, auth):
    response = client.post(
        "/v1/watches",
        content=b"{not json",
        headers={**auth, "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_biz_no_error_has_actionable_code(client, auth, upstream_keys):
    response = client.get("/v1/companies/000-00-00000", headers=auth)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_biz_no_prefix"


def test_bulk_limit_is_validated(client, auth):
    response = client.post(
        "/v1/companies/bulk", json={"biz_nos": [BIZ_NO] * 21}, headers=auth
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_internal_error_is_wrapped(app, auth, upstream_keys, monkeypatch):
    from app import merge

    async def explode(**kwargs):
        raise RuntimeError("kaboom with secret /etc/passwd")

    monkeypatch.setattr(merge, "build_bundle", explode)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "internal_error"
    assert "kaboom" not in response.text
    assert "/etc/passwd" not in response.text
    assert body["request_id"].startswith("req_")


def test_security_headers_are_set(client):
    response = client.get("/health")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
