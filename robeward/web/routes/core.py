"""Home page, language switching and the client-side message catalog."""

from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse

from robeward import i18n
from robeward.i18n_js import JS_MESSAGES, JS_PLURALS
from robeward.web.app import LOCALE_COOKIE
from robeward.web.render import render

router = APIRouter()


def safe_next(url: str | None, default: str = "/") -> str:
    """Only allow local absolute paths as redirect targets."""
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return default


@router.get("/")
def home(request: Request):
    return render(request, "home.html")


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
