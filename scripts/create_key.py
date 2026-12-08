"""Create an API key in the local database (put it in your vault, it is shown once).

Usage:
    python -m scripts.create_key --plan starter --label acme-prod
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db, security  # noqa: E402
from app.plans import PLANS  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="K-Company Graph API 키 발급")
    parser.add_argument("--plan", default="free", choices=sorted(PLANS))
    parser.add_argument("--label", default="")
    args = parser.parse_args()

    db.init_db()
    with db.session_scope() as session:
        row, full = security.create_api_key(session, label=args.label, plan=args.plan)
        print("API key (shown once):", full)
        print("key id:", row.id, "| prefix:", row.prefix, "| plan:", row.plan)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
