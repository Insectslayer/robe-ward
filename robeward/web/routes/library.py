"""The library (home page): card grid with search, filters, sort and infinite scroll.

One URL serves three renderings:
- a full page (normal navigation, no JS, htmx history restore);
- `partials/library_results.html` for htmx requests from the search box, sort and filter
  form (swapped into #library-results, the URL is pushed);
- `partials/library_cards.html` for htmx requests of later pages (infinite scroll: the
  "load more" sentinel is replaced by the next cards and a new sentinel).
"""

from __future__ import annotations

import sqlite3
from urllib.parse import urlencode

from fastapi import APIRouter, Request

from robeward import library, sizes
from robeward.models import tags as tags_model
from robeward.web.deps import DB
from robeward.web.render import is_htmx, render

router = APIRouter()

# Measurement types shown without opening "More measurements".
PRIMARY_MEASUREMENTS = ("height", "bust", "waist", "hip")


def _url(params: list[tuple[str, str]]) -> str:
    return "/?" + urlencode(params) if params else "/"


def _facet_options(conn: sqlite3.Connection, kind: str, selected: list[int],
                   usage: dict[int, int]) -> list[dict]:
    """Visible tags of a kind that are in use or selected, with their usage count."""
    out = []
    for tag in tags_model.list_tags(conn, kind):
        count = usage.get(tag["id"], 0)
        if count or tag["id"] in selected:
            out.append({**tag, "count": count, "checked": tag["id"] in selected})
    return out


def _sidebar_context(conn: sqlite3.Connection, f: library.LibraryFilters) -> dict:
    usage = dict(library.tag_usage(conn))
    systems = sizes.list_systems(conn)
    mtypes = [m for m in sizes.list_measurement_types(conn) if m["is_filterable"]]
    for m in mtypes:
        m["value"] = f.measurements.get(m["id"])
        m["primary"] = m["slug"] in PRIMARY_MEASUREMENTS
    return {
        "garment_options": _facet_options(conn, "garment_type", f.garment_types, usage),
        "audience_options": _facet_options(conn, "audience", f.audiences, usage),
        "tag_options": _facet_options(conn, "general", f.tags, usage),
        "systems": systems,
        "primary_measurements": [m for m in mtypes if m["primary"]],
        "more_measurements": [m for m in mtypes if not m["primary"]],
        "more_measurements_open": any(m["value"] for m in mtypes if not m["primary"]),
        "sorts": [(key, label) for key, (label, _order) in library.SORTS.items()],
    }


def _results_context(conn: sqlite3.Connection, f: library.LibraryFilters) -> dict:
    result = library.query(conn, f)
    ids = [p["id"] for p in result.patterns]
    return {
        "result": result,
        "tags": tags_model.tags_for_patterns(conn, ids),
        "summaries": sizes.size_summaries(conn, ids),
        "next_url": _url(f.to_params(page=f.page + 1)) if result.has_more else None,
        "prev_url": _url(f.to_params(page=f.page - 1)) if f.page > 1 else None,
        "clear_url": _url(library.LibraryFilters(sort=f.sort).to_params()),
        "no_chart_url": _url(f.to_params(no_chart=True, page=1)),
        "fit_url": _url(f.to_params(no_chart=False, fit=True, page=1)),
        "library_empty": not result.total and library.library_is_empty(conn),
    }


@router.get("/")
def library_page(request: Request, conn: DB):
    f = library.LibraryFilters.from_params(request.query_params)
    ctx = {"filters": f}
    ctx.update(_results_context(conn, f))
    headers = {"Vary": "HX-Request"}
    history_restore = request.headers.get("hx-history-restore-request") == "true"
    if is_htmx(request) and not history_restore:
        if f.page > 1:
            return render(request, "partials/library_cards.html", ctx, headers=headers)
        ctx["oob"] = True  # also update the filter count on the "Filters" button
        return render(request, "partials/library_results.html", ctx, headers=headers)
    ctx.update(_sidebar_context(conn, f))
    return render(request, "library.html", ctx, headers=headers)
