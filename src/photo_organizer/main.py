"""Local web application entrypoint for Photo Organizer (FastAPI + stdlib fallback, incl. /api/browse-folder)."""

from __future__ import annotations

import argparse
import asyncio
import http.server
import os
from typing import Any

from photo_organizer.api.stdlib_server import is_allowed_origin, make_stdlib_handler
from photo_organizer.config import OrganizerConfig
from photo_organizer.services.app_core import _ApiError, _LocalAppCore

_make_stdlib_handler = make_stdlib_handler
_is_allowed_origin = is_allowed_origin

try:
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from fastapi.staticfiles import StaticFiles

    FASTAPI_AVAILABLE = True
except ImportError:  # pragma: no cover
    FASTAPI_AVAILABLE = False


def create_app(cfg: OrganizerConfig | None = None) -> Any:
    """Create the FastAPI application with localhost origin/host protection."""
    resolved_cfg = cfg or OrganizerConfig()
    core = _LocalAppCore(resolved_cfg)
    if not FASTAPI_AVAILABLE:
        return core

    app = FastAPI(title="Photo Organizer", version="0.1.0")
    sse_subscribers: set[asyncio.Queue[str]] = set()
    static_dir = resolved_cfg.static_dir
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.middleware("http")
    async def _localhost_guard(request: Request, call_next: Any) -> Any:
        ok, msg = is_allowed_origin(
            request.method,
            request.headers.get("host", ""),
            request.headers.get("origin"),
        )
        if not ok:
            return JSONResponse({"detail": msg}, status_code=403)
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    from photo_organizer.api.ai_routes import register_ai_routes
    from photo_organizer.api.export_routes import register_export_routes
    from photo_organizer.api.health_routes import register_health_routes
    from photo_organizer.api.jobs_routes import register_jobs_routes
    from photo_organizer.api.media_routes import register_media_routes
    from photo_organizer.api.tree_routes import register_tree_routes

    register_health_routes(app, core, static_dir)
    register_jobs_routes(app, core, sse_subscribers)
    register_tree_routes(app, core)
    register_media_routes(app, core)
    register_export_routes(app, core)
    register_ai_routes(app, core)
    app.state.core = core
    return app


def _resolve_port(default_port: int) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--port", type=int, default=None)
    args, _ = parser.parse_known_args()
    if args.port is not None:
        return args.port
    env_port = os.environ.get("PORT")
    return int(env_port) if (env_port and env_port.isdigit()) else default_port


def run_server() -> None:
    """Start the local server bound strictly to 127.0.0.1."""
    cfg = OrganizerConfig()
    port = _resolve_port(cfg.port)
    if FASTAPI_AVAILABLE:
        try:
            import uvicorn  # type: ignore[import-not-found]

            uvicorn.run(create_app(cfg), host="127.0.0.1", port=port)
            return
        except ImportError:
            pass
    core = _LocalAppCore(cfg)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), make_stdlib_handler(core))
    print(f"Photo Organizer listening on http://127.0.0.1:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


__all__ = ["_ApiError", "_LocalAppCore", "_make_stdlib_handler", "create_app", "run_server"]

if __name__ == "__main__":  # pragma: no cover
    run_server()
