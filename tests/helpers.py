"""Deterministic fake of the four official sources + a webhook receiver.

Every test drives the real adapters, the real merge and the real diff; only the
network is replaced. ``world`` holds the current state of the "official data",
so a test changes one field and the next check must notice it.
"""

from __future__ import annotations

import copy
import io
import zipfile
from typing import Any

import httpx

BIZ_NO = "1234567891"
OTHER_BIZ_NO = "2118612345"

CORP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<result>
  <list>
    <corp_code>00123456</corp_code>
    <corp_name>(주)한빛테크</corp_name>
    <stock_code></stock_code>
    <modify_date>20260101</modify_date>
  </list>
  <list>
    <corp_code>00999999</corp_code>
    <corp_name>한빛테크시스템</corp_name>
    <stock_code></stock_code>
    <modify_date>20260101</modify_date>
  </list>
  <list>
    <corp_code>00126380</corp_code>
    <corp_name>삼성전자(주)</corp_name>
    <stock_code>005930</stock_code>
    <modify_date>20260101</modify_date>
  </list>
</result>
"""


def corp_code_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("CORPCODE.xml", CORP_XML.encode("utf-8"))
    return buffer.getvalue()


class FakeWorld:
    def __init__(self) -> None:
        self.nts_status = "계속사업자"
        self.nts_status_code = "01"
        self.tax_type = "부가가치세 일반과세자"
        self.nts_registered = True
        self.nts_status_code_field = "OK"

        self.dart_status = "000"
        self.dart_name = "(주)한빛테크"
        self.dart_biz_no = BIZ_NO
        self.dart_ceo = "김도현"
        self.dart_address = "서울특별시 강남구 테헤란로 152"
        self.dart_stock_code = ""
        self.dart_market = "E"

        self.disclosures: list[dict[str, Any]] = [
            {
                "corp_cls": "E",
                "corp_name": "(주)한빛테크",
                "corp_code": "00123456",
                "stock_code": "",
                "report_nm": "분기보고서 (2026.09)",
                "rcept_no": "20261114000456",
                "flr_nm": "(주)한빛테크",
                "rcept_dt": "20261114",
                "rm": "",
            }
        ]

        self.contracts: list[dict[str, Any]] = [
            {
                "cntrctNo": "R26TA01112233",
                "untyCntrctNo": "R26TA0111223301",
                "cntrctNm": "스마트시티 통합관제 플랫폼 구축",
                "bsnsDivNm": "용역",
                "cntrctCnclsMthdNm": "제한경쟁",
                "cntrctCnclsDate": "2026-12-04",
                "cntrctAmt": 185000000,
                "dminsttNm": "서울특별시",
                "rprsntCorpNm": "(주)한빛테크",
                "rprsntCorpBizrno": "123-45-67891",
                "rprsntCorpCeoNm": "김도현",
                "rprsntCorpContactTel": "02-555-0100",
            },
            {
                "cntrctNo": "R26TA01119988",
                "untyCntrctNo": "R26TA0111998801",
                "cntrctNm": "사무용 복합기 임차",
                "bsnsDivNm": "물품",
                "cntrctCnclsMthdNm": "수의계약",
                "cntrctCnclsDate": "2026-12-03",
                "cntrctAmt": 4200000,
                "dminsttNm": "한국도로공사",
                "rprsntCorpNm": "대성오피스 주식회사",
                "rprsntCorpBizrno": "211-86-12345",
                "rprsntCorpCeoNm": "박서준",
            },
        ]

        self.fsc_name = "한빛테크 주식회사"
        self.fsc_employees = 42
        self.fsc_address = "서울특별시 강남구 테헤란로 152"
        self.fsc_has_company = True

        # Failure injection per source: None | "500" | "timeout" | "400" | "429"
        self.fail: dict[str, str | None] = {}
        # Webhook receiver behaviour
        self.webhook_statuses: list[int] = []
        self.webhook_requests: list[httpx.Request] = []
        self.requests: list[httpx.Request] = []
        self.corp_index_calls = 0

    # ------------------------------------------------------------------ #
    def calls(self, host: str, path_fragment: str = "") -> list[httpx.Request]:
        return [
            r
            for r in self.requests
            if r.url.host == host and (path_fragment in r.url.path)
        ]

    # ------------------------------------------------------------------ #
    # Payload builders
    # ------------------------------------------------------------------ #
    def nts_payload(self) -> dict[str, Any]:
        if not self.nts_registered:
            row = {
                "b_no": BIZ_NO,
                "b_stt": "",
                "b_stt_cd": "",
                "tax_type": "",
                "tax_type_cd": "",
                "end_dt": "",
                "utcc_yn": "N",
                "tax_type_change_dt": "",
                "invoice_apply_dt": "",
            }
        else:
            row = {
                "b_no": BIZ_NO,
                "b_stt": self.nts_status,
                "b_stt_cd": self.nts_status_code,
                "tax_type": self.tax_type,
                "tax_type_cd": "01",
                "end_dt": "20261201" if self.nts_status_code == "03" else "",
                "utcc_yn": "N",
                "tax_type_change_dt": "20250101",
                "invoice_apply_dt": "20250105",
            }
        return {
            "status_code": self.nts_status_code_field,
            "request_cnt": 1,
            "match_cnt": 1 if self.nts_registered else 0,
            "data": [row],
        }

    def dart_company_payload(self) -> dict[str, Any]:
        return {
            "status": self.dart_status,
            "message": "정상" if self.dart_status == "000" else "오류",
            "corp_code": "00123456",
            "corp_name": self.dart_name,
            "corp_name_eng": "HANBIT TECH CO., LTD.",
            "stock_name": self.dart_name,
            "stock_code": self.dart_stock_code,
            "ceo_nm": self.dart_ceo,
            "corp_cls": self.dart_market,
            "jurir_no": "1101111234567",
            "bizr_no": self.dart_biz_no,
            "adres": self.dart_address,
            "hm_url": "https://hanbit-tech.example",
            "ir_url": "",
            "phn_no": "02-555-0100",
            "fax_no": "02-555-0101",
            "induty_code": "620",
            "est_dt": "20150302",
            "acc_mt": "12",
        }

    def dart_list_payload(self) -> dict[str, Any]:
        rows = copy.deepcopy(self.disclosures)
        return {
            "status": "000" if rows else "013",
            "message": "정상" if rows else "조회된 데이터가 없습니다.",
            "page_no": 1,
            "page_count": 20,
            "total_count": len(rows),
            "total_page": 1,
            "list": rows,
        }

    def g2b_payload(self) -> dict[str, Any]:
        rows = copy.deepcopy(self.contracts)
        return {
            "response": {
                "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                "body": {
                    "numOfRows": 100,
                    "pageNo": 1,
                    "totalCount": len(rows),
                    "items": rows,
                },
            }
        }

    def fsc_payload(self) -> dict[str, Any]:
        items = [
            {
                "crno": "1101111234567",
                "corpNm": self.fsc_name,
                "corpEnsnNm": "HANBIT TECH CO., LTD.",
                "enpRprFnm": "김도현",
                "corpRegMrktDcd": "E",
                "corpRegMrktDcdNm": "기타",
                "bzno": BIZ_NO,
                "enpBsadr": self.fsc_address,
                "enpDtadr": "",
                "enpHmpgUrl": "https://hanbit-tech.example",
                "enpTlno": "02-555-0100",
                "enpFxno": "02-555-0101",
                "sicNm": "응용 소프트웨어 개발 및 공급업",
                "enpEstbDt": "20150302",
                "enpEmpeCnt": self.fsc_employees,
                "enpStacMm": "12",
                "enpMainBizNm": "공공데이터 플랫폼 구축",
            }
        ]
        if not self.fsc_has_company:
            items = []
        return {
            "response": {
                "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                "body": {"numOfRows": 10, "pageNo": 1, "totalCount": len(items), "items": items},
            }
        }

    # ------------------------------------------------------------------ #
    # Transports
    # ------------------------------------------------------------------ #
    def _failure(self, source: str) -> httpx.Response | None:
        mode = self.fail.get(source)
        if mode is None:
            return None
        if mode == "timeout":
            raise httpx.ConnectTimeout("simulated timeout")
        return httpx.Response(int(mode), json={"error": "simulated"})

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        path = request.url.path

        if host == "api.odcloud.kr":
            failed = self._failure("nts")
            return failed or httpx.Response(200, json=self.nts_payload())

        if host == "opendart.fss.or.kr":
            failed = self._failure("opendart")
            if failed is not None:
                return failed
            if path.endswith("corpCode.xml"):
                self.corp_index_calls += 1
                return httpx.Response(
                    200,
                    content=corp_code_zip(),
                    headers={"Content-Type": "application/zip"},
                )
            if path.endswith("company.json"):
                return httpx.Response(200, json=self.dart_company_payload())
            if path.endswith("list.json"):
                return httpx.Response(200, json=self.dart_list_payload())
            return httpx.Response(404, json={})

        if host == "apis.data.go.kr":
            if "getDataSetOpnStdCntrctInfo" in path:
                failed = self._failure("g2b")
                return failed or httpx.Response(200, json=self.g2b_payload())
            if "getCorpOutline_V2" in path:
                failed = self._failure("fsc")
                return failed or httpx.Response(200, json=self.fsc_payload())
            return httpx.Response(404, json={})

        return httpx.Response(404, json={})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def webhook_handle(self, request: httpx.Request) -> httpx.Response:
        self.webhook_requests.append(request)
        if self.webhook_statuses:
            status = self.webhook_statuses.pop(0)
        else:
            status = 200
        return httpx.Response(status, json={"received": True})

    def webhook_transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.webhook_handle)
