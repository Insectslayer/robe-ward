"""Jinja environment, Czech formatting filters and the ``render`` helper."""

from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from robeward import __version__, markdown
from robeward.web import flash

TEMPLATES_DIR = Path(__file__).parent / "templates"
NBSP = " "

FILE_KIND_LABELS = {
    "cover": "Náhled",
    "instructions": "Návod",
    "pattern": "Střih",
    "other": "Ostatní",
}
TAG_KIND_LABELS = {
    "garment_type": "Typ oděvu",
    "audience": "Pro koho",
    "fabric": "Látky",
    "general": "Štítky",
}


def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


# --- formatting -------------------------------------------------------------------------------


def fmt_num(value: float | int | None, decimals: int | None = None) -> str:
    """Czech number formatting: decimal comma, non-breaking space as thousands separator."""
    if value is None:
        return ""
    if decimals is None:
        decimals = 0 if float(value).is_integer() else 1
    text = f"{value:,.{decimals}f}"
    return text.replace(",", NBSP).replace(".", ",")


def _parse(value: str | datetime | None) -> datetime | None:
    if value is None or value == "":
        return None
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return dt.astimezone() if dt.tzinfo else dt


def fmt_date(value: str | datetime | None) -> str:
    dt = _parse(value)
    return f"{dt.day}. {dt.month}. {dt.year}" if dt else ""


def fmt_datetime(value: str | datetime | None) -> str:
    dt = _parse(value)
    return f"{dt.day}. {dt.month}. {dt.year} {dt:%H:%M}" if dt else ""


def fmt_si(value: float | int | None, unit: str, decimals: int | None = None) -> str:
    if value is None:
        return ""
    return f"{fmt_num(value, decimals)}{NBSP}{unit}"


def fmt_filesize(size: int | None) -> str:
    if size is None:
        return ""
    if size < 1024:
        return f"{size}{NBSP}B"
    for unit in ("kB", "MB", "GB"):
        size /= 1024
        if size < 1024 or unit == "GB":
            return f"{fmt_num(size, 0 if size >= 100 else 1)}{NBSP}{unit}"
    return ""


def plural(n: int, one: str, few: str, many: str) -> str:
    """Czech plural form: 1 vzor, 2–4 vzory, 0/5+ vzorů. Returns "<n> <word>"."""
    n_abs = abs(n)
    word = one if n_abs == 1 else few if 2 <= n_abs <= 4 else many
    return f"{n}{NBSP}{word}"


def file_kind(kind: str) -> str:
    return FILE_KIND_LABELS.get(kind, kind)


def tag_kind(kind: str) -> str:
    return TAG_KIND_LABELS.get(kind, kind)


def _make_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(
        num=fmt_num,
        date=fmt_date,
        datetime=fmt_datetime,
        si=fmt_si,
        filesize=fmt_filesize,
        file_kind=file_kind,
        tag_kind=tag_kind,
        markdown=markdown.render,
    )
    env.globals.update(plural=plural, version=__version__, FILE_KIND_LABELS=FILE_KIND_LABELS,
                       TAG_KIND_LABELS=TAG_KIND_LABELS)
    return env


env = _make_env()


def render(
    request: Request,
    template: str,
    ctx: dict[str, Any] | None = None,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """Render ``template`` with ``ctx``; consumes a pending flash message."""
    context = {"request": request, "htmx": is_htmx(request)}
    message = flash.pop(request)
    context["flash"] = message
    context.update(ctx or {})
    html = env.get_template(template).render(context)
    response = HTMLResponse(html, status_code=status_code, headers=headers)
    if message is not None:
        flash.clear(response)
    return response
