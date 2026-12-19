"""FastAPI application factory and static single-page UI serving."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import document_search, facebook_ocr, health, search, sources
from app.config import Settings, get_settings
from app.core.document_search_service import DocumentSearchService
from app.core.facebook_ocr_service import FacebookOcrService
from app.core.search_engine import StaticSearchEngine
from app.database.database import create_tables, get_session_factory, init_engine
from app.utils.logging import setup_logging


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = custom_settings or get_settings()
    setup_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_engine(settings.database_url)
        create_tables()
        engine = StaticSearchEngine(settings=settings)
        with get_session_factory()() as db:
            engine.registry.sync_to_db(db)
        app.state.search_engine = engine
        app.state.document_search_service = DocumentSearchService(settings=settings)
        app.state.facebook_ocr_service = FacebookOcrService(settings=settings)
        yield

    app = FastAPI(
        title=settings.app_name,
        description=settings.app_subtitle,
        version=settings.app_version,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:8000", "http://localhost:8000"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(sources.router)
    app.include_router(search.router)
    app.include_router(document_search.router)
    app.include_router(facebook_ocr.router)

    frontend_dir = settings.frontend_dir
    if frontend_dir.exists():
        css_dir = frontend_dir / "css"
        js_dir = frontend_dir / "js"
        if css_dir.exists():
            app.mount("/css", StaticFiles(directory=str(css_dir)), name="css")
        if js_dir.exists():
            app.mount("/js", StaticFiles(directory=str(js_dir)), name="js")

        @app.get("/", include_in_schema=False)
        def serve_spa():
            return FileResponse(str(frontend_dir / "index.html"))

    return app


app = create_app()
