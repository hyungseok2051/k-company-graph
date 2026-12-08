"""Nothing secret may leak: not in responses, logs, errors, files or the DB."""

from __future__ import annotations

import io
import logging
import re
from pathlib import Path

import pytest

from app import config, redact
from tests.helpers import BIZ_NO

ROOT = Path(__file__).resolve().parents[1]


def test_api_keys_never_appear_in_success_responses(client, auth, upstream_keys, dart_map, live_keys):
    response = client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert response.status_code == 200
    text = response.text
    for secret in live_keys.values():
        assert secret not in text
    assert "serviceKey" not in text
    assert "crtfc_key" not in text
    header_blob = "\n".join(f"{k}: {v}" for k, v in response.headers.items())
    for secret in live_keys.values():
        assert secret not in header_blob


def test_api_keys_never_appear_in_error_details(client, auth, upstream_keys, dart_map, live_keys, world):
    world.fail["fsc"] = "500"
    response = client.get(f"/v1/companies/{BIZ_NO}", headers=auth)
    assert response.status_code == 200
    for secret in live_keys.values():
        assert secret not in response.text

    world.fail["opendart"] = "500"
    detail = client.get(f"/v1/companies/{BIZ_NO}/disclosures", headers=auth)
    for secret in live_keys.values():
        assert secret not in detail.text


def test_health_and_openapi_do_not_expose_keys(client, live_keys):
    for path in ("/health", "/openapi.json", "/v1/sources", "/v1/plans"):
        body = client.get(path).text
        for secret in live_keys.values():
            assert secret not in body


def test_redactor_masks_dart_and_datagokr_urls(live_keys):
    message = (
        "GET https://opendart.fss.or.kr/api/company.json?corp_code=00123456"
        f"&crtfc_key={live_keys['opendart']} failed; "
        f"https://api.odcloud.kr/api/x?serviceKey={live_keys['data_go_kr']}"
    )
    cleaned = redact.redact(message)
    assert live_keys["opendart"] not in cleaned
    assert live_keys["data_go_kr"] not in cleaned
    assert "***" in cleaned
    assert "opendart.fss.or.kr" in cleaned  # host stays usable for debugging


def test_logging_filter_masks_secrets(live_keys):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(redact.RedactingFilter())
    logger = logging.getLogger("kcg-secret-test")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        logger.info("calling crtfc_key=%s", live_keys["opendart"])
        logger.info("raw %s", live_keys["data_go_kr"])
    finally:
        logger.removeHandler(handler)
    output = stream.getvalue()
    assert live_keys["opendart"] not in output
    assert live_keys["data_go_kr"] not in output
    assert "***" in output


def test_secret_helper_returns_only_configured_values(monkeypatch):
    monkeypatch.setenv("OPENDART_API_KEY", "k" * 40)
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "")
    assert config.secret_values() == ["k" * 40]


def test_no_hardcoded_secrets_in_application_source():
    patterns = [
        re.compile(r"[0-9a-f]{40}"),  # OpenDART key shape
        re.compile(r"(?i)(crtfc_key|servicekey)\s*=\s*[\"'][^\"']{10,}"),
    ]
    offenders = []
    for path in (ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for pattern in patterns:
            if pattern.search(text):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_env_example_ships_no_secrets():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    checked = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        if name.endswith(("_API_KEY", "_TOKEN", "_SECRET")):
            checked += 1
            assert value == "", f"{name} has a value in .env.example"
    assert checked >= 3  # OPENDART_API_KEY, DATA_GO_KR_API_KEY, KCG_ADMIN_TOKEN


def test_env_files_are_gitignored():
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in (line.strip() for line in gitignore)
    assert not (ROOT / ".env").exists()


def test_database_never_stores_a_plaintext_key(client, make_key):
    from app import db
    from sqlalchemy import select

    key, key_id = make_key("pro")
    with db.session_scope() as session:
        rows = session.scalars(select(db.ApiKey)).all()
        blob = " ".join(f"{row.key_hash} {row.prefix} {row.label}" for row in rows)
        assert key not in blob
        assert session.get(db.ApiKey, key_id).key_hash != key


def test_error_body_carries_request_id_but_no_internals(client, auth, upstream_keys):
    response = client.get("/v1/companies/123-45-67890", headers=auth)
    body = response.json()
    assert body["request_id"].startswith("req_")
    assert response.headers["X-Request-Id"] == body["request_id"]
    assert "Traceback" not in response.text
