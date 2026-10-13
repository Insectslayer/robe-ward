"""Home page, language switching and the client-side message catalog."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse

from robeward import i18n, projector, sizes
from robeward.i18n_js import JS_MESSAGES, JS_PLURALS
from robeward.models import patterns as patterns_model
from robeward.models import tags as tags_model
from robeward.web.app import LOCALE_COOKIE
from robeward.web.deps import DB
from robeward.web.render import render

router = APIRouter()


def safe_next(url: str | None, default: str = "/") -> str:
    """Only allow local absolute paths as redirect targets."""
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return default


def app_version() -> str:
    try:
        return version("robeward")
    except PackageNotFoundError:
        return "dev"


@router.get("/")
def home(request: Request, conn: DB):
    # Temporary simple list; the library milestone replaces it with the grid.
    patterns = patterns_model.list_patterns(conn)
    ids = [p["id"] for p in patterns]
    return render(request, "home.html", {
        "patterns": patterns,
        "summaries": sizes.size_summaries(conn, ids),
        "tags": tags_model.tags_for_patterns(conn, ids),
    })


@router.get("/about")
def about(request: Request):
    proj = projector.status(request.app.state.config)
    license_text = None
    if proj.built and proj.has_license:
        try:
            license_text = (proj.directory / projector.LICENSE_FILE).read_text(
                encoding="utf-8", errors="replace")[:20000]
        except OSError:
            license_text = None
    return render(request, "about.html", {"version": app_version(), "projector": proj,
                                          "projector_license": license_text})


@router.post("/lang")
def set_language(lang: str = Form(...), next: str = Form("/")):
    resp = RedirectResponse(safe_next(next), status_code=303)
    if lang in i18n.available_locales():
        resp.set_cookie(LOCALE_COOKIE, lang, max_age=10 * 365 * 24 * 3600, samesite="lax")
    return resp


@router.get("/i18n/{locale}.json")
def js_catalog(locale: str):
    if locale not in i18n.available_locales():
        locale = i18n.DEFAULT_LOCALE
    return JSONResponse(i18n.js_catalog(locale, JS_MESSAGES, JS_PLURALS))
