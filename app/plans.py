"""Plans, prices and what each plan unlocks.

Prices are the ones the business case is built on: ₩99,000 / ₩299,000 /
₩499,000 per month with the Polar.sh USD equivalent $75 / $225 / $375 (the KRW
list price is the source of truth; USD is what the international checkout
charges).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

ALL_SOURCES = ("nts", "opendart", "g2b", "fsc")


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    price_krw: int
    price_usd: int
    monthly_quota: int
    requests_per_minute: int
    max_watches: int
    sources: tuple[str, ...]
    disclosures: bool
    contracts: bool
    webhooks: bool
    bypass_cache: bool
    bulk_lookup: bool
    history_days: int
    tagline: str

    def to_dict(self) -> dict:
        data = asdict(self)
        data["sources"] = list(self.sources)
        return data


PLANS: dict[str, Plan] = {
    "free": Plan(
        id="free",
        name="Free",
        price_krw=0,
        price_usd=0,
        monthly_quota=1_000,
        requests_per_minute=30,
        max_watches=1,
        sources=("nts", "fsc"),
        disclosures=False,
        contracts=False,
        webhooks=True,
        bypass_cache=False,
        bulk_lookup=False,
        history_days=7,
        tagline="사업자 상태·기업개황 조회 + 웹훅 1건으로 먼저 확인",
    ),
    "starter": Plan(
        id="starter",
        name="Starter",
        price_krw=99_000,
        price_usd=75,
        monthly_quota=25_000,
        requests_per_minute=120,
        max_watches=20,
        sources=ALL_SOURCES,
        disclosures=True,
        contracts=True,
        webhooks=True,
        bypass_cache=False,
        bulk_lookup=False,
        history_days=90,
        tagline="4개 소스 통합 + 공시·계약 추적 웹훅 20건",
    ),
    "pro": Plan(
        id="pro",
        name="Pro",
        price_krw=299_000,
        price_usd=225,
        monthly_quota=150_000,
        requests_per_minute=300,
        max_watches=100,
        sources=ALL_SOURCES,
        disclosures=True,
        contracts=True,
        webhooks=True,
        bypass_cache=True,
        bulk_lookup=False,
        history_days=365,
        tagline="캐시 우회 실시간 조회 + 웹훅 100건, 1년 이력",
    ),
    "business": Plan(
        id="business",
        name="Business",
        price_krw=499_000,
        price_usd=375,
        monthly_quota=600_000,
        requests_per_minute=600,
        max_watches=500,
        sources=ALL_SOURCES,
        disclosures=True,
        contracts=True,
        webhooks=True,
        bypass_cache=True,
        bulk_lookup=True,
        history_days=1095,
        tagline="대량 일괄 조회 + 웹훅 500건, 3년 이력",
    ),
}

DEFAULT_PLAN = "free"


def get_plan(plan_id: str | None) -> Plan:
    return PLANS.get((plan_id or DEFAULT_PLAN).lower(), PLANS[DEFAULT_PLAN])


def plan_list() -> list[dict]:
    return [p.to_dict() for p in PLANS.values()]


def upgrade_hint(feature: str) -> dict:
    """Body for a 403 that tells the caller what to buy."""
    from . import config

    need = {
        "disclosures": "starter",
        "contracts": "starter",
        "sources": "starter",
        "webhooks": "starter",
        "bypass_cache": "pro",
        "bulk_lookup": "business",
    }.get(feature, "starter")
    plan = PLANS[need]
    return {
        "code": "plan_upgrade_required",
        "feature": feature,
        "message": f"'{feature}' 기능은 {plan.name} 플랜부터 사용할 수 있습니다.",
        "required_plan": plan.id,
        "price_krw": plan.price_krw,
        "price_usd": plan.price_usd,
        "upgrade_url": config.checkout_url(plan.id) or "https://kcompanygraph.example/pricing",
    }
