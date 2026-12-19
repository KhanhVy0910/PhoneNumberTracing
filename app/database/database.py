"""SQLAlchemy engine and session factory for local SQLite storage."""

from __future__ import annotations

from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for PhoneScope SQLite models."""


_engine = None
_SessionLocal = None


def init_engine(database_url: str | None = None):
    """Initialize SQLAlchemy engine (creating parent data directory for SQLite)."""
    global _engine, _SessionLocal
    url = database_url or get_settings().database_url
    if url.startswith("sqlite:///"):
        db_path = url.replace("sqlite:///", "", 1)
        if db_path and db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    _engine = create_engine(url, connect_args=connect_args, future=True)
    _SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=_engine, future=True)
    return _engine


def get_engine():
    if _engine is None:
        return init_engine()
    return _engine


def get_session_factory():
    if _SessionLocal is None:
        init_engine()
    return _SessionLocal


def create_tables() -> None:
    """Create all database tables if they do not already exist and apply lightweight migrations."""
    from sqlalchemy import text

    from app.database import models  # noqa: F401

    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(search_results)")).fetchall()}
        if cols and "trace_type" not in cols:
            conn.execute(text("ALTER TABLE search_results ADD COLUMN trace_type VARCHAR(32) DEFAULT 'webpage'"))
        sess_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(search_sessions)")).fetchall()}
        if sess_cols and "ai_analysis_json" not in sess_cols:
            conn.execute(text("ALTER TABLE search_sessions ADD COLUMN ai_analysis_json TEXT"))


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    factory = get_session_factory()
    db = factory()
    try:
        yield db
    finally:
        db.close()
