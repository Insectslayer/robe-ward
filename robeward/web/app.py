"""FastAPI application factory, security/locale middleware and router registration."""

from __future__ import annotations

import ipaddress
import logging
import socket
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse

from robeward import i18n
from robeward.config import Config
from robeward.db import init_db
from robeward.web.render import make_templates

log = logging.getLogger(__name__)

PACKAGE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = PACKAGE_DIR / "static"
LOCALE_COOKIE = "rw_lang"

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "connect-src 'self'",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'self'",
])

SECURITY_HEADERS = [
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    # Not "no-referrer": with it, browsers send `Origin: null` on form POSTs, which the
    # CSRF check must reject. "same-origin" still never leaks URLs to other sites.
    (b"referrer-policy", b"same-origin"),
    (b"x-frame-options", b"SAMEORIGIN"),
]


def _local_hostnames(config: Config) -> set[str]:
    names = {"localhost", "localhost.localdomain"}
    try:
        hn = socket.gethostname().lower()
        names |= {hn, f"{hn}.local", hn.split(".")[0], f"{hn.split('.')[0]}.local"}
    except OSError:
        pass
    names |= {_split_host(h) for h in config.allowed_hosts}  # "nas.local:8765" works too
    if config.host not in ("0.0.0.0", "::", ""):
        names.add(config.host.lower())
    return names


def _split_host(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):  # [::1]:8765
        return host[1:host.find("]")]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


class SecurityLocaleMiddleware:
    """Pure ASGI middleware:

    - rejects Host headers that aren't IP literals or known local names (DNS rebinding);
    - rejects cross-origin unsafe requests by comparing Origin with Host (CSRF);
    - negotiates the request locale and sets it in the i18n context variable;
    - adds security headers (CSP etc.) to every response.
    """

    def __init__(self, app, config: Config):
        self.app = app
        self.config = config
        self.allowed = _local_hostnames(config)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        host_header = headers.get("host", "")
        host = _split_host(host_header)
        if not (host in self.allowed or _is_ip(host)):
            resp = PlainTextResponse("Invalid Host header", status_code=400)
            return await resp(scope, receive, send)

        if scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            origin = headers.get("origin")
            if origin is not None and (origin == "null"
                                       or urlsplit(origin).netloc.lower()
                                       != host_header.lower()):
                resp = PlainTextResponse("Cross-origin request blocked", status_code=403)
                return await resp(scope, receive, send)
            sec_site = headers.get("sec-fetch-site")
            if sec_site and sec_site not in ("same-origin", "none"):
                resp = PlainTextResponse("Cross-site request blocked", status_code=403)
                return await resp(scope, receive, send)

        cookie_locale = None
        for part in headers.get("cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == LOCALE_COOKIE:
                cookie_locale = value
        locale = i18n.negotiate(self.config.language, cookie_locale,
                                headers.get("accept-language"))
        token = i18n.set_locale(locale)
        scope.setdefault("state", {})["locale"] = locale

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                existing = {k.lower() for k, _ in message.get("headers", [])}
                extra = [(k, v) for k, v in SECURITY_HEADERS if k not in existing]
                message["headers"] = list(message.get("headers", [])) + extra
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            i18n._current.reset(token)


def create_app(config: Config) -> FastAPI:
    config.ensure_dirs()
    i18n.enable_pseudo_locale(config.pseudo_locale)
    from robeward import search

    conn = init_db(config.db_path)
    try:
        if search.sync_index_locale(conn, config):
            log.info("Rebuilt the search index")
    finally:
        conn.close()

    from robeward import maintenance

    maintenance.on_startup(config)

    # Zero egress: FastAPI's built-in OpenTelemetry instrumentation is switched off
    # explicitly so no environment variable can turn on exporting.
    telemetry_off = {"tracing": False, "metrics": False, "logs": False,
                     "operation_spans": False, "auto_configure": False}
    app = FastAPI(title="Robe Ward", docs_url=None, redoc_url=None, openapi_url=None,
                  telemetry=telemetry_off)
    app.state.config = config
    app.state.templates = make_templates()

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    from robeward.web.routes import ROUTERS

    for router in ROUTERS:
        app.include_router(router)

    app.add_middleware(SecurityLocaleMiddleware, config=config)
    return app
