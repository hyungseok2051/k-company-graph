from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import cache, db, security  # noqa: E402
from app.http import UpstreamClient  # noqa: E402
from app.main import create_app  # noqa: E402
from app.webhook import WebhookSender  # noqa: E402
from tests.helpers import FakeWorld  # noqa: E402

ENV_PREFIXES = ("KCG_", "OPENDART_", "DATA_GO_KR_")


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """No ambient keys or toggles: every test states what it needs."""
    import os

    for name in list(os.environ):
        if name.startswith(ENV_PREFIXES):
            monkeypatch.delenv(name, raising=False)
    cache.reset_all()
    from app import dart_index

    dart_index.reset_index()
    yield
    cache.reset_all()
    dart_index.reset_index()


@pytest.fixture(autouse=True)
def isolated_cache_dir(monkeypatch, tmp_path):
    """Keep downloaded reference data out of the repository during tests."""
    monkeypatch.setenv("KCG_CACHE_DIR", str(tmp_path / "kcg-cache"))


@pytest.fixture
def world() -> FakeWorld:
    return FakeWorld()


@pytest.fixture
def app(world):
    db.reset_database("sqlite://")
    application = create_app(
        upstream=UpstreamClient(transport=world.transport()),
        sender=WebhookSender(transport=world.webhook_transport()),
        init_database=False,
    )
    yield application


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def make_key(app):
    def _make(plan: str = "starter", label: str = "test"):
        with db.session_scope() as session:
            row, full = security.create_api_key(session, label=label, plan=plan)
            key_id = row.id
        return full, key_id

    return _make


@pytest.fixture
def api_key(make_key):
    full, _ = make_key("starter")
    return full


@pytest.fixture
def auth(api_key):
    return {"X-API-Key": api_key}


@pytest.fixture
def admin_headers(monkeypatch):
    monkeypatch.setenv("KCG_ADMIN_TOKEN", "admin-token-for-tests")
    return {"X-Admin-Token": "admin-token-for-tests"}


@pytest.fixture
def live_keys(monkeypatch):
    """Real-looking keys, used to prove nothing leaks them."""
    monkeypatch.setenv("OPENDART_API_KEY", "0123456789abcdef0123456789abcdef01234567")
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "Zx9QwErTyUiOpAsDfGhJkLzXcVbNmQwErTyUiOpAsDfGhJkLzXcVbNmQ%3D%3D")
    return {
        "opendart": "0123456789abcdef0123456789abcdef01234567",
        "data_go_kr": "Zx9QwErTyUiOpAsDfGhJkLzXcVbNmQwErTyUiOpAsDfGhJkLzXcVbNmQ%3D%3D",
    }


@pytest.fixture
def upstream_keys(monkeypatch):
    """Dummy keys so adapters actually call the (mocked) upstreams."""
    monkeypatch.setenv("OPENDART_API_KEY", "test-opendart-key-000000000000000000")
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "test-data-go-kr-key")
    from app import dart_index

    dart_index.reset_index()
    yield
    dart_index.reset_index()


@pytest.fixture
def dart_map(app):
    """A pre-verified business number -> DART corp_code mapping."""
    from tests.helpers import BIZ_NO

    with db.session_scope() as session:
        session.add(
            db.DartMap(biz_no=BIZ_NO, corp_code="00123456", corp_name="(주)한빛테크", source="test")
        )
