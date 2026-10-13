"""Template environment and the `render()` helper used by all routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates
from starlette.responses import HTMLResponse

from robeward import i18n
from robeward.i18n_js import JS_MESSAGES, JS_PLURALS
from robeward.web import flash

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def make_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=TEMPLATES_DIR)
    env = templates.env
    env.trim_blocks = True
    env.lstrip_blocks = True
    i18n.install_jinja(env)
    from robeward.web import template_helpers

    template_helpers.install(env)
    return templates


def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


def render(request: Request, template: str, context: dict[str, Any] | None = None,
           status_code: int = 200, headers: dict[str, str] | None = None) -> HTMLResponse:
    """Render a template with the common context.

    Full pages extend base.html; partials (templates/partials/…) are rendered on their
    own. Routes decide which to render, typically via `is_htmx(request)`.
    """
    ctx: dict[str, Any] = {
        "request": request,
        "config": request.app.state.config,
        "locale": i18n.get_locale(),
        "available_locales": i18n.available_locales(),
        "is_htmx": is_htmx(request),
        "js_catalog": i18n.js_catalog(i18n.get_locale(), JS_MESSAGES, JS_PLURALS),
    }
    if context:
        ctx.update(context)
    # One-shot flash (robeward.web.flash): shown and cleared by the next full page.
    pending = None if ctx["is_htmx"] else flash.peek(request)
    ctx.setdefault("flash", pending)
    response = request.app.state.templates.TemplateResponse(
        request, template, ctx, status_code=status_code, headers=headers
    )
    if pending:
        flash.clear(response)
    return response
