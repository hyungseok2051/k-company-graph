"""Live checks against the real official endpoints.

Skipped unless real keys are present (they are free: OpenDART 개발용 키 and a
data.go.kr 활용신청 키). Run them with:

    OPENDART_API_KEY=... DATA_GO_KR_API_KEY=... pytest -m live
"""

from __future__ import annotations

import os

import pytest

from app import bizno

pytestmark = pytest.mark.live

REAL_BIZ_NO = "1248100998"  # 삼성전자 — public, corporate, no personal data


def _has_keys() -> bool:
    return bool(os.environ.get("OPENDART_API_KEY")) and bool(os.environ.get("DATA_GO_KR_API_KEY"))


requires_keys = pytest.mark.skipif(not _has_keys(), reason="real OpenDART / data.go.kr keys not set")


@requires_keys
def test_live_nts_status():
    import asyncio

    from app.http import Budget, UpstreamClient
    from app.sources import nts
    from app.sources.base import FetchContext

    async def run():
        client = UpstreamClient()
        try:
            ctx = FetchContext(biz_no=REAL_BIZ_NO, client=client, budget=Budget(seconds=15))
            return await nts.fetch(ctx)
        finally:
            await client.aclose()

    result = asyncio.run(run())
    assert result.status == "ok"
    assert result.data["status_code"] in {"01", "02", "03"}


@requires_keys
def test_live_fsc_registry_profile():
    import asyncio

    from app.http import Budget, UpstreamClient
    from app.sources import fsc
    from app.sources.base import FetchContext

    async def run():
        client = UpstreamClient()
        try:
            ctx = FetchContext(biz_no=REAL_BIZ_NO, client=client, budget=Budget(seconds=15))
            return await fsc.fetch(ctx)
        finally:
            await client.aclose()

    result = asyncio.run(run())
    assert result.status in {"ok", "no_data"}
    if result.ok:
        assert result.data["corp_name"]


@requires_keys
def test_live_opendart_identity_and_disclosures():
    import asyncio

    from app.http import Budget, UpstreamClient
    from app.sources import opendart
    from app.sources.base import FetchContext

    async def run():
        client = UpstreamClient()
        try:
            ctx = FetchContext(
                biz_no=REAL_BIZ_NO, client=client, budget=Budget(seconds=20), corp_code="00126380"
            )
            return await opendart.fetch(ctx)
        finally:
            await client.aclose()

    result = asyncio.run(run())
    assert result.status == "ok"
    assert result.data["biz_no"] == REAL_BIZ_NO
    assert "phn_no" not in result.data


@requires_keys
def test_live_end_to_end_api(client):
    response = client.get(f"/v1/companies/{REAL_BIZ_NO}")
    assert response.status_code in {200, 401}


def test_checksum_of_live_sample_is_valid():
    assert bizno.is_valid_biz_no(REAL_BIZ_NO)
