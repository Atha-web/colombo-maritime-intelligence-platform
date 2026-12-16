"""FastAPI application: public, read-only API for Colombo vessel tracking and port-call prediction."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.config import get_settings
from app.db import init_db
from app.middleware import RateLimitMiddleware, SecurityHeadersMiddleware
from app.routers import insights, port, system, vessels
from app.worker import configure_logging, run_runtime

log = logging.getLogger("api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    init_db()
    settings = get_settings()
    stop = asyncio.Event()
    task = None
    if settings.embedded_worker:
        task = asyncio.create_task(run_runtime(stop), name="embedded-runtime")
    try:
        yield
    finally:
        stop.set()
        if task:
            try:
                await asyncio.wait_for(task, timeout=15)
            except Exception:  # noqa: BLE001 - timeout or worker error: stop waiting and cancel
                task.cancel()


def create_app() -> FastAPI:
    settings = get_settings()
    prod = settings.app_env == "production"
    app = FastAPI(
        title="Colombo Maritime Intelligence API", version=__version__, lifespan=lifespan,
        description="Public, read-only API for vessel search, tracking and Colombo port-call prediction. "
                    "Every operational value carries a provenance label (AIS REPORTED, OFFICIAL PORT DATA, "
                    "INFERRED FROM AIS, PLATFORM ESTIMATE). Not for navigation.",
        docs_url="/docs", redoc_url=None, openapi_url="/openapi.json")
    # Order matters: last added runs first.
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=False,
                       allow_methods=["GET", "OPTIONS"], allow_headers=["*"], max_age=600)
    app.include_router(system.router)
    app.include_router(vessels.router)
    app.include_router(port.router)
    app.include_router(insights.router)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):  # noqa: ARG001
        log.exception("Unhandled error on %s", request.url.path)
        detail = "Internal server error" if prod else f"{type(exc).__name__}: {exc}"
        return JSONResponse({"detail": detail}, status_code=500)

    return app


app = create_app()
