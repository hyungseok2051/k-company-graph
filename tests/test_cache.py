"""TTL cache behaviour and the effect it has on upstream traffic."""

from __future__ import annotations

import asyncio

import pytest

from app import cache
from app.cache import TTLCache
from tests.helpers import BIZ_NO


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_hit_within_ttl_and_expiry_after():
    clock = Clock()
    ttl_cache: TTLCache[str] = TTLCache(clock=clock)
    ttl_cache.set("k", "v", ttl=60)

    value, age = ttl_cache.peek("k")
    assert value == "v" and age == 0

    clock.now += 59
    assert ttl_cache.peek("k") is not None

    clock.now += 2
    assert ttl_cache.peek("k") is None


def test_invalidate_one_and_all():
    ttl_cache: TTLCache[str] = TTLCache()
    ttl_cache.set("a", "1", 60)
    ttl_cache.set("b", "2", 60)
    ttl_cache.invalidate("a")
    assert ttl_cache.peek("a") is None
    assert ttl_cache.peek("b") is not None
    ttl_cache.invalidate()
    assert ttl_cache.peek("b") is None


def test_get_or_create_reports_hits_and_misses():
    ttl_cache: TTLCache[str] = TTLCache()
    calls = {"n": 0}

    async def factory() -> str:
        calls["n"] += 1
        return "value"

    async def run():
        first = await ttl_cache.get_or_create("k", 60, factory)
        second = await ttl_cache.get_or_create("k", 60, factory)
        refreshed = await ttl_cache.get_or_create("k", 60, factory, refresh=True)
        return first, second, refreshed

    first, second, refreshed = asyncio.run(run())
    assert first == ("value", False)
    assert second == ("value", True)
    assert refreshed == ("value", False)
    assert calls["n"] == 2
    stats = ttl_cache.stats()
    assert stats["hits"] == 1 and stats["misses"] == 2


def test_single_flight_shares_one_fetch():
    ttl_cache: TTLCache[int] = TTLCache()
    calls = {"n": 0}

    async def factory() -> int:
        calls["n"] += 1
        await asyncio.sleep(0.01)
        return 7

    async def run():
        return await asyncio.gather(*[ttl_cache.get_or_create("k", 60, factory) for _ in range(5)])

    results = asyncio.run(run())
    assert calls["n"] == 1
    assert all(value == 7 for value, _ in results)


def _count(world, host: str, fragment: str = "") -> int:
    return len(world.calls(host, fragment))


def test_second_request_is_served_from_cache(client, auth, upstream_keys, dart_map, world):
    first = client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert first.status_code == 200
    nts_calls = _count(world, "api.odcloud.kr")
    fsc_calls = _count(world, "apis.data.go.kr", "getCorpOutline_V2")
    g2b_calls = _count(world, "apis.data.go.kr", "getDataSetOpnStdCntrctInfo")
    assert nts_calls == 1 and fsc_calls == 1 and g2b_calls == 1

    second = client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert second.status_code == 200
    assert _count(world, "api.odcloud.kr") == nts_calls
    assert _count(world, "apis.data.go.kr", "getCorpOutline_V2") == fsc_calls
    assert second.json()["meta"]["cache"]["nts"] is True
    assert first.json()["meta"]["cache"]["nts"] is False


def test_admin_cache_clear_forces_refetch(client, auth, admin_headers, upstream_keys, dart_map, world):
    client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert _count(world, "api.odcloud.kr") == 1

    cleared = client.post("/v1/admin/cache/clear", headers=admin_headers)
    assert cleared.status_code == 200

    client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert _count(world, "api.odcloud.kr") == 2


def test_failures_are_not_cached(client, auth, upstream_keys, dart_map, world):
    world.fail["nts"] = "500"
    failed = client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert failed.status_code == 200  # degraded, other sources still answer
    nts_status = next(s for s in failed.json()["meta"]["sources"] if s["source"] == "nts")
    assert nts_status["status"] == "error"

    world.fail["nts"] = None
    recovered = client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    nts_status = next(s for s in recovered.json()["meta"]["sources"] if s["source"] == "nts")
    assert nts_status["status"] == "ok"
    assert recovered.json()["data"]["nts_status"] == "계속사업자"


def test_pro_plan_can_bypass_the_cache(client, make_key, upstream_keys, dart_map, world):
    key, _ = make_key("pro")
    headers = {"X-API-Key": key}
    client.get(f"/v1/companies/{BIZ_NO}", headers=headers)
    client.get(f"/v1/companies/{BIZ_NO}", params={"refresh": "true"}, headers=headers)
    assert _count(world, "api.odcloud.kr") == 2
