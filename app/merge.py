"""Multi-source merge: one business number, four official sources, one answer.

Design rules
------------
* Authorities are per field, not per source: 국세청 owns status/과세유형, DART owns
  the corporate identity and filings, 금융위 owns the registry profile, 나라장터
  owns public-contract activity.
* A disagreement is reported, not hidden: ``conflicts`` names both values.
* A source can be missing, late or broken and the answer still comes back —
  ``meta.degraded`` says the picture is partial.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, db, dart_index
from .http import Budget, UpstreamClient
from .plans import Plan
from .schemas import CompanyProfile, CompanyResponse, Conflict, Meta
from .sources import fsc, g2b, nts, opendart
from .sources.base import FetchContext, SourceResult, now_iso

ADAPTERS = {"nts": nts.fetch, "opendart": opendart.fetch, "g2b": g2b.fetch, "fsc": fsc.fetch}
SOURCE_ORDER = ("nts", "opendart", "fsc", "g2b")


class CompanyNotFound(Exception):
    def __init__(self, biz_no: str, sources: list[SourceResult]) -> None:
        super().__init__(biz_no)
        self.biz_no = biz_no
        self.sources = sources


class SourcesUnconfigured(Exception):
    def __init__(self, sources: list[SourceResult]) -> None:
        super().__init__("sources_unconfigured")
        self.sources = sources


@dataclass
class ProfileBundle:
    biz_no: str
    profile: CompanyProfile | None
    sources: list[SourceResult]
    started: float

    @property
    def by_source(self) -> dict[str, SourceResult]:
        return {result.source: result for result in self.sources}

    def meta(self, *, request_id: str, plan: Plan, demo: bool) -> Meta:
        degraded = any(r.status in {"error", "timeout", "rate_limited"} for r in self.sources)
        return Meta(
            request_id=request_id,
            generated_at=now_iso(),
            latency_ms=int((time.monotonic() - self.started) * 1000),
            cache={r.source: r.cached for r in self.sources},
            sources=[r.status_payload() for r in self.sources],
            attribution=config.ATTRIBUTION,
            plan=plan.id,
            demo=demo,
            degraded=degraded,
        )


def _s(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _norm(value: str) -> str:
    return " ".join(value.split()).lower()


async def build_bundle(
    *,
    session: Session,
    client: UpstreamClient,
    biz_no: str,
    plan: Plan,
    refresh: bool = False,
    corp_code_hint: str | None = None,
    demo: bool | None = None,
) -> ProfileBundle:
    started = time.monotonic()
    demo = config.demo_mode() if demo is None else demo
    corp_code = corp_code_hint or _mapped_corp_code(session, biz_no)
    budget = Budget()
    ctx = FetchContext(
        biz_no=biz_no,
        client=client,
        budget=budget,
        corp_code=corp_code,
        refresh=refresh,
        demo=demo,
    )

    tasks: list[asyncio.Task] = []
    names: list[str] = []
    skipped: list[SourceResult] = []
    for source in SOURCE_ORDER:
        if source not in plan.sources:
            skipped.append(
                SourceResult(
                    source=source,
                    status="skipped",
                    error=f"{plan.name} 플랜에서는 이 소스를 사용하지 않습니다 (Starter 이상).",
                    fetched_at=now_iso(),
                )
            )
            continue
        if source == "opendart":
            continue  # sequenced after FSC: the FSC name feeds corp-code resolution
        tasks.append(asyncio.create_task(ADAPTERS[source](ctx)))
        names.append(source)

    results: list[SourceResult] = list(skipped)
    if tasks:
        gathered = await asyncio.gather(*tasks, return_exceptions=True)
        for name, outcome in zip(names, gathered):
            if isinstance(outcome, SourceResult):
                results.append(outcome)
            else:  # an adapter bug must not take the whole request down
                results.append(
                    SourceResult(
                        source=name,
                        status="error",
                        error=f"{name} 어댑터 오류: {type(outcome).__name__}",
                        fetched_at=now_iso(),
                    )
                )

    # The registry name is what makes DART's 고유번호 resolvable.
    if not ctx.extra.get("name_hint"):
        for result in results:
            if result.source == "fsc" and result.ok and result.data.get("corp_name"):
                ctx.extra["name_hint"] = result.data["corp_name"]
                break

    if "opendart" in plan.sources:
        results.append(await _fetch_opendart(session, ctx))

    results.sort(key=lambda r: SOURCE_ORDER.index(r.source) if r.source in SOURCE_ORDER else 99)

    usable = [r for r in results if r.ok and _has_identity(r)]
    if not usable:
        blocking = {r.status for r in results if r.status != "skipped"}
        if blocking and blocking <= {"unconfigured"}:
            raise SourcesUnconfigured(results)
        raise CompanyNotFound(biz_no, results)

    profile = merge_profile(biz_no, results)
    return ProfileBundle(biz_no=biz_no, profile=profile, sources=results, started=started)


def _has_identity(result: SourceResult) -> bool:
    """Does this source actually know the company (not just an empty success)?"""
    data = result.data or {}
    if result.source == "nts":
        return bool(data.get("status") or data.get("tax_type"))
    if result.source == "opendart":
        return bool(data.get("corp_code"))
    if result.source == "fsc":
        return bool(data.get("corp_name") or data.get("crno"))
    if result.source == "g2b":
        return bool(data.get("contracts"))
    return False


def _mapped_corp_code(session: Session, biz_no: str) -> str | None:
    row = session.get(db.DartMap, biz_no)
    return row.corp_code if row else None


async def _fetch_opendart(session: Session, ctx: FetchContext) -> SourceResult:
    """Fetch DART, resolving the 고유번호 from the FSC name when it is unknown.

    DART is keyed by an 8-digit code, so the first lookup for a company depends
    on the corporate name the registry source returned. The resolved code is
    stored only after DART confirms the business number (see dart_index).
    """
    if not ctx.corp_code and not ctx.demo and config.opendart_key():
        name = ctx.extra.get("name_hint")
        key = config.opendart_key()
        if name and key:
            try:
                resolved = await dart_index.resolve_corp_code(
                    client=ctx.client, key=key, name=name, biz_no=ctx.biz_no, budget=ctx.budget
                )
            except Exception:  # resolution is best-effort, never fatal
                resolved = None
            if resolved is not None:
                ctx.corp_code = resolved.corp_code
                row = session.get(db.DartMap, ctx.biz_no) or db.DartMap(biz_no=ctx.biz_no)
                row.corp_code = resolved.corp_code
                row.corp_name = resolved.corp_name
                row.source = "auto"
                session.add(row)
                session.flush()
    return await ADAPTERS["opendart"](ctx)


def merge_profile(biz_no: str, sources: list[SourceResult]) -> CompanyProfile:
    by = {r.source: r for r in sources if r.ok}
    ntsd = by.get("nts").data if "nts" in by else {}
    dart = by.get("opendart").data if "opendart" in by else {}
    fscd = by.get("fsc").data if "fsc" in by else {}
    g2bd = by.get("g2b").data if "g2b" in by else {}

    provenance: dict[str, str] = {}
    conflicts: list[dict[str, Any]] = []

    def choose(field: str, candidates: list[tuple[str, Any]], *, label: str | None = None) -> Any:
        """First non-empty candidate wins; disagreements are recorded."""
        values = [(source, _s(value)) for source, value in candidates if _s(value)]
        if not values:
            return None
        winner_source, winner = values[0]
        provenance[field] = winner_source
        others = {source: value for source, value in values[1:] if _norm(value) != _norm(winner)}
        if others:
            conflicts.append(
                {
                    "field": label or field,
                    "chosen": winner,
                    "source": winner_source,
                    "others": others,
                }
            )
        return winner

    profile = CompanyProfile(
        biz_no=biz_no,
        biz_no_formatted=f"{biz_no[:3]}-{biz_no[3:5]}-{biz_no[5:]}",
        name=choose(
            "name",
            [("opendart", dart.get("corp_name")), ("fsc", fscd.get("corp_name"))],
        ),
        name_eng=choose(
            "name_eng",
            [("fsc", fscd.get("corp_name_eng")), ("opendart", dart.get("corp_name_eng"))],
        ),
        corp_code=_s(dart.get("corp_code")) or None,
        jurir_no=choose("jurir_no", [("opendart", dart.get("jurir_no")), ("fsc", fscd.get("crno"))]),
        stock_code=_s(dart.get("stock_code")) or None,
        market=choose(
            "market",
            [("opendart", dart.get("market_label")), ("fsc", fscd.get("market_label"))],
        ),
        nts_status=_s(ntsd.get("status")) or None,
        nts_status_code=_s(ntsd.get("status_code")) or None,
        tax_type=_s(ntsd.get("tax_type")) or None,
        closure_date=_s(ntsd.get("closure_date")) or None,
        representative=choose(
            "representative",
            [("opendart", dart.get("ceo_name")), ("fsc", fscd.get("representative"))],
        ),
        address=choose(
            "address",
            [("opendart", dart.get("address")), ("fsc", fscd.get("address"))],
        ),
        industry=_s(fscd.get("industry")) or None,
        industry_code=_s(dart.get("industry_code")) or None,
        founded_date=choose(
            "founded_date",
            [("opendart", dart.get("founded_date")), ("fsc", fscd.get("founded_date"))],
        ),
        employee_count=fscd.get("employee_count") if isinstance(fscd.get("employee_count"), int) else None,
        homepage=choose("homepage", [("opendart", dart.get("homepage")), ("fsc", fscd.get("homepage"))]),
        fiscal_month=choose("fiscal_month", [("opendart", dart.get("fiscal_month")), ("fsc", fscd.get("fiscal_month"))]),
        main_business=_s(fscd.get("main_business")) or None,
        disclosures=dart.get("disclosures") or [],
        contracts=g2bd.get("contracts") or [],
    )

    profile.signals = _signals(profile, by)
    profile.conflicts = [Conflict(**conflict) for conflict in conflicts]
    for field_name, source in (
        ("nts_status", "nts"),
        ("nts_status_code", "nts"),
        ("tax_type", "nts"),
        ("closure_date", "nts"),
        ("corp_code", "opendart"),
        ("stock_code", "opendart"),
        ("industry", "fsc"),
        ("industry_code", "opendart"),
        ("employee_count", "fsc"),
        ("main_business", "fsc"),
    ):
        if field_name not in provenance and getattr(profile, field_name) not in (None, ""):
            provenance[field_name] = source
    profile.provenance = provenance
    profile.risk_flags = _risk_flags(profile, by)
    return profile


def _signals(profile: CompanyProfile, by: dict[str, SourceResult]) -> dict[str, Any]:
    dates = [d.rcept_dt for d in profile.disclosures if d.rcept_dt]
    contract_dates = [c.contract_date for c in profile.contracts if c.contract_date]
    amounts = [c.amount_krw for c in profile.contracts if isinstance(c.amount_krw, int)]
    window = (by.get("g2b").data.get("window") if "g2b" in by else None) or {}
    return {
        "last_disclosure_date": max(dates) if dates else None,
        "disclosures_returned": len(profile.disclosures),
        "last_contract_date": max(contract_dates) if contract_dates else None,
        "contracts_in_window": len(profile.contracts),
        "contract_amount_window_krw": sum(amounts) if amounts else 0,
        "contract_window": window,
        "sources_ok": sorted(by.keys()),
        "captured_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }


def _risk_flags(profile: CompanyProfile, by: dict[str, SourceResult]) -> list[str]:
    flags: list[str] = []
    if profile.nts_status_code == "03":
        flags.append("closed_business")
    elif profile.nts_status_code == "02":
        flags.append("suspended_business")
    if "nts" not in by:
        flags.append("nts_status_unverified")
    if not profile.corp_code:
        flags.append("dart_unlinked")
    if profile.conflicts:
        flags.append("source_disagreement")
    if not profile.name:
        flags.append("name_unavailable")
    return flags


def to_response(bundle: ProfileBundle, *, request_id: str, plan: Plan, demo: bool) -> CompanyResponse:
    assert bundle.profile is not None
    return CompanyResponse(data=bundle.profile, meta=bundle.meta(request_id=request_id, plan=plan, demo=demo))


def snapshot_from_profile(profile: CompanyProfile) -> dict[str, Any]:
    """The compact state a watch compares against on the next check."""
    return {
        "status": profile.nts_status or "",
        "status_code": profile.nts_status_code or "",
        "tax_type": profile.tax_type or "",
        "name": profile.name or "",
        "address": profile.address or "",
        "disclosure_ids": [d.rcept_no for d in profile.disclosures][:20],
        "contract_ids": [c.cntrct_no for c in profile.contracts][:20],
        "captured_at": now_iso(),
    }
