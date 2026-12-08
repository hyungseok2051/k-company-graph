"""Multi-source merge: precedence, provenance, conflicts, degradation, errors."""

from __future__ import annotations

from tests.helpers import BIZ_NO


def _get(client, headers, biz=BIZ_NO, **params):
    return client.get(f"/v1/companies/{biz}", headers=headers, params=params)


def test_full_merge_uses_each_source_for_what_it_owns(client, auth, upstream_keys, dart_map):
    response = _get(client, auth)
    assert response.status_code == 200

    body = response.json()
    data, meta = body["data"], body["meta"]

    # 국세청 owns status
    assert data["nts_status"] == "계속사업자"
    assert data["nts_status_code"] == "01"
    assert data["tax_type"] == "부가가치세 일반과세자"
    # DART owns identity + filings
    assert data["name"] == "(주)한빛테크"
    assert data["corp_code"] == "00123456"
    assert data["jurir_no"] == "1101111234567"
    assert data["market"] == "기타"
    assert len(data["disclosures"]) == 1
    assert data["disclosures"][0]["rcept_no"] == "20261114000456"
    # 금융위 owns registry profile
    assert data["industry"] == "응용 소프트웨어 개발 및 공급업"
    assert data["employee_count"] == 42
    assert data["main_business"] == "공공데이터 플랫폼 구축"
    assert data["founded_date"] == "2015-03-02"
    # 나라장터 owns procurement, matched on 사업자번호 (the other supplier is excluded)
    assert [c["cntrct_no"] for c in data["contracts"]] == ["R26TA01112233"]
    assert data["contracts"][0]["amount_krw"] == 185_000_000
    assert data["contracts"][0]["agency"] == "서울특별시"
    assert data["signals"]["contract_amount_window_krw"] == 185_000_000

    assert data["provenance"]["name"] == "opendart"
    assert data["provenance"]["representative"] == "opendart"
    assert data["provenance"]["industry"] == "fsc"

    statuses = {source["source"]: source["status"] for source in meta["sources"]}
    assert statuses == {"nts": "ok", "opendart": "ok", "fsc": "ok", "g2b": "ok"}
    assert meta["degraded"] is False
    assert "OpenDART" in meta["attribution"]
    assert meta["plan"] == "starter"
    assert response.headers["X-Data-Sources"] == "fsc,g2b,nts,opendart"


def test_conflict_between_sources_is_reported_not_hidden(client, auth, upstream_keys, dart_map):
    body = _get(client, auth).json()["data"]
    name_conflict = next(c for c in body["conflicts"] if c["field"] == "name")
    assert name_conflict["chosen"] == "(주)한빛테크"
    assert name_conflict["source"] == "opendart"
    assert name_conflict["others"]["fsc"] == "한빛테크 주식회사"
    assert "source_disagreement" in body["risk_flags"]


def test_no_personal_contact_data_leaks_into_the_profile(client, auth, upstream_keys, dart_map):
    response = _get(client, auth)
    text = response.text
    # DART phn_no/fax_no, FSC enpTlno/enpFxno, G2B rprsntCorpContactTel
    assert "02-555-0100" not in text
    assert "02-555-0101" not in text
    assert "rprsntCorpCeoNm" not in text
    assert "phn_no" not in text
    assert "enpTlno" not in text


def test_partial_failure_is_degraded_not_fatal(client, auth, upstream_keys, dart_map, world):
    world.fail["opendart"] = "500"
    response = _get(client, auth)
    assert response.status_code == 200
    body = response.json()
    opendart_status = next(s for s in body["meta"]["sources"] if s["source"] == "opendart")
    assert opendart_status["status"] == "error"
    assert body["meta"]["degraded"] is True
    # FSC still supplies the name
    assert body["data"]["name"] == "한빛테크 주식회사"
    assert "dart_unlinked" in body["data"]["risk_flags"]


def test_nts_failure_flags_unverified_status(client, auth, upstream_keys, dart_map, world):
    world.fail["nts"] = "timeout"
    body = _get(client, auth).json()
    assert body["data"]["nts_status"] is None
    assert "nts_status_unverified" in body["data"]["risk_flags"]
    assert body["meta"]["cache"]["opendart"] is False


def test_closed_business_raises_risk_flag(client, auth, upstream_keys, dart_map, world):
    world.nts_status = "폐업"
    world.nts_status_code = "03"
    body = _get(client, auth).json()
    assert body["data"]["closure_date"] == "2026-12-01"
    assert "closed_business" in body["data"]["risk_flags"]


def test_unknown_company_is_404(client, auth, upstream_keys, dart_map, world):
    world.nts_registered = False
    world.fsc_has_company = False
    world.contracts = []
    world.dart_status = "013"
    response = _get(client, auth)
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "company_not_found"
    statuses = {source["source"]: source["status"] for source in error["sources"]}
    assert statuses["nts"] == "no_data"
    assert statuses["fsc"] == "no_data"
    assert statuses["opendart"] == "no_data"


def test_no_keys_is_503_with_clear_message(client, auth):
    response = _get(client, auth)
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "sources_unconfigured"
    assert "OPENDART_API_KEY" in error["message"]


def test_free_plan_gets_nts_and_fsc_only(client, make_key, upstream_keys):
    key, _ = make_key("free")
    response = _get(client, {"X-API-Key": key})
    assert response.status_code == 200
    body = response.json()
    statuses = {source["source"]: source for source in body["meta"]["sources"]}
    assert statuses["nts"]["status"] == "ok"
    assert statuses["fsc"]["status"] == "ok"
    assert statuses["opendart"]["status"] == "skipped"
    assert statuses["g2b"]["status"] == "skipped"
    assert body["data"]["disclosures"] == []
    assert body["data"]["contracts"] == []
    assert "dart_unlinked" in body["data"]["risk_flags"]


def test_accepts_hyphenated_number_and_returns_normalised(client, auth, upstream_keys, dart_map):
    response = client.get("/v1/companies/123-45-67891", headers=auth)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["biz_no"] == "1234567891"
    assert data["biz_no_formatted"] == "123-45-67891"


def test_invalid_checksum_is_rejected_before_any_upstream_call(client, auth, upstream_keys, world):
    response = client.get("/v1/companies/123-45-67890", headers=auth)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_biz_no_checksum"
    assert world.requests == []


def test_auto_resolves_dart_corp_code_from_registry_name(client, auth, upstream_keys, world):
    response = _get(client, auth)
    assert response.status_code == 200
    assert response.json()["data"]["corp_code"] == "00123456"
    assert world.corp_index_calls == 1

    from app import db

    with db.session_scope() as session:
        row = session.get(db.DartMap, BIZ_NO)
        assert row is not None and row.source == "auto"


def test_dart_link_verifies_business_number(client, auth, upstream_keys):
    ok = client.post(
        f"/v1/companies/{BIZ_NO}/dart-link", json={"corp_code": "00123456"}, headers=auth
    )
    assert ok.status_code == 200
    assert ok.json()["corp_name"] == "(주)한빛테크"

    other = "2148175303"
    mismatch = client.post(
        f"/v1/companies/{other}/dart-link", json={"corp_code": "00123456"}, headers=auth
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["code"] == "dart_link_mismatch"


def test_disclosures_endpoint_needs_a_dart_link(client, auth, upstream_keys):
    response = client.get(f"/v1/companies/{BIZ_NO}/disclosures", headers=auth)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "dart_not_linked"


def test_disclosures_endpoint_returns_filings(client, auth, upstream_keys, dart_map):
    response = client.get(f"/v1/companies/{BIZ_NO}/disclosures", headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["corp_code"] == "00123456"
    assert body["disclosures"][0]["report_nm"] == "분기보고서 (2026.09)"
    assert body["disclosures"][0]["url"].startswith("https://dart.fss.or.kr/")


def test_contracts_endpoint_reports_its_window(client, auth, upstream_keys):
    response = client.get(f"/v1/companies/{BIZ_NO}/contracts", headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["window"]["match_key"] == "rprsntCorpBizrno"
    assert 1 <= body["window"]["days"] <= 7
    assert len(body["contracts"]) == 1


def test_bulk_lookup_is_business_only(client, auth, upstream_keys, dart_map):
    blocked = client.post("/v1/companies/bulk", json={"biz_nos": [BIZ_NO]}, headers=auth)
    assert blocked.status_code == 403
    assert blocked.json()["error"]["required_plan"] == "business"


def test_bulk_lookup_returns_per_item_results(client, make_key, upstream_keys, dart_map):
    key, _ = make_key("business")
    response = client.post(
        "/v1/companies/bulk",
        json={"biz_nos": [BIZ_NO, "123-45-67890", "214-81-75303"]},
        headers={"X-API-Key": key},
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert items[0]["ok"] is True
    assert items[0]["profile"]["name"] == "(주)한빛테크"
    assert items[1]["ok"] is False and items[1]["error"]["code"] == "invalid_biz_no_checksum"


def test_demo_mode_serves_fixtures_without_keys(client, auth, monkeypatch):
    monkeypatch.setenv("KCG_DEMO_MODE", "1")
    response = _get(client, auth)
    assert response.status_code == 200
    body = response.json()
    assert body["meta"]["demo"] is True
    assert body["data"]["name"] == "(주)한빛테크"
    assert body["data"]["nts_status"] == "계속사업자"
    assert len(body["data"]["contracts"]) == 1
