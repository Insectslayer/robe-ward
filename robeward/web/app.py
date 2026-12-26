"""FastAPI application factory."""

import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from robeward import maintenance
from robeward.config import Config
from robeward.web.middleware import (
    BodyLimitMiddleware,
    HostOriginMiddleware,
    SecurityHeadersMiddleware,
)
from robeward.web.render import render
from robeward.web.routes import ROUTERS

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

ERROR_TEXTS = {
    404: "Stránka nebo soubor nebyl nalezen.",
    405: "Tato akce není povolena.",
    409: "Záznam se mezitím změnil.",
    413: "Soubor je příliš velký.",
}


class RevalidatedStaticFiles(StaticFiles):
    """Static files that browsers revalidate (ETag, 304) instead of guessing how long to cache."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(config: Config) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        maintenance.startup(config)
        yield

    # On Windows the registry can map these to text/plain; with nosniff, browsers then refuse
    # to run the scripts.
    for ext in (".js", ".mjs"):
        mimetypes.add_type("text/javascript", ext)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.config = config

    app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")
    for router in ROUTERS:
        app.include_router(router)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        accepts_html = "text/html" in request.headers.get("accept", "")
        text = exc.detail if isinstance(exc.detail, str) and exc.detail not in (
            "Not Found", "Method Not Allowed") else ERROR_TEXTS.get(exc.status_code, "Chyba.")
        if accepts_html:
            return render(request, "error.html", {"status": exc.status_code, "message": text},
                          status_code=exc.status_code)
        return PlainTextResponse(text, status_code=exc.status_code)

    # Order: the last added middleware runs first.
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(BodyLimitMiddleware, max_bytes=config.max_upload_bytes)
    app.add_middleware(HostOriginMiddleware, allowed_hosts=config.allowed_hosts)
    return app
