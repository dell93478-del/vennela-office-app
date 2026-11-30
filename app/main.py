"""FastAPI app: Ravi's tool API, voice webhooks, office app."""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.middleware.sessions import SessionMiddleware

from app.api import agent as agent_api
from app.api import webhooks
from app.config import get_settings
from app.db.base import new_session
from app.web import brain_routes, customers, pages, register_routes

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("rto")

_SECRET_QS = re.compile(r"(secret=)[^&\s]*", re.I)


class RedactSecretFilter(logging.Filter):
    """Never write ?secret=... from webhook URLs into the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_SECRET_QS.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        return True


def install_log_redaction() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactSecretFilter) for f in access.filters):
        access.addFilter(RedactSecretFilter())


install_log_redaction()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    install_log_redaction()
    if settings.run_migrations:
        from app.db.migrate import upgrade_to_head

        upgrade_to_head()
    db = new_session()
    try:
        from app.domain.stages import ensure_service_types

        ensure_service_types(db)
    finally:
        db.close()
    if not settings.voice_tool_secret:
        log.warning("VOICE_TOOL_SECRET is not set: the tool API will reject every call")
    tasks = []
    if settings.reminder_scheduler:
        from app.messaging.scheduler import daily_loop, retry_loop

        tasks = [asyncio.create_task(daily_loop()), asyncio.create_task(retry_loop())]
    yield
    for task in tasks:
        task.cancel()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Vennela Associates — Ravi backend + office app", lifespan=lifespan)
    session_secret = settings.session_secret
    if not session_secret:
        log.warning("SESSION_SECRET is not set: using a random one (logins reset on restart)")
        session_secret = secrets.token_urlsafe(32)
    app.add_middleware(SessionMiddleware, secret_key=session_secret, same_site="lax",
                       https_only=settings.cookie_secure, max_age=settings.session_hours * 3600)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "web" / "static"), name="static")
    app.include_router(agent_api.router)
    app.include_router(webhooks.router)
    for r in (pages.router, customers.router, register_routes.router, brain_routes.router):
        app.include_router(r)

    from fastapi.exceptions import RequestValidationError
    from fastapi.exception_handlers import request_validation_exception_handler

    @app.exception_handler(RequestValidationError)
    async def form_errors(request, exc):
        if request.url.path.startswith(("/api/", "/webhooks/")) or request.method != "POST":
            return await request_validation_exception_handler(request, exc)
        from app.web.common import back, referer_path

        return back(request, referer_path(request), "Please fill in every box correctly and try again.", "warn")

    @app.get("/healthz")
    def healthz():
        db = new_session()
        try:
            db.execute(text("SELECT 1"))
        finally:
            db.close()
        return {"ok": True}

    return app


app = create_app()
