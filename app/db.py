"""SQLite persistence: API keys, watches, detected events, webhook deliveries.

SQLAlchemy 2.0 declarative models. The engine is created lazily so tests (and
the demo mode) can point the same process at an in-memory database.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker
from sqlalchemy.pool import StaticPool

from . import config


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


class Base(DeclarativeBase):
    pass


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("key"))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    prefix: Mapped[str] = mapped_column(String(16), index=True)
    label: Mapped[str] = mapped_column(String(120), default="")
    plan: Mapped[str] = mapped_column(String(16), default="free")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    quota_period: Mapped[str] = mapped_column(String(7), default="")
    quota_used: Mapped[int] = mapped_column(Integer, default=0)
    minute_window: Mapped[int] = mapped_column(Integer, default=0)
    minute_count: Mapped[int] = mapped_column(Integer, default=0)

    watches: Mapped[list["Watch"]] = relationship(back_populates="api_key")


class Watch(Base):
    __tablename__ = "watches"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("wch"))
    api_key_id: Mapped[str] = mapped_column(ForeignKey("api_keys.id"), index=True)
    biz_no: Mapped[str] = mapped_column(String(10), index=True)
    callback_url: Mapped[str] = mapped_column(String(500))
    events: Mapped[list] = mapped_column(JSON, default=list)
    secret: Mapped[str] = mapped_column(String(80))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)

    api_key: Mapped[ApiKey] = relationship(back_populates="watches")
    deliveries: Mapped[list["Delivery"]] = relationship(back_populates="watch")


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (UniqueConstraint("watch_id", "fingerprint", name="uq_event_watch_fingerprint"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("evt"))
    watch_id: Mapped[str] = mapped_column(ForeignKey("watches.id"), index=True)
    type: Mapped[str] = mapped_column(String(48), index=True)
    fingerprint: Mapped[str] = mapped_column(String(120))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Delivery(Base):
    __tablename__ = "deliveries"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("dlv"))
    watch_id: Mapped[str] = mapped_column(ForeignKey("watches.id"), index=True)
    event_id: Mapped[str] = mapped_column(String(32), index=True)
    event_type: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    response_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    watch: Mapped[Watch] = relationship(back_populates="deliveries")


class DartMap(Base):
    """business number -> OpenDART corp_code, verified once against DART."""

    __tablename__ = "dart_map"

    biz_no: Mapped[str] = mapped_column(String(10), primary_key=True)
    corp_code: Mapped[str] = mapped_column(String(8), index=True)
    corp_name: Mapped[str] = mapped_column(String(200), default="")
    source: Mapped[str] = mapped_column(String(16), default="manual")
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --------------------------------------------------------------------------- #
# Engine / session plumbing
# --------------------------------------------------------------------------- #
_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def configure_engine(url: str, **kwargs: Any) -> Engine:
    """(Re)create the engine. Used at startup and by tests."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    options: dict[str, Any] = {"future": True}
    if url.startswith("sqlite"):
        options["connect_args"] = {"check_same_thread": False}
        if ":memory:" in url or url in {"sqlite://", "sqlite:///"}:
            options["poolclass"] = StaticPool
    options.update(kwargs)
    _engine = create_engine(url, **options)
    _session_factory = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        configure_engine(config.database_url())
    assert _engine is not None
    return _engine


def session_factory() -> sessionmaker[Session]:
    get_engine()
    assert _session_factory is not None
    return _session_factory


def init_db() -> None:
    Base.metadata.create_all(get_engine())


@contextmanager
def session_scope() -> Iterator[Session]:
    session = session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request."""
    session = session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_database(url: str = "sqlite://") -> None:
    """Drop and recreate every table (tests and demo reset only)."""
    configure_engine(url)
    Base.metadata.drop_all(get_engine())
    Base.metadata.create_all(get_engine())
