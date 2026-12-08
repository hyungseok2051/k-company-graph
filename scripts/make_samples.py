"""Generate the sample payloads in samples/ (demo fixtures, no real company data)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app import db, security  # noqa: E402
from app.http import UpstreamClient  # noqa: E402
from app.main import create_app  # noqa: E402
from app.webhook import WebhookSender  # noqa: E402
from tests.helpers import BIZ_NO, FakeWorld  # noqa: E402


def main() -> int:
    os.environ.setdefault("OPENDART_API_KEY", "sample-opendart-key-000000000000000000")
    os.environ.setdefault("DATA_GO_KR_API_KEY", "sample-data-go-kr-key")
    world = FakeWorld()
    db.reset_database("sqlite://")
    app = create_app(
        upstream=UpstreamClient(transport=world.transport()),
        sender=WebhookSender(transport=world.webhook_transport()),
        init_database=False,
    )
    out = ROOT / "samples"
    out.mkdir(exist_ok=True)

    with TestClient(app) as client:
        with db.session_scope() as session:
            _, key = security.create_api_key(session, label="sample", plan="starter")
            session.add(db.DartMap(biz_no=BIZ_NO, corp_code="00123456", corp_name="(주)한빛테크", source="sample"))
        auth = {"X-API-Key": key}

        company = client.get(f"/v1/companies/{BIZ_NO}", headers=auth).json()
        _write(out / "company.json", company)

        watch = client.post(
            "/v1/watches",
            json={"biz_no": BIZ_NO, "callback_url": "https://hooks.example.com/kcg"},
            headers=auth,
        ).json()
        watch_for_sample = dict(watch)
        watch_for_sample["secret"] = "whsec_REPLACE_WITH_YOUR_OWN_SECRET"
        _write(out / "watch_created.json", watch_for_sample)

        world.nts_status = "폐업"
        world.nts_status_code = "03"
        world.disclosures.insert(
            0,
            {
                "corp_cls": "E",
                "corp_name": "(주)한빛테크",
                "corp_code": "00123456",
                "stock_code": "",
                "report_nm": "주요사항보고서(회생절차개시신청)",
                "rcept_no": "20261208000999",
                "flr_nm": "(주)한빛테크",
                "rcept_dt": "20261208",
                "rm": "",
            },
        )
        check = client.post(f"/v1/watches/{watch['id']}/check", headers=auth).json()
        _write(out / "watch_check.json", check)

        request = world.webhook_requests[-1]
        _write(
            out / "webhook_event.json",
            {
                "_headers": {
                    "X-KCG-Event": request.headers["X-KCG-Event"],
                    "X-KCG-Delivery": request.headers["X-KCG-Delivery"],
                    "X-KCG-Signature": request.headers["X-KCG-Signature"],
                },
                "_body": json.loads(request.content),
            },
        )

        error = client.get("/v1/companies/123-45-67890", headers=auth).json()
        _write(out / "error_invalid_biz_no.json", error)

    print("samples written to", out)
    return 0


def _write(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
