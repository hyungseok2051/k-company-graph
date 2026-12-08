"""Request and response models (also the published OpenAPI contract)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

EventType = Literal[
    "company.status_changed",
    "company.tax_type_changed",
    "company.name_changed",
    "company.address_changed",
    "disclosure.new",
    "contract.new",
]
ALL_EVENT_TYPES: tuple[str, ...] = (
    "company.status_changed",
    "company.tax_type_changed",
    "company.name_changed",
    "company.address_changed",
    "disclosure.new",
    "contract.new",
)

SourceState = Literal["ok", "no_data", "unconfigured", "error", "timeout", "rate_limited", "skipped"]


class SourceStatus(BaseModel):
    source: str = Field(description="nts | opendart | g2b | fsc")
    label: str
    ok: bool
    status: SourceState
    cached: bool = False
    latency_ms: int = 0
    fetched_at: str | None = None
    error: str | None = None
    attribution: str


class Conflict(BaseModel):
    field: str
    chosen: str
    source: str
    others: dict[str, str]


class Disclosure(BaseModel):
    rcept_no: str
    report_nm: str
    rcept_dt: str
    flr_nm: str = ""
    url: str = ""


class Contract(BaseModel):
    cntrct_no: str
    unty_cntrct_no: str = ""
    name: str
    contract_date: str
    amount_krw: int | None = None
    business_div: str = ""
    method: str = ""
    agency: str = ""


class CompanyProfile(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    biz_no: str = Field(description="정규화된 10자리 사업자등록번호")
    biz_no_formatted: str = Field(description="표시용 000-00-00000")
    name: str | None = None
    name_eng: str | None = None
    corp_code: str | None = Field(default=None, description="OpenDART 고유번호(8자리)")
    jurir_no: str | None = Field(default=None, description="법인등록번호")
    stock_code: str | None = None
    market: str | None = Field(default=None, description="Y 유가 / K 코스닥 / N 코넥스 / E 기타")
    nts_status: str | None = Field(default=None, description="계속사업자 / 휴업 / 폐업")
    nts_status_code: str | None = Field(default=None, description="01 계속 / 02 휴업 / 03 폐업")
    tax_type: str | None = None
    closure_date: str | None = None
    representative: str | None = None
    address: str | None = None
    industry: str | None = None
    industry_code: str | None = None
    founded_date: str | None = None
    employee_count: int | None = None
    homepage: str | None = None
    fiscal_month: str | None = None
    main_business: str | None = None
    disclosures: list[Disclosure] = Field(default_factory=list)
    contracts: list[Contract] = Field(default_factory=list)
    signals: dict[str, object] = Field(default_factory=dict)
    conflicts: list[Conflict] = Field(default_factory=list)
    provenance: dict[str, str] = Field(default_factory=dict)
    risk_flags: list[str] = Field(default_factory=list)


class Meta(BaseModel):
    request_id: str
    generated_at: str
    latency_ms: int
    cache: dict[str, bool]
    sources: list[SourceStatus]
    attribution: str
    plan: str = ""
    demo: bool = False
    degraded: bool = False
    disclaimer: str = (
        "본 응답은 공개된 기업 정보를 사업자등록번호 기준으로 통합한 참고 자료입니다. "
        "법적 효력이 있는 증명이 아니며, 최종 판단은 원천 기관 원문을 확인하세요."
    )


class CompanyResponse(BaseModel):
    data: CompanyProfile
    meta: Meta


class WatchCreate(BaseModel):
    biz_no: str = Field(examples=["124-81-00998"])
    callback_url: HttpUrl = Field(examples=["https://hooks.example.com/kcg"])
    events: list[EventType] | None = Field(
        default=None, description="기본값: 6개 이벤트 전부"
    )

    @field_validator("biz_no")
    @classmethod
    def _not_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("사업자등록번호가 비어 있습니다.")
        return value.strip()


class WatchUpdate(BaseModel):
    active: bool | None = None
    callback_url: HttpUrl | None = None
    events: list[EventType] | None = None


class WatchOut(BaseModel):
    id: str
    biz_no: str
    biz_no_formatted: str
    callback_url: str
    events: list[str]
    active: bool
    created_at: str
    last_checked_at: str | None = None
    last_error: str | None = None
    consecutive_failures: int = 0
    snapshot: dict = Field(default_factory=dict)
    delivery_stats: dict = Field(default_factory=dict)


class WatchCreated(WatchOut):
    secret: str = Field(description="웹훅 서명 시크릿. 이 응답에서만 노출됩니다.")


class EventOut(BaseModel):
    id: str
    type: str
    created_at: str
    data: dict


class DeliveryOut(BaseModel):
    id: str
    event_id: str
    event_type: str
    status: str
    attempts: int
    response_code: int | None = None
    error: str | None = None
    delivered_at: str | None = None


class CheckResult(BaseModel):
    watch_id: str
    checked_at: str
    events: list[EventOut]
    deliveries: list[DeliveryOut]
    sources: list[SourceStatus]
    snapshot: dict


class UsageOut(BaseModel):
    plan: str
    plan_name: str
    quota_limit: int
    quota_used: int
    quota_remaining: int
    quota_period: str
    requests_per_minute: int
    watches_used: int
    watches_limit: int


class KeyCreated(BaseModel):
    id: str
    api_key: str = Field(description="이 응답에서만 노출됩니다. 안전한 곳에 보관하세요.")
    prefix: str
    label: str
    plan: str
    created_at: str


class KeyOut(BaseModel):
    id: str
    prefix: str
    label: str
    plan: str
    active: bool
    created_at: str
    quota_period: str
    quota_used: int


class PlanOut(BaseModel):
    id: str
    name: str
    price_krw: int
    price_usd: int
    monthly_quota: int
    requests_per_minute: int
    max_watches: int
    sources: list[str]
    disclosures: bool
    contracts: bool
    webhooks: bool
    bypass_cache: bool
    bulk_lookup: bool
    history_days: int
    tagline: str
    checkout_url: str | None = Field(
        default=None, description="Polar.sh 결제 링크 (유료 플랜, 설정된 경우)"
    )


class BulkRequest(BaseModel):
    biz_nos: list[str] = Field(min_length=1, max_length=20, examples=[["124-81-00998"]])


class BulkItem(BaseModel):
    biz_no: str
    ok: bool
    profile: CompanyProfile | None = None
    error: dict | None = None


class BulkResponse(BaseModel):
    items: list[BulkItem]
    attribution: str


class DisclosureListResponse(BaseModel):
    biz_no: str
    biz_no_formatted: str
    corp_code: str | None = None
    disclosures: list[Disclosure]
    source: SourceStatus
    attribution: str


class ContractListResponse(BaseModel):
    biz_no: str
    biz_no_formatted: str
    contracts: list[Contract]
    window: dict
    source: SourceStatus
    attribution: str


class DartLinkRequest(BaseModel):
    corp_code: str = Field(min_length=8, max_length=8, examples=["00126380"], description="OpenDART 고유번호 8자리")


class DartLinkResponse(BaseModel):
    biz_no: str
    corp_code: str
    corp_name: str
    stock_code: str | None = None
    verified_at: str

