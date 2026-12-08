"""Watchlist lifecycle, change detection and signed webhook delivery."""

from __future__ import annotations

import json

import pytest

from app import db, webhook
from tests.helpers import BIZ_NO

CALLBACK = "https://hooks.example.com/kcg"


def _create_watch(client, headers, *, biz_no: str = BIZ_NO, events=None, url: str = CALLBACK):
    payload: dict = {"biz_no": biz_no, "callback_url": url}
    if events is not None:
        payload["events"] = events
    return client.post("/v1/watches", json=payload, headers=headers)


def _new_watch(client, headers, **kwargs) -> dict:
    response = _create_watch(client, headers, **kwargs)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_watch_stores_baseline_and_returns_secret_once(client, auth, upstream_keys, dart_map):
    response = _create_watch(client, auth)
    assert response.status_code == 201
    body = response.json()
    assert body["secret"] and len(body["secret"]) > 30
    assert body["biz_no"] == BIZ_NO
    assert set(body["events"]) == set(
        [
            "company.status_changed",
            "company.tax_type_changed",
            "company.name_changed",
            "company.address_changed",
            "disclosure.new",
            "contract.new",
        ]
    )
    # Baseline: status captured, one disclosure and one contract remembered.
    assert body["snapshot"]["status"] == "계속사업자"
    assert body["snapshot"]["disclosure_ids"] == 1
    assert body["snapshot"]["contract_ids"] == 1
    assert body["last_error"] is None

    detail = client.get(f"/v1/watches/{body['id']}", headers=auth).json()
    assert "secret" not in detail  # only the creation response shows it


def test_status_change_triggers_signed_webhook(client, auth, upstream_keys, dart_map, world):
    created = _new_watch(client, auth)
    watch_id, secret = created["id"], created["secret"]

    world.nts_status = "폐업"
    world.nts_status_code = "03"

    result = client.post(f"/v1/watches/{watch_id}/check", headers=auth)
    assert result.status_code == 200
    body = result.json()

    assert [event["type"] for event in body["events"]] == ["company.status_changed"]
    assert body["events"][0]["data"]["from"] == "계속사업자"
    assert body["events"][0]["data"]["to"] == "폐업"
    assert body["deliveries"][0]["status"] == "delivered"
    assert body["deliveries"][0]["response_code"] == 200

    request = world.webhook_requests[-1]
    assert request.headers["X-KCG-Event"] == "company.status_changed"
    assert request.headers["X-KCG-Delivery"].startswith("dlv_")
    assert webhook.verify_signature(secret, request.headers["X-KCG-Signature"], request.content)
    payload = json.loads(request.content)
    assert payload["watch"]["id"] == watch_id
    assert payload["company"]["biz_no"] == BIZ_NO
    assert payload["data"]["to"] == "폐업"
    assert "OpenDART" in payload["attribution"]
    assert payload["livemode"] is True  # live mode, not demo fixtures


def test_repeated_check_does_not_re_announce(client, auth, upstream_keys, dart_map, world):
    created = _new_watch(client, auth)
    watch_id = created["id"]
    world.tax_type = "부가가치세 간이과세자"

    first = client.post(f"/v1/watches/{watch_id}/check", headers=auth).json()
    assert [e["type"] for e in first["events"]] == ["company.tax_type_changed"]
    second = client.post(f"/v1/watches/{watch_id}/check", headers=auth).json()
    assert second["events"] == []
    assert second["deliveries"] == []
    assert len(world.webhook_requests) == 1


def test_new_disclosure_and_contract_are_detected(client, auth, upstream_keys, dart_map, world):
    created = _new_watch(client, auth)
    watch_id = created["id"]

    world.disclosures.insert(
        0,
        {
            "corp_cls": "E",
            "corp_name": "(주)한빛테크",
            "corp_code": "00123456",
            "stock_code": "",
            "report_nm": "주요사항보고서(유상증자결정)",
            "rcept_no": "20261208000999",
            "flr_nm": "(주)한빛테크",
            "rcept_dt": "20261208",
            "rm": "",
        },
    )
    world.contracts.append(
        {
            "cntrctNo": "R26TA01999999",
            "untyCntrctNo": "R26TA0199999901",
            "cntrctNm": "데이터 표준화 용역",
            "bsnsDivNm": "용역",
            "cntrctCnclsMthdNm": "수의계약",
            "cntrctCnclsDate": "2026-12-07",
            "cntrctAmt": 32000000,
            "dminsttNm": "행정안전부",
            "rprsntCorpBizrno": "123-45-67891",
        }
    )

    body = client.post(f"/v1/watches/{watch_id}/check", headers=auth).json()
    types = [event["type"] for event in body["events"]]
    assert "disclosure.new" in types
    assert "contract.new" in types
    disclosure_event = next(e for e in body["events"] if e["type"] == "disclosure.new")
    assert disclosure_event["data"]["rcept_no"] == "20261208000999"
    assert disclosure_event["data"]["url"].endswith("20261208000999")
    assert len(body["deliveries"]) == 2
    assert all(d["status"] == "delivered" for d in body["deliveries"])


def test_failed_delivery_is_recorded_with_retries(client, auth, upstream_keys, dart_map, world):
    created = _new_watch(client, auth)
    watch_id = created["id"]
    world.webhook_statuses = [500, 500, 500]
    world.nts_status = "휴업"
    world.nts_status_code = "02"

    body = client.post(f"/v1/watches/{watch_id}/check", headers=auth).json()
    delivery = body["deliveries"][0]
    assert delivery["status"] == "failed"
    assert delivery["attempts"] == 3
    assert delivery["response_code"] == 500

    history = client.get(f"/v1/watches/{watch_id}/deliveries", headers=auth).json()
    assert history[0]["status"] == "failed"

    events = client.get(f"/v1/watches/{watch_id}/events", headers=auth).json()
    assert events[0]["type"] == "company.status_changed"


def test_delivery_retry_succeeds_after_transient_failure(client, auth, upstream_keys, dart_map, world):
    created = _new_watch(client, auth)
    watch_id = created["id"]
    world.webhook_statuses = [502, 200]
    world.nts_status = "휴업"
    world.nts_status_code = "02"

    body = client.post(f"/v1/watches/{watch_id}/check", headers=auth).json()
    delivery = body["deliveries"][0]
    assert delivery["status"] == "delivered"
    assert delivery["attempts"] == 2


def test_test_event_endpoint(client, auth, upstream_keys, dart_map, world):
    created = _new_watch(client, auth)
    watch_id = created["id"]
    response = client.post(f"/v1/watches/{watch_id}/test", headers=auth)
    assert response.status_code == 200
    assert response.json()["status"] == "delivered"
    payload = json.loads(world.webhook_requests[-1].content)
    assert payload["test"] is True
    assert payload["type"] == "company.status_changed"


def test_event_filter_is_respected(client, auth, upstream_keys, dart_map, world):
    created = _new_watch(client, auth, events=["company.status_changed"])
    watch_id = created["id"]
    world.tax_type = "부가가치세 면세사업자"
    body = client.post(f"/v1/watches/{watch_id}/check", headers=auth).json()
    assert body["events"] == []

    world.address = None
    world.nts_status = "폐업"
    world.nts_status_code = "03"
    body = client.post(f"/v1/watches/{watch_id}/check", headers=auth).json()
    assert [e["type"] for e in body["events"]] == ["company.status_changed"]


def test_free_plan_watch_limit(client, make_key, upstream_keys, dart_map):
    key, _ = make_key("free")
    headers = {"X-API-Key": key}
    assert _create_watch(client, headers).status_code == 201
    second = _create_watch(client, headers)
    assert second.status_code == 403
    error = second.json()["error"]
    assert error["code"] == "watch_limit_reached"
    assert error["limit"] == 1


def test_watch_list_pause_and_delete(client, auth, upstream_keys, dart_map):
    created = _new_watch(client, auth)
    watch_id = created["id"]

    listed = client.get("/v1/watches", headers=auth).json()
    assert [w["id"] for w in listed] == [watch_id]

    paused = client.patch(f"/v1/watches/{watch_id}", json={"active": False}, headers=auth)
    assert paused.status_code == 200 and paused.json()["active"] is False

    active_only = client.get("/v1/watches", params={"active": "true"}, headers=auth).json()
    assert active_only == []

    deleted = client.delete(f"/v1/watches/{watch_id}", headers=auth)
    assert deleted.status_code == 200
    assert client.get(f"/v1/watches/{watch_id}", headers=auth).status_code == 404


def test_watches_are_scoped_to_their_key(client, auth, make_key, upstream_keys, dart_map):
    created = _new_watch(client, auth)
    other_key, _ = make_key("pro")
    response = client.get(f"/v1/watches/{created['id']}", headers={"X-API-Key": other_key})
    assert response.status_code == 404


def test_callback_url_must_be_https_and_public(client, auth, upstream_keys):
    insecure = _create_watch(client, auth, url="http://hooks.example.com/kcg")
    assert insecure.status_code == 422
    assert insecure.json()["error"]["code"] == "invalid_callback_url"

    loopback = _create_watch(client, auth, url="https://127.0.0.1/kcg")
    assert loopback.status_code == 422
    assert "사설" in loopback.json()["error"]["message"] or "내부" in loopback.json()["error"]["message"]


def test_watch_creation_survives_unresolvable_company(client, auth, upstream_keys, dart_map, world):
    world.nts_registered = False
    world.fsc_has_company = False
    world.contracts = []
    world.dart_status = "013"
    response = _create_watch(client, auth)
    assert response.status_code == 201
    assert response.json()["snapshot"]["status"] is None
    assert "기준 스냅샷" in response.json()["last_error"]


def test_check_costs_an_extra_quota_unit(client, auth, upstream_keys, dart_map):
    created = _new_watch(client, auth)
    before = client.get("/v1/usage", headers=auth).json()["quota_used"]
    client.post(f"/v1/watches/{created['id']}/check", headers=auth)
    client.post(f"/v1/watches/{created['id']}/check", headers=auth)
    after = client.get("/v1/usage", headers=auth).json()["quota_used"]
    # each check bills 2 units (request + check), each usage read bills 1
    assert after - before == 5


def test_admin_run_checks_processes_active_watches_only(
    client, auth, admin_headers, upstream_keys, dart_map, world
):
    first = _new_watch(client, auth)
    second = _new_watch(client, auth)
    client.patch(f"/v1/watches/{second['id']}", json={"active": False}, headers=auth)

    world.nts_status = "폐업"
    world.nts_status_code = "03"
    summary = client.post("/v1/admin/checks/run", json={"limit": 50}, headers=admin_headers)
    assert summary.status_code == 200
    body = summary.json()
    assert body["checked"] == 1
    assert body["events"] >= 1
    assert body["delivered"] >= 1
    assert body["failed"] == 0
    assert body["errors"] == []
