"""Change detection between two snapshots of the same business number.

A watch is the product's reason to exist: the customer should learn that a
supplier 폐업했거나 새 공시/계약이 올라온 사실 without polling. The diff is pure
(set + scalar comparison), so it is cheap to reason about and test.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .schemas import ALL_EVENT_TYPES


@dataclass
class ChangeEvent:
    type: str
    fingerprint: str
    data: dict[str, Any] = field(default_factory=dict)

    def as_payload(self, *, watch_id: str, biz_no: str, company_name: str) -> dict[str, Any]:
        return {
            "type": self.type,
            "watch": {"id": watch_id, "biz_no": biz_no},
            "company": {"biz_no": biz_no, "name": company_name},
            "data": self.data,
        }


def detect_changes(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
    *,
    enabled: list[str] | tuple[str, ...] | None = None,
) -> list[ChangeEvent]:
    """Events for what changed since *previous*.

    An empty/absent previous snapshot is a baseline: the first look at a company
    must never fire six webhooks. Callers create the baseline when a watch is
    created, so only real transitions are announced.
    """
    if not previous:
        return []

    allowed = set(enabled or ALL_EVENT_TYPES)
    today = date.today().isoformat()
    events: list[ChangeEvent] = []

    def state_change(event_type: str, field_name: str, label: str) -> None:
        if event_type not in allowed:
            return
        before = str(previous.get(field_name) or "")
        after = str(current.get(field_name) or "")
        if before and after and before != after:
            events.append(
                ChangeEvent(
                    type=event_type,
                    fingerprint=f"{event_type}:{before}>{after}:{today}",
                    data={"field": label, "from": before, "to": after, "checked_at": today},
                )
            )

    state_change("company.status_changed", "status", "영업상태")
    state_change("company.tax_type_changed", "tax_type", "과세유형")
    state_change("company.name_changed", "name", "법인명")
    state_change("company.address_changed", "address", "소재지")

    previous_disclosures = set(previous.get("disclosure_ids") or [])
    if "disclosure.new" in allowed:
        for rcept_no in [d for d in current.get("disclosure_ids") or [] if d not in previous_disclosures][:10]:
            events.append(
                ChangeEvent(
                    type="disclosure.new",
                    fingerprint=f"disclosure.new:{rcept_no}",
                    data={"rcept_no": rcept_no, "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"},
                )
            )

    previous_contracts = set(previous.get("contract_ids") or [])
    if "contract.new" in allowed:
        for contract_no in [c for c in current.get("contract_ids") or [] if c not in previous_contracts][:10]:
            events.append(
                ChangeEvent(
                    type="contract.new",
                    fingerprint=f"contract.new:{contract_no}",
                    data={"cntrct_no": contract_no},
                )
            )

    return events


def merge_snapshots(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, Any]:
    """Keep a bounded, comparable memory of what was already announced."""
    base = dict(previous or {})
    base.update({k: v for k, v in current.items() if k not in {"disclosure_ids", "contract_ids"}})
    seen_disclosures = list(dict.fromkeys((current.get("disclosure_ids") or []) + (base.get("disclosure_ids") or [])))
    seen_contracts = list(dict.fromkeys((current.get("contract_ids") or []) + (base.get("contract_ids") or [])))
    base["disclosure_ids"] = seen_disclosures[:50]
    base["contract_ids"] = seen_contracts[:50]
    base["captured_at"] = current.get("captured_at") or base.get("captured_at")
    return base
