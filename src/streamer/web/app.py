"""Приложение FastAPI: защита, маршруты, раздача собранного интерфейса, ошибки в JSON."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from streamer import __version__, paths
from streamer.config import Settings
from streamer.db import Database
from streamer.events import EventBus
from streamer.web.security import Security, SecurityMiddleware

if TYPE_CHECKING:
    from streamer.assets.library import AssetLibrary
    from streamer.capture.manager import CaptureManager
    from streamer.clips.extractor import Extractor
    from streamer.render.jobs import JobQueue
    from streamer.render.service import RenderService

log = logging.getLogger(__name__)


@dataclass
class AppContext:
    db: Database
    settings: Settings
    bus: EventBus
    security: Security
    dev: bool = False
    web_dist: Path = field(default_factory=paths.web_dist_dir)
    channel_statuses: Callable[[], list[dict[str, Any]]] = lambda: []
    capture: CaptureManager | None = None
    extractor: Extractor | None = None
    clips_root: Path = field(default_factory=paths.clips_dir)
    jobs: JobQueue | None = None
    render: RenderService | None = None
    library: AssetLibrary | None = None


class AppError(Exception):
    """Ошибка API с кодом из общего списка (`dto.ErrorCode`)."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.status, self.code, self.message = status, code, message or code


def get_ctx(request: Request) -> AppContext:
    ctx: AppContext = request.app.state.ctx
    return ctx


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)


def create_app(ctx: AppContext) -> FastAPI:
    from streamer.web import (
        routes_channels,
        routes_clips,
        routes_internal,
        routes_jobs,
        routes_library,
        routes_settings,
        ws,
    )

    app = FastAPI(title="Streamer", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url="/api/openapi.json" if ctx.dev else None)
    app.state.ctx = ctx

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _error(422, "validation", str(exc.errors()[:5]))

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        return _error(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("необработанная ошибка: %s", exc)
        return _error(500, "internal", "Внутренняя ошибка, подробности в логе")

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"version": __version__, "dev": ctx.dev}

    app.include_router(routes_settings.router)
    app.include_router(routes_channels.router)
    app.include_router(routes_clips.router)
    app.include_router(routes_jobs.router)
    app.include_router(routes_library.router)
    app.include_router(routes_internal.router)
    app.include_router(ws.router)

    if not ctx.dev:
        _mount_spa(app, ctx.web_dist)

    app.add_middleware(SecurityMiddleware, security=ctx.security)
    return app


def _mount_spa(app: FastAPI, dist: Path) -> None:
    """Раздача SPA: файл из `dist`, иначе `index.html` (маршруты на стороне клиента)."""
    root = dist.resolve()

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> Response:
        if full_path.startswith(("api/", "ws")):
            return _error(404, "not_found", "Нет такого маршрута")
        index = root / "index.html"
        if not index.exists():
            return PlainTextResponse("Интерфейс не собран: npm --prefix web run build",
                                     status_code=503)
        candidate = (root / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": "no-store"})
