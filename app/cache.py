"""A small in-process TTL cache with single-flight refresh.

Sources change slowly (NTS daily, DART hourly, G2B daily) while the same
business number is watched by many callers, so an unlocked dict plus a per-key
lock removes almost all upstream traffic. It is deliberately process-local: a
second worker simply has its own copy, and correctness never depends on it.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Generic, TypeVar

T = TypeVar("T")


@dataclass
class CacheEntry(Generic[T]):
    value: T
    stored_at: float
    ttl: float

    def age(self, now: float) -> float:
        return max(0.0, now - self.stored_at)

    def expired(self, now: float) -> bool:
        return self.age(now) >= self.ttl


class TTLCache(Generic[T]):
    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._entries: dict[str, CacheEntry[T]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self.hits = 0
        self.misses = 0

    # ------------------------------------------------------------------ #
    def peek(self, key: str) -> tuple[T, float] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        now = self._clock()
        if entry.expired(now):
            return None
        return entry.value, entry.age(now)

    def set(self, key: str, value: T, ttl: float) -> None:
        self._entries[key] = CacheEntry(value=value, stored_at=self._clock(), ttl=ttl)

    def invalidate(self, key: str | None = None) -> None:
        if key is None:
            self._entries.clear()
        else:
            self._entries.pop(key, None)

    def lock_for(self, key: str) -> asyncio.Lock:
        """Per-key lock used by single-flight callers."""
        return self._locks.setdefault(key, asyncio.Lock())

    def stats(self) -> dict[str, int]:
        total = self.hits + self.misses
        return {
            "entries": len(self._entries),
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate_pct": round(100 * self.hits / total, 1) if total else 0.0,
        }

    # ------------------------------------------------------------------ #
    async def get_or_create(
        self,
        key: str,
        ttl: float,
        factory: Callable[[], Awaitable[T]],
        *,
        refresh: bool = False,
    ) -> tuple[T, bool]:
        """Return ``(value, cache_hit)``.

        ``refresh=True`` skips a fresh entry but still shares one in-flight
        fetch with concurrent callers.
        """
        if not refresh:
            fresh = self.peek(key)
            if fresh is not None:
                self.hits += 1
                return fresh[0], True
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            # Another coroutine may have just filled it while we waited.
            if not refresh:
                fresh = self.peek(key)
                if fresh is not None:
                    self.hits += 1
                    return fresh[0], True
            self.misses += 1
            value = await factory()
            self.set(key, value, ttl)
            return value, False


# One cache per source keeps TTLs and stats meaningful.
CACHES: dict[str, TTLCache] = {
    "nts": TTLCache(),
    "opendart": TTLCache(),
    "g2b": TTLCache(),
    "fsc": TTLCache(),
}


def cache_for(source: str) -> TTLCache:
    return CACHES.setdefault(source, TTLCache())


def reset_all() -> None:
    for cache in CACHES.values():
        cache.invalidate()
        cache.hits = 0
        cache.misses = 0
