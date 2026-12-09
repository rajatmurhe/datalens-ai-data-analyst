"""FastAPI application factory."""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.config import Settings, get_settings
from app.core.session import SessionStore
from app.errors import NotFound, Unauthorized, install_error_handlers
from app.logging_setup import configure_logging, request_id_var

log = logging.getLogger("datalens")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)
    app = FastAPI(title="DataLens — AI Data Analyst", version="1.0.0",
                  docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.state.store = SessionStore(settings)
    app.state.settings = settings
    install_error_handlers(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["*"], allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        token = request_id_var.set(rid)
        start = time.perf_counter()
        try:
            path = request.url.path
            if (settings.app_api_key and request.method != "OPTIONS"
                    and path.startswith("/api") and path != "/api/health"
                    and not path.startswith(("/api/docs", "/api/openapi"))
                    and request.headers.get("x-api-key") != settings.app_api_key):
                from app.errors import _envelope  # local import to avoid a cycle at import time
                return _envelope(Unauthorized.code, "Missing or invalid X-API-Key header.", 401)
            response = await call_next(request)
            response.headers["X-Request-ID"] = rid
            if path.startswith("/api"):
                log.info("http_request", extra={
                    "method": request.method, "path": path, "status": response.status_code,
                    "ms": int((time.perf_counter() - start) * 1000)})
            return response
        finally:
            request_id_var.reset(token)

    app.include_router(router)

    dist = settings.static_dir
    if dist.exists() and (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                raise NotFound(f"No API route for /{path}.")
            candidate = (dist / path).resolve()
            if path and candidate.is_file() and dist.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    log.info("startup", extra={"mode": "llm" if settings.llm_enabled else "offline",
                               "provider": settings.llm_provider, "model": settings.model})
    return app


app = create_app()
