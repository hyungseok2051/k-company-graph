"""Bounded upstream HTTP client.

Every source call goes through here, so three promises hold everywhere:

* a hard per-attempt timeout and a total budget for one API request,
* at most a couple of attempts, only for retryable failures,
* the request URL (which carries the key) never reaches an error message.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import config
from .redact import redact


class UpstreamError(Exception):
    """A source call failed in a way worth reporting as a source status."""

    def __init__(
        self,
        message: str,
        *,
        status: str = "error",
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(redact(message))
        self.status = status
        self.status_code = status_code
        self.retryable = retryable


@dataclass
class Budget:
    """Wall-clock budget shared by every call of one API request."""

    seconds: float = field(default_factory=config.upstream_budget)
    _deadline: float = field(init=False, default=0.0)

    def __post_init__(self) -> None:
        self._deadline = time.monotonic() + self.seconds

    def remaining(self) -> float:
        return max(0.05, self._deadline - time.monotonic())

    def exhausted(self) -> bool:
        return self.remaining() <= 0.06

    def attempt_timeout(self) -> float:
        return min(config.upstream_timeout(), self.remaining())


@dataclass
class HttpResult:
    status_code: int
    json_data: Any
    text: str
    elapsed_ms: int
    content: bytes = b""


class UpstreamClient:
    """Thin wrapper around ``httpx.AsyncClient``.

    ``transport`` exists so tests can inject ``httpx.MockTransport`` and never
    touch the network.
    """

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=config.upstream_timeout(),
                transport=self._transport,
                follow_redirects=False,
                headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
        headers: dict[str, str] | None = None,
        budget: Budget | None = None,
    ) -> HttpResult:
        budget = budget or Budget()
        attempts = config.upstream_max_attempts()
        last_error: UpstreamError | None = None
        for attempt in range(1, attempts + 1):
            if budget.exhausted():
                raise last_error or UpstreamError(
                    "업스트림 응답 시간 예산을 초과했습니다.", status="timeout"
                )
            started = time.monotonic()
            try:
                async with asyncio.timeout(budget.attempt_timeout()):
                    response = await self._get_client().request(
                        method,
                        url,
                        params=params,
                        json=json_body,
                        headers=headers,
                    )
            except (asyncio.TimeoutError, httpx.TimeoutException):
                last_error = UpstreamError(
                    "업스트림 응답이 제한 시간 안에 오지 않았습니다.", status="timeout", retryable=True
                )
            except httpx.HTTPError as exc:
                last_error = UpstreamError(
                    f"업스트림 연결 오류: {type(exc).__name__}", retryable=True
                )
            else:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                if response.status_code >= 500:
                    last_error = UpstreamError(
                        "업스트림 서버 오류입니다.",
                        status="error",
                        status_code=response.status_code,
                        retryable=True,
                    )
                elif response.status_code == 429:
                    raise UpstreamError(
                        "업스트림 호출 한도를 초과했습니다.",
                        status="rate_limited",
                        status_code=429,
                    )
                elif response.status_code >= 400:
                    raise UpstreamError(
                        "업스트림이 요청을 거부했습니다.",
                        status="error",
                        status_code=response.status_code,
                        retryable=False,
                    )
                else:
                    return HttpResult(
                        status_code=response.status_code,
                        json_data=_safe_json(response),
                        text=response.text[:2000],
                        elapsed_ms=elapsed_ms,
                        content=response.content,
                    )
            if attempt < attempts:
                await asyncio.sleep(0.15 * attempt)
        raise last_error or UpstreamError("업스트림 호출에 실패했습니다.")


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def host_of(url: str) -> str:
    """Host for error messages (never the query string)."""
    try:
        return httpx.URL(url).host or "unknown-host"
    except Exception:  # pragma: no cover - defensive
        return "unknown-host"
