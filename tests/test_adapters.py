"""Adapter-level parsing: envelope tolerance and field discipline."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app import config
from app.http import Budget, UpstreamClient
from app.sources import fsc, g2b, nts, opendart
from app.sources.base import FetchContext, items, result_code
from tests.helpers import BIZ_NO, FakeWorld


def test_nts_parses_active_and_closed_states():
    active = nts.parse_status(
        {
            "status_code": "OK",
            "data": [
                {
                    "b_no": BIZ_NO,
                    "b_stt": "계속사업자",
                    "b_stt_cd": "01",
                    "tax_type": "부가가치세 일반과세자",
                    "tax_type_cd": "01",
                    "end_dt": "",
                }
            ],
        }
    )
    assert active.ok and active.data["status_code"] == "01"
    assert active.data["closure_date"] is None

    closed = nts.parse_status(
        {
            "data": [
                {
                    "b_no": BIZ_NO,
                    "b_stt": "폐업",
                    "b_stt_cd": "03",
                    "tax_type": "부가가치세 일반과세자",
                    "end_dt": "20261130",
                }
            ]
        }
    )
    assert closed.data["status"] == "폐업"
    assert closed.data["closure_date"] == "2026-11-30"


def test_nts_unknown_number_is_no_data():
    result = nts.parse_status({"status_code": "OK", "data": [{"b_no": BIZ_NO, "b_stt": "", "b_stt_cd": ""}]})
    assert result.status == "no_data"


def test_nts_api_error_is_error():
    result = nts.parse_status({"status_code": "REQUEST_DATA_MALFORMED", "message": "bad request"})
    assert result.status == "error"
    assert "bad request" in (result.error or "")


def test_opendart_company_drops_contact_fields_and_maps_market():
    payload = {
        "status": "000",
        "corp_code": "00123456",
        "corp_name": "(주)한빛테크",
        "corp_name_eng": "HANBIT",
        "stock_code": "",
        "ceo_nm": "김도현",
        "corp_cls": "K",
        "jurir_no": "1101111234567",
        "bizr_no": BIZ_NO,
        "adres": "서울 강남구",
        "hm_url": "https://x.example",
        "phn_no": "02-555-0100",
        "fax_no": "02-555-0101",
        "est_dt": "20150302",
        "acc_mt": "12",
    }
    result = opendart.parse_company(payload, BIZ_NO)
    assert result.ok
    assert result.data["market_label"] == "코스닥"
    assert result.data["founded_date"] == "2015-03-02"
    assert "phn_no" not in result.data and "fax_no" not in result.data
    assert "02-555-0100" not in str(result.data)


def test_opendart_rejects_mismatched_business_number():
    result = opendart.parse_company({"status": "000", "bizr_no": "2208162517", "corp_code": "00126380"}, BIZ_NO)
    assert result.status == "no_data"
    assert "일치하지 않습니다" in (result.error or "")


@pytest.mark.parametrize(
    "status,expected",
    [("013", "no_data"), ("020", "rate_limited"), ("010", "error"), ("900", "error")],
)
def test_opendart_status_codes(status, expected):
    result = opendart.parse_company({"status": status, "message": "x"}, BIZ_NO)
    assert result.status == expected


def test_opendart_disclosures_are_sorted_newest_first():
    payload = {
        "status": "000",
        "list": [
            {"rcept_no": "1", "report_nm": "old", "rcept_dt": "20260101"},
            {"rcept_no": "2", "report_nm": "new", "rcept_dt": "20261201"},
        ],
    }
    parsed, error = opendart.parse_disclosures(payload)
    assert error is None
    assert [row["rcept_no"] for row in parsed] == ["2", "1"]
    assert parsed[0]["url"] == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=2"


def test_g2b_selects_only_the_matching_supplier_and_drops_personal_fields():
    rows = [
        {
            "cntrctNo": "A",
            "cntrctNm": "용역 A",
            "cntrctCnclsDate": "2026-12-01",
            "cntrctAmt": "1000",
            "rprsntCorpBizrno": "123-45-67891",
            "rprsntCorpCeoNm": "김도현",
            "rprsntCorpContactTel": "02-555-0100",
        },
        {
            "cntrctNo": "B",
            "cntrctNm": "용역 B",
            "cntrctCnclsDate": "2026-12-05",
            "rprsntCorpBizrno": "211-86-12345",
        },
    ]
    selected = g2b.select_contracts(rows, BIZ_NO)
    assert [row["cntrct_no"] for row in selected] == ["A"]
    assert selected[0]["amount_krw"] == 1000
    assert "02-555-0100" not in str(selected)
    assert "김도현" not in str(selected)


def test_items_tolerates_every_envelope_shape():
    assert items({"response": {"body": {"items": {"item": [{"a": 1}]}}}}) == [{"a": 1}]
    assert items({"response": {"body": {"items": [{"a": 2}]}}}) == [{"a": 2}]
    assert items({"body": {"items": {"item": {"a": 3}}}}) == [{"a": 3}]
    assert items({"items": {"a": 4}}) == [{"a": 4}]
    assert items({}) == []


def test_result_code_reads_both_portal_styles():
    assert result_code({"response": {"header": {"resultCode": "00"}}}) == "00"
    assert result_code({"header": {"resultCode": "03"}}) == "03"
    assert result_code({"status": "000"}) == "000"


def test_fsc_parses_and_requires_bzno_match():
    payload = {
        "response": {
            "header": {"resultCode": "00"},
            "body": {
                "totalCount": 1,
                "items": [
                    {
                        "crno": "1101111234567",
                        "corpNm": "한빛테크 주식회사",
                        "enpRprFnm": "김도현",
                        "bzno": BIZ_NO,
                        "enpBsadr": "서울 강남구 테헤란로 152",
                        "enpDtadr": "7층",
                        "enpEmpeCnt": "42",
                        "enpEstbDt": "20150302",
                        "sicNm": "소프트웨어 개발",
                        "enpTlno": "02-555-0100",
                    }
                ],
            },
        }
    }
    row = fsc.select_row(items(payload), BIZ_NO)
    assert row is not None
    parsed = fsc.parse_row(row)
    assert parsed["address"] == "서울 강남구 테헤란로 152 7층"
    assert parsed["employee_count"] == 42
    assert "02-555-0100" not in str(parsed)


def test_g2b_request_respects_the_portal_window(monkeypatch, world):
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "dummy")
    monkeypatch.setenv("KCG_G2B_LOOKBACK_DAYS", "5")
    client = UpstreamClient(transport=world.transport())
    ctx = FetchContext(biz_no=BIZ_NO, client=client, budget=Budget(), demo=False)
    result = asyncio.run(g2b.fetch(ctx))
    assert result.ok
    request = world.requests[0]
    params = request.url.params
    begin, end = params["cntrctCnclsBgnDate"], params["cntrctCnclsEndDate"]
    assert len(begin) == 8 and len(end) == 8
    assert int(end) - int(begin) in {4, 5, 95, 96}  # 5-day window crossing a month boundary
    assert result.data["window"]["days"] == 5
    assert result.data["matched"] == 1


def test_adapters_report_unconfigured_without_calling_out(monkeypatch):
    monkeypatch.delenv("DATA_GO_KR_API_KEY", raising=False)
    world = FakeWorld()
    client = UpstreamClient(transport=world.transport())
    ctx = FetchContext(biz_no=BIZ_NO, client=client, budget=Budget(), demo=False)
    result = asyncio.run(nts.fetch(ctx))
    assert result.status == "unconfigured"
    assert world.requests == []


def test_demo_mode_reads_bundled_fixtures():
    world = FakeWorld()
    client = UpstreamClient(transport=world.transport())
    ctx = FetchContext(biz_no=BIZ_NO, client=client, budget=Budget(), demo=True)
    result = asyncio.run(opendart.fetch(ctx))
    assert result.ok
    assert result.data["corp_name"] == "(주)한빛테크"
    assert result.data["disclosure_count"] == 3
    assert "phn_no" not in result.data


def test_demo_mode_rejects_other_numbers():
    world = FakeWorld()
    client = UpstreamClient(transport=world.transport())
    ctx = FetchContext(biz_no="2148175303", client=client, budget=Budget(), demo=True)
    assert asyncio.run(fsc.fetch(ctx)).status == "no_data"
