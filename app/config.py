"""Runtime configuration.

Every value is read from the environment at call time so a host can inject
secrets per process and tests can override a budget without re-importing.

Nothing in this module logs, echoes or persists a secret. Keys are only handed
to the source adapters that need them, inside the outbound query string.
"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Local .env lookup for developer convenience (never overrides a real env var).
_ENV_CANDIDATES = (
    PROJECT_ROOT / ".env",
    Path.cwd() / ".env",
    PROJECT_ROOT.parent / ".env",
)


def _load_local_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:  # dotenv is a convenience, not a requirement
        return
    for candidate in _ENV_CANDIDATES:
        if candidate.is_file():
            load_dotenv(candidate, override=False, interpolate=False)
            return


_load_local_env()


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _float(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(_env(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


def _int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(float(_env(name, str(default))))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


# --------------------------------------------------------------------------- #
# Identity
# --------------------------------------------------------------------------- #
SERVICE_NAME = "K-Company Graph"
SERVICE_VERSION = "1.0.0"
API_VERSION = "2026-12-08"
USER_AGENT = f"k-company-graph/{SERVICE_VERSION} (+https://kcompanygraph.example)"

# Attribution required by the source agencies' licence terms.
ATTRIBUTION = (
    "출처: 금융감독원 OpenDART, 국세청 사업자등록 상태조회, "
    "조달청 나라장터(G2B), 금융위원회 기업기본정보 (data.go.kr)"
)
SOURCE_LABELS = {
    "opendart": "금융감독원 OpenDART (전자공시)",
    "nts": "국세청 사업자등록 상태조회 (data.go.kr)",
    "g2b": "조달청 나라장터 계약정보 (data.go.kr)",
    "fsc": "금융위원회 기업기본정보 (data.go.kr)",
}


def demo_mode() -> bool:
    return _env("KCG_DEMO_MODE", "0") in {"1", "true", "TRUE", "yes", "on"}


# --------------------------------------------------------------------------- #
# Secrets
# --------------------------------------------------------------------------- #
def opendart_key() -> str:
    """OpenDART crtfc_key (40 chars). Empty means the adapter is unconfigured."""
    return _env("OPENDART_API_KEY")


def data_go_kr_key() -> str:
    """data.go.kr serviceKey covering NTS, G2B and the FSC dataset."""
    return _env("DATA_GO_KR_API_KEY")


def admin_token() -> str:
    """Admin bearer for /v1/admin/*. Fail closed while unset."""
    return _env("KCG_ADMIN_TOKEN")


def secret_values() -> list[str]:
    """Every configured secret, for the log redactor. Never serialize this."""
    return [v for v in (opendart_key(), data_go_kr_key(), admin_token()) if v]


# --------------------------------------------------------------------------- #
# Budgets
# --------------------------------------------------------------------------- #
def upstream_timeout() -> float:
    return _float("KCG_UPSTREAM_TIMEOUT_SECONDS", 6.0, 1.0, 30.0)


def upstream_budget() -> float:
    return _float("KCG_UPSTREAM_BUDGET_SECONDS", 10.0, 1.0, 45.0)


def upstream_max_attempts() -> int:
    return _int("KCG_UPSTREAM_MAX_ATTEMPTS", 2, 1, 3)


def cache_ttl(source: str) -> float:
    defaults = {"nts": 600.0, "opendart": 900.0, "g2b": 900.0, "fsc": 3600.0}
    return _float(f"KCG_CACHE_TTL_{source.upper()}", defaults.get(source, 600.0), 5.0, 86400.0)


def webhook_timeout() -> float:
    return _float("KCG_WEBHOOK_TIMEOUT_SECONDS", 5.0, 1.0, 20.0)


def webhook_max_attempts() -> int:
    return _int("KCG_WEBHOOK_MAX_ATTEMPTS", 3, 1, 5)


def allow_http_webhooks() -> bool:
    return _env("KCG_ALLOW_HTTP_WEBHOOKS", "0") in {"1", "true", "TRUE", "yes", "on"}


def g2b_lookback_days() -> int:
    return _int("KCG_G2B_LOOKBACK_DAYS", 3, 1, 7)


def disclosure_lookback_days() -> int:
    return _int("KCG_DISCLOSURE_LOOKBACK_DAYS", 120, 7, 365)


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #
def database_url() -> str:
    url = _env("KCG_DATABASE_URL", "sqlite:///./data/kcg.db")
    if url.startswith("sqlite:///") and not url.endswith(":memory:"):
        path = Path(url.replace("sqlite:///", "", 1))
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{path}"
    return url


def cache_dir() -> Path:
    """Where downloaded reference data (OpenDART 고유번호 목록) is cached."""
    configured = _env("KCG_CACHE_DIR")
    path = Path(configured) if configured else PROJECT_ROOT / "data" / "cache"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #
OPENDART_BASE = "https://opendart.fss.or.kr/api"
NTS_STATUS_URL = "https://api.odcloud.kr/api/nts-businessman/v1/status"
NTS_VALIDATE_URL = "https://api.odcloud.kr/api/nts-businessman/v1/validate"
G2B_CONTRACT_URL = "https://apis.data.go.kr/1230000/ao/PubDataOpnStdService/getDataSetOpnStdCntrctInfo"
FSC_CORP_URL = "https://apis.data.go.kr/1160100/service/GetCorpBasicInfoService_V2/getCorpOutline_V2"

# Rows per upstream page. Small pages keep quota use and latency predictable.
G2B_PAGE_ROWS = 100
G2B_MAX_PAGES = 5
OPENDART_PAGE_COUNT = 20


# --------------------------------------------------------------------------- #
# Polar.sh checkout links (public URLs, safe to expose)
# --------------------------------------------------------------------------- #
def checkout_url(plan_id: str) -> str | None:
    """Polar checkout link for a paid plan, if configured."""
    return _env(f"KCG_CHECKOUT_{plan_id.upper()}_URL") or None
