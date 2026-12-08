"""Run change detection for every active watch (cron entrypoint).

    python -m scripts.run_checks [--limit 100]

Exits non-zero only on a fatal error; individual watch failures are reported and
captured on the watch record instead of stopping the batch.

Schedule it every 15–60 minutes. On Render/Fly you can instead call
``POST /v1/admin/checks/run`` with the admin token from an external scheduler so
the cron run shares the web service's SQLite disk.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app import db, watches as watch_service  # noqa: E402
from app.http import UpstreamClient  # noqa: E402
from app.plans import get_plan  # noqa: E402
from app.webhook import WebhookSender  # noqa: E402


async def run(limit: int) -> dict:
    db.init_db()
    client = UpstreamClient()
    sender = WebhookSender()
    summary = {"checked": 0, "events": 0, "delivered": 0, "failed": 0, "errors": []}
    try:
        with db.session_scope() as session:
            rows = session.scalars(
                select(db.Watch)
                .where(db.Watch.active.is_(True))
                .order_by(db.Watch.last_checked_at.asc().nulls_first())
                .limit(limit)
            ).all()
            for watch in rows:
                plan = get_plan(watch.api_key.plan if watch.api_key else "free")
                try:
                    outcome = await watch_service.run_check(
                        session, watch, plan=plan, client=client, sender=sender
                    )
                except Exception as exc:  # noqa: BLE001 - one watch must not stop the batch
                    summary["errors"].append({"watch_id": watch.id, "error": type(exc).__name__})
                    continue
                summary["checked"] += 1
                summary["events"] += len(outcome.result.events)
                for delivery in outcome.result.deliveries:
                    if delivery.status == "delivered":
                        summary["delivered"] += 1
                    else:
                        summary["failed"] += 1
    finally:
        await client.aclose()
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="K-Company Graph 변경 감지 배치")
    parser.add_argument("--limit", type=int, default=200)
    args = parser.parse_args()
    summary = asyncio.run(run(args.limit))
    print(
        "checked={checked} events={events} delivered={delivered} failed={failed} errors={errors}".format(
            **summary
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
