"""K-Company Graph — application factory.

Public surface: `/docs` (Swagger), `/openapi.json`, `/health`, the `/v1/*` API.
"""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, config, db, redact
from .bizno import BizNoError
from .http import UpstreamClient
from .routers import admin, companies, meta, watches
from .webhook import WebhookSender

logger = logging.getLogger("kcompany")

DESCRIPTION = """
**한국 기업 정보·변경 웹훅 API** — 사업자등록번호 하나로 공식 공개 API 4곳을 통합합니다.

| 소스 | 제공 데이터 | 키 |
|---|---|---|
| 국세청 사업자등록 상태조회 | 계속사업자/휴업/폐업, 과세유형 | data.go.kr |
| 금융감독원 OpenDART | 기업개황, 최근 공시 | OpenDART |
| 금융위원회 기업기본정보 | 법인등록번호, 대표자, 설립일, 종업원 수, 상장시장 | data.go.kr |
| 조달청 나라장터(G2B) | 사업자번호로 매칭한 공공계약 | data.go.kr |

### 요금제
| 플랜 | 월 요금 | USD | 월 호출 | 워치 |
|---|---|---|---|---|
| Free | ₩0 | $0 | 1,000 | 1 |
| Starter | ₩99,000 | $75 | 25,000 | 20 |
| Pro | ₩299,000 | $225 | 150,000 | 100 |
| Business | ₩499,000 | $375 | 600,000 | 500 |

### 인증
모든 `/v1/companies/*`, `/v1/watches/*` 요청에 `X-API-Key` 헤더가 필요합니다.
`/v1/plans`, `/v1/sources`, `/health` 는 공개입니다.

### 웹훅 서명
`X-KCG-Signature: t=<unix>,v1=<hex>` 이고, 서명 대상은 `"{t}.{raw_body}"` 입니다.
`hmac_sha256(secret, f"{t}.".encode() + body)` 로 검증하세요 (허용 오차 300초).

### 개인정보
법인·사업자 정보만 다룹니다. 대표자 연락처, 담당자 전화번호, 주민등록번호 등
개인 식별 정보는 원천 응답에 있어도 저장·응답하지 않습니다.
"""

TAGS_METADATA = [
    {"name": "companies", "description": "사업자등록번호 통합 조회, 공시·계약 드릴다운, DART 고유번호 연결"},
    {"name": "watches", "description": "변경 감시 등록과 서명 웹훅 전송"},
    {"name": "admin", "description": "키 발급·폐기·쿼터 초기화, 크론용 일괄 점검 (X-Admin-Token)"},
    {"name": "meta", "description": "헬스, 요금제, 소스 상태, 사용량"},
]


def create_app(
    *,
    upstream: UpstreamClient | None = None,
    sender: WebhookSender | None = None,
    init_database: bool = True,
) -> FastAPI:
    redact.install_log_redaction()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if init_database:
            db.init_db()
        yield
        await app.state.upstream.aclose()

    app = FastAPI(
        title=config.SERVICE_NAME,
        version=__version__,
        description=DESCRIPTION,
        openapi_tags=TAGS_METADATA,
        contact={"name": "K-Company Graph", "url": "https://kcompanygraph.example"},
        license_info={"name": "Commercial", "url": "https://kcompanygraph.example/terms"},
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )
    app.state.upstream = upstream or UpstreamClient()
    app.state.sender = sender or WebhookSender()

    # ------------------------------------------------------------------ #
    # Middleware
    # ------------------------------------------------------------------ #
    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        request_id = "req_" + uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except Exception:  # pragma: no cover - handled by the handlers below
            logger.exception("unhandled error request_id=%s path=%s", request_id, request.url.path)
            raise
        response.headers["X-Request-Id"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    # ------------------------------------------------------------------ #
    # Error shape: every error is {"error": {...}, "request_id": "..."}
    # ------------------------------------------------------------------ #
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict):
            error = {"code": detail.get("code", "error"), "message": detail.get("message", "")}
            error.update({k: v for k, v in detail.items() if k not in {"code", "message"}})
        else:
            error = {"code": _default_code(exc.status_code), "message": str(detail)}
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": error, "request_id": getattr(request.state, "request_id", None)},
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "invalid_request",
                    "message": "요청 값이 올바르지 않습니다.",
                    "details": [
                        {"loc": list(err.get("loc", [])), "msg": err.get("msg", ""), "type": err.get("type", "")}
                        for err in exc.errors()
                    ],
                },
                "request_id": getattr(request.state, "request_id", None),
            },
        )

    @app.exception_handler(BizNoError)
    async def biz_no_error(request: Request, exc: BizNoError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {"code": exc.code, "message": str(exc)},
                "request_id": getattr(request.state, "request_id", None),
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("internal error request_id=%s", getattr(request.state, "request_id", "?"))
        return JSONResponse(
            status_code=500,
            content={
                "error": {"code": "internal_error", "message": "서버 내부 오류입니다. request_id와 함께 문의하세요."},
                "request_id": getattr(request.state, "request_id", None),
            },
        )

    # ------------------------------------------------------------------ #
    # Routes
    # ------------------------------------------------------------------ #
    app.include_router(meta.router)
    app.include_router(companies.router)
    app.include_router(watches.router)
    app.include_router(admin.router)

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, Any]:
        return {
            "service": config.SERVICE_NAME,
            "version": __version__,
            "docs": "/docs",
            "openapi": "/openapi.json",
            "health": "/health",
            "plans": "/v1/plans",
        }

    return app


def _default_code(status_code: int) -> str:
    return {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        405: "method_not_allowed",
        409: "conflict",
        422: "invalid_request",
        429: "rate_limited",
        500: "internal_error",
        502: "upstream_error",
        503: "service_unavailable",
    }.get(status_code, "error")


app = create_app()
