"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _get_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _get_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    """Central runtime configuration for PhoneScope."""

    app_name: str = "PhoneScope"
    app_subtitle: str = "Local Phone OSINT & Exposure Scanner"
    app_version: str = "1.0.0"
    host: str = os.getenv("APP_HOST", "127.0.0.1")
    port: int = _get_int("APP_PORT", 8000)
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    database_url: str = os.getenv(
        "DATABASE_URL", f"sqlite:///{(BASE_DIR / 'data' / 'phonescope.db').as_posix()}"
    )
    default_region: str = os.getenv("DEFAULT_REGION", "VN")
    request_timeout_seconds: float = _get_float("REQUEST_TIMEOUT_SECONDS", 12.0)
    max_concurrent_sources: int = _get_int("MAX_CONCURRENT_SOURCES", 6)
    rate_limit_delay_seconds: float = _get_float("RATE_LIMIT_DELAY_SECONDS", 0.35)
    respect_robots_txt: bool = _get_bool("RESPECT_ROBOTS_TXT", True)
    store_plaintext_phone: bool = _get_bool("STORE_PLAINTEXT_PHONE", False)

    # Optional provider credentials
    google_cse_api_key: str = os.getenv("GOOGLE_CSE_API_KEY", "").strip()
    google_cse_cx: str = os.getenv("GOOGLE_CSE_CX", "").strip()
    bing_search_api_key: str = os.getenv("BING_SEARCH_API_KEY", "").strip()
    brave_search_api_key: str = os.getenv("BRAVE_SEARCH_API_KEY", "").strip()
    serper_api_key: str = os.getenv("SERPER_API_KEY", "").strip()
    github_token: str = os.getenv("GITHUB_TOKEN", "").strip()
    stackexchange_key: str = os.getenv("STACKEXCHANGE_KEY", "").strip()

    # Optional Gemini AI Analysis Layer
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    enable_ai_analysis: bool = _get_bool("ENABLE_AI_ANALYSIS", True)
    ai_timeout_seconds: float = _get_float("AI_TIMEOUT_SECONDS", 25.0)

    enable_mock_provider: bool = _get_bool("ENABLE_MOCK_PROVIDER", False)

    # Facebook-only Image OCR & Text Matching
    enable_facebook_ocr: bool = _get_bool("ENABLE_FACEBOOK_OCR", True)
    facebook_ocr_max_images: int = _get_int("FACEBOOK_OCR_MAX_IMAGES", 4)
    facebook_ocr_timeout_seconds: float = _get_float("FACEBOOK_OCR_TIMEOUT_SECONDS", 12.0)
    facebook_ocr_max_image_bytes: int = _get_int("FACEBOOK_OCR_MAX_IMAGE_BYTES", 5 * 1024 * 1024)
    facebook_ocr_lang: str = os.getenv("FACEBOOK_OCR_LANG", "vi").strip() or "vi"

    user_agent: str = (
        "PhoneScope/1.0 (Local Static Phone OSINT Research; +https://127.0.0.1)"
    )
    browser_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    sources_config_path: Path = BASE_DIR / "config" / "sources.json"
    frontend_dir: Path = BASE_DIR / "frontend"
    data_dir: Path = BASE_DIR / "data"


def get_settings() -> Settings:
    """Return a fresh Settings snapshot reflecting current environment."""
    return Settings(
        host=os.getenv("APP_HOST", "127.0.0.1"),
        port=_get_int("APP_PORT", 8000),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        database_url=os.getenv(
            "DATABASE_URL",
            f"sqlite:///{(BASE_DIR / 'data' / 'phonescope.db').as_posix()}",
        ),
        default_region=os.getenv("DEFAULT_REGION", "VN"),
        request_timeout_seconds=_get_float("REQUEST_TIMEOUT_SECONDS", 12.0),
        max_concurrent_sources=_get_int("MAX_CONCURRENT_SOURCES", 6),
        rate_limit_delay_seconds=_get_float("RATE_LIMIT_DELAY_SECONDS", 0.35),
        respect_robots_txt=_get_bool("RESPECT_ROBOTS_TXT", True),
        store_plaintext_phone=_get_bool("STORE_PLAINTEXT_PHONE", False),
        google_cse_api_key=os.getenv("GOOGLE_CSE_API_KEY", "").strip(),
        google_cse_cx=os.getenv("GOOGLE_CSE_CX", "").strip(),
        bing_search_api_key=os.getenv("BING_SEARCH_API_KEY", "").strip(),
        brave_search_api_key=os.getenv("BRAVE_SEARCH_API_KEY", "").strip(),
        serper_api_key=os.getenv("SERPER_API_KEY", "").strip(),
        github_token=os.getenv("GITHUB_TOKEN", "").strip(),
        stackexchange_key=os.getenv("STACKEXCHANGE_KEY", "").strip(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite",
        enable_ai_analysis=_get_bool("ENABLE_AI_ANALYSIS", True),
        ai_timeout_seconds=_get_float("AI_TIMEOUT_SECONDS", 25.0),
        enable_mock_provider=_get_bool("ENABLE_MOCK_PROVIDER", False),
        enable_facebook_ocr=_get_bool("ENABLE_FACEBOOK_OCR", True),
        facebook_ocr_max_images=_get_int("FACEBOOK_OCR_MAX_IMAGES", 4),
        facebook_ocr_timeout_seconds=_get_float("FACEBOOK_OCR_TIMEOUT_SECONDS", 12.0),
        facebook_ocr_max_image_bytes=_get_int("FACEBOOK_OCR_MAX_IMAGE_BYTES", 5 * 1024 * 1024),
        facebook_ocr_lang=os.getenv("FACEBOOK_OCR_LANG", "vi").strip() or "vi",
    )
