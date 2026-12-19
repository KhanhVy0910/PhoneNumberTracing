"""Shared pytest fixtures for PhoneScope unit and integration tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.database.database import create_tables, get_session_factory, init_engine
from app.main import create_app


@pytest.fixture()
def temp_settings(tmp_path: Path) -> Settings:
    db_file = tmp_path / "test_phonescope.db"
    return Settings(
        database_url=f"sqlite:///{db_file.as_posix()}",
        request_timeout_seconds=5.0,
        max_concurrent_sources=4,
        rate_limit_delay_seconds=0.0,
        respect_robots_txt=False,
        enable_mock_provider=False,
        google_cse_api_key="",
        google_cse_cx="",
        bing_search_api_key="",
        brave_search_api_key="",
        serper_api_key="",
        github_token="",
        stackexchange_key="",
        gemini_api_key="",
        gemini_model="gemini-3.5-flash-lite",
        enable_ai_analysis=True,
    )


@pytest.fixture()
def db_session(temp_settings: Settings):
    init_engine(temp_settings.database_url)
    create_tables()
    factory = get_session_factory()
    with factory() as session:
        yield session


@pytest.fixture()
def client(temp_settings: Settings):
    app = create_app(custom_settings=temp_settings)
    with TestClient(app) as test_client:
        yield test_client
