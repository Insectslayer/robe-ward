"""Library (home page, SPEC §6.1): card grid, search, filters, sort, infinite scroll and the
multi-select actions; plus the favorite toggle shared by library cards and the detail page.

Query parameters (§8): ``q`` search text, ``gt``/``aud``/``fab`` tag ids (OR within the facet),
``tag`` general tag ids (AND), ``sys`` size system + ``size`` size ids (any of them; a system
alone means "has any size of it"), ``made`` 1/0, ``fav`` 1, ``sort`` added/name/updated,
``page`` (1-based; a full page renders pages 1..page so the no-JS "Načíst další" link works).

Bulk trash and its Undo: the flash cookie only carries a key and one number, so all patterns of
one bulk trash get the same ``deleted_at`` (unique among trashed patterns, bumped by a second if
needed) and the Undo posts that timestamp as epoch seconds to ``/patterns/bulk/undo/{stamp}``,
which restores exactly the patterns with that ``deleted_at``.
"""

import copy
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import ImmutableMultiDict, QueryParams

from robeward import db, search
from robeward.models import NotFound, patterns
from robeward.models import sizes as sizes_model
from robeward.models import tags as tags_model
from robeward.web import flash
from robeward.web.deps import DbConn
from robeward.web.render import is_htmx, render

router = APIRouter()

PAGE_SIZE = 48
MAX_PAGE = 100
SORTS = {
    "added": ("Naposledy přidané", "p.created_at DESC, p.id DESC"),
    "name": ("Podle názvu", "p.name COLLATE LOCALE, p.id"),
    "updated": ("Naposledy upravené", "p.updated_at DESC, p.id DESC"),
}
DEFAULT_SORT = "added"
#: Query parameter -> tag kind; OR within these facets.
OR_FACETS = {"gt": "garment_type", "aud": "audience", "fab": "fabric"}
FACET_LABELS = {"gt": "Typ oděvu", "aud": "Pro koho", "fab": "Látky", "tag": "Štítky"}
#: Sidebar groups that start open; the others open when something in them is selected.
OPEN_FACETS = {"gt", "aud"}
#: Longer groups show this many of the most used entries; the rest is behind "Další (N)".
FACET_TOP = 6


# --- filters ------------------------------------------------------------------------------------


def _ints(values: list[str]) -> list[int]:
    return list(dict.fromkeys(int(v) for v in values if v.strip().isdigit()))


@dataclass
class Filters:
    """Parsed and validated library query; ``query()`` gives the canonical query string."""

    q: str = ""
    tags: dict[str, list[int]] = field(default_factory=lambda: {k: [] for k in FACET_LABELS})
    sys: str = ""
    size: list[int] = field(default_factory=list)
    made: str = ""
    fav: bool = False
    sort: str = DEFAULT_SORT
    page: int = 1

    @classmethod
    def parse(cls, conn: sqlite3.Connection, params: QueryParams | ImmutableMultiDict) -> Filters:
        f = cls(q=" ".join((params.get("q") or "").split())[:200])
        kinds = {**OR_FACETS, "tag": "general"}
        wanted = {param: _ints(params.getlist(param)) for param in kinds}
        known = {t["id"]: t["kind"] for t in tags_model.get_tags(
            conn, [i for ids in wanted.values() for i in ids])}
        for param, kind in kinds.items():
            f.tags[param] = [i for i in wanted[param] if known.get(i) == kind]
        sizes = sizes_model.get_sizes(conn, _ints(params.getlist("size")))
        f.sys = (params.get("sys") or "").strip()
        if not f.sys and sizes:
            f.sys = sizes[0]["kind"]
        f.size = [s["id"] for s in sizes if s["kind"] == f.sys]
        f.made = params.get("made") if params.get("made") in ("0", "1") else ""
        f.fav = params.get("fav") == "1"
        f.sort = params.get("sort") if params.get("sort") in SORTS else DEFAULT_SORT
        page = params.get("page") or "1"
        f.page = min(max(int(page), 1), MAX_PAGE) if page.isdigit() else 1
        return f

    @property
    def active(self) -> int:
        """How many filters (search included) are set."""
        return (bool(self.q) + sum(len(ids) for ids in self.tags.values())
                + bool(self.sys) + bool(self.made) + self.fav)

    def query(self, page: int | None = None, sort: bool = True) -> str:
        pairs: list[tuple[str, str | int]] = []
        if self.q:
            pairs.append(("q", self.q))
        for param in FACET_LABELS:
            pairs += [(param, i) for i in self.tags[param]]
        if self.sys:
            pairs.append(("sys", self.sys))
        pairs += [("size", i) for i in self.size]
        if self.made:
            pairs.append(("made", self.made))
        if self.fav:
            pairs.append(("fav", 1))
        if sort and self.sort != DEFAULT_SORT:
            pairs.append(("sort", self.sort))
        if page and page > 1:
            pairs.append(("page", page))
        return urlencode(pairs)

    def url(self, page: int | None = None) -> str:
        query = self.query(page)
        return f"/?{query}" if query else "/"

    def without(self, **remove) -> str:
        """URL of these filters with one value removed, e.g. ``without(tag=("gt", 3))``."""
        other = copy.deepcopy(self)
        if "tag" in remove:
            param, tag_id = remove["tag"]
            other.tags[param] = [i for i in other.tags[param] if i != tag_id]
        if "size" in remove:
            other.size = [i for i in other.size if i != remove["size"]]
        if remove.get("sys"):
            other.sys, other.size = "", []
        for name in ("q", "made"):
            if remove.get(name):
                setattr(other, name, "")
        if remove.get("fav"):
            other.fav = False
        return other.url()

    def where(self) -> tuple[str, list]:
        clauses = ["p.deleted_at IS NULL"]
        params: list = []
        expr = search.match_expression(self.q)
        if expr:
            clauses.append("p.id IN (SELECT rowid FROM patterns_fts WHERE patterns_fts MATCH ?)")
            params.append(expr)
        for param in OR_FACETS:
            ids = self.tags[param]
            if ids:
                marks = ",".join("?" * len(ids))
                clauses.append(
                    f"p.id IN (SELECT pattern_id FROM pattern_tags WHERE tag_id IN ({marks}))")
                params += ids
        for tag_id in self.tags["tag"]:
            clauses.append("p.id IN (SELECT pattern_id FROM pattern_tags WHERE tag_id = ?)")
            params.append(tag_id)
        if self.size:
            marks = ",".join("?" * len(self.size))
            clauses.append(
                f"p.id IN (SELECT pattern_id FROM pattern_sizes WHERE size_id IN ({marks}))")
            params += self.size
        elif self.sys:
            clauses.append("p.id IN (SELECT ps.pattern_id FROM pattern_sizes ps "
                           "JOIN sizes s ON s.id = ps.size_id WHERE s.kind = ?)")
            params.append(self.sys)
        if self.made:
            clauses.append("p.is_made = ?")
            params.append(int(self.made))
        if self.fav:
            clauses.append("p.is_favorite = 1")
        return " AND ".join(clauses), params


def matching_ids(conn: sqlite3.Connection, f: Filters) -> list[int]:
    """Ids of every active pattern matching the filters, in the chosen order."""
    where, params = f.where()
    rows = conn.execute(f"SELECT p.id FROM patterns p WHERE {where} "
                        f"ORDER BY {SORTS[f.sort][1]}", params)
    return [r[0] for r in rows]


def count(conn: sqlite3.Connection, f: Filters) -> int:
    where, params = f.where()
    return conn.execute(f"SELECT count(*) FROM patterns p WHERE {where}", params).fetchone()[0]


def cards(conn: sqlite3.Connection, f: Filters, first_page: int, last_page: int
          ) -> tuple[list[dict], bool]:
    """Card data for pages ``first_page..last_page``; second value: more pages follow."""
    where, params = f.where()
    offset = (first_page - 1) * PAGE_SIZE
    limit = (last_page - first_page + 1) * PAGE_SIZE
    rows = [dict(r) for r in conn.execute(
        f"SELECT p.id, p.name, p.is_made, p.is_favorite FROM patterns p WHERE {where} "
        f"ORDER BY {SORTS[f.sort][1]} LIMIT ? OFFSET ?", [*params, limit + 1, offset])]
    has_more = len(rows) > limit
    rows = rows[:limit]
    ids = [r["id"] for r in rows]
    tags = tags_model.tags_by_kind_for_patterns(conn, ids)
    sizes = sizes_model.sizes_for_patterns(conn, ids)
    for row in rows:
        row["garment_types"] = tags[row["id"]]["garment_type"]
        row["sizes"] = [{"text": sizes_model.summary([group]),
                         "color": group["sizes"][0]["color"]}
                        for group in sizes.get(row["id"], [])]
    return rows, has_more


# --- facets -------------------------------------------------------------------------------------


def _shown_counts(conn: sqlite3.Connection, f: Filters, table: str, column: str
                  ) -> dict[int, int]:
    """Per tag/size id: how many patterns matching the current filters have it."""
    where, params = f.where()
    rows = conn.execute(
        f"SELECT x.{column}, count(*) FROM {table} x WHERE x.pattern_id IN "
        f"(SELECT p.id FROM patterns p WHERE {where}) GROUP BY x.{column}", params)
    return {r[0]: r[1] for r in rows}


def tag_facet(conn: sqlite3.Connection, kind: str, selected: list[int],
              shown: dict[int, int] | None = None) -> list[dict]:
    """Visible tags used by active patterns, plus the selected ones; with usage counts.

    ``n`` counts all active patterns; ``shown`` (when filters are active) only those matching
    the current filters.
    """
    marks = ",".join("?" * len(selected)) or "NULL"
    rows = conn.execute(
        f"""
        SELECT t.id, t.name, c.slug AS color, count(p.id) AS n
        FROM tags t LEFT JOIN colors c ON c.id = t.color_id
        LEFT JOIN pattern_tags pt ON pt.tag_id = t.id
        LEFT JOIN patterns p ON p.id = pt.pattern_id AND p.deleted_at IS NULL
        WHERE t.kind = ?
        GROUP BY t.id
        HAVING (n > 0 AND t.is_hidden = 0) OR t.id IN ({marks})
        ORDER BY t.sort_order, t.name COLLATE LOCALE, t.id
        """,
        [kind, *selected],
    )
    chosen = set(selected)
    shown = shown or {}
    return [dict(r, checked=r["id"] in chosen, shown=shown.get(r["id"], 0)) for r in rows]


def split_facet(entries: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split a group into the entries always shown and those behind "Další (N)".

    Shown are the ``FACET_TOP`` most used entries and every selected one, both parts in the
    list's own order. Groups only slightly over the limit aren't split.
    """
    if len(entries) <= FACET_TOP + 2:
        return entries, []
    by_use = sorted(entries, key=lambda e: -e["n"])  # stable: ties keep the list's order
    top_ids = {e["id"] for e in by_use[:FACET_TOP]} | {e["id"] for e in entries if e["checked"]}
    return ([e for e in entries if e["id"] in top_ids],
            [e for e in entries if e["id"] not in top_ids])


def size_facet(conn: sqlite3.Connection, f: Filters, shown: dict[int, int] | None = None
               ) -> list[dict]:
    """Systems with their visible sizes used by active patterns (plus selected), with counts."""
    marks = ",".join("?" * len(f.size)) or "NULL"
    rows = conn.execute(
        f"""
        SELECT s.id, s.kind, s.label, c.slug AS color, count(p.id) AS n
        FROM sizes s LEFT JOIN colors c ON c.id = s.color_id
        LEFT JOIN pattern_sizes ps ON ps.size_id = s.id
        LEFT JOIN patterns p ON p.id = ps.pattern_id AND p.deleted_at IS NULL
        GROUP BY s.id
        HAVING (n > 0 AND s.is_hidden = 0) OR s.id IN ({marks})
        ORDER BY s.kind COLLATE LOCALE, s.sort_order, s.id
        """,
        f.size,
    )
    systems: list[dict] = []
    chosen = set(f.size)
    shown = shown or {}
    for row in rows:
        if not systems or systems[-1]["kind"] != row["kind"]:
            systems.append({"kind": row["kind"], "sizes": []})
        systems[-1]["sizes"].append(dict(row, checked=row["id"] in chosen,
                                         shown=shown.get(row["id"], 0)))
    if f.sys and f.sys not in [s["kind"] for s in systems]:
        systems.append({"kind": f.sys, "sizes": []})
    return systems


# --- pages --------------------------------------------------------------------------------------


def _results_context(conn: sqlite3.Connection, f: Filters, first_page: int) -> dict:
    rows, has_more = cards(conn, f, first_page, f.page)
    return {
        "f": f,
        "cards": rows,
        "has_more": has_more,
        "next_url": f.url(f.page + 1),
    }


def _filters_context(conn: sqlite3.Connection, f: Filters) -> dict:
    """Sidebar facets, active-filter chips and counts for the results header."""
    tag_shown = _shown_counts(conn, f, "pattern_tags", "tag_id") if f.active else None
    size_shown = _shown_counts(conn, f, "pattern_sizes", "size_id") if f.active else None
    facets = [{"param": param, "label": FACET_LABELS[param],
               "entries": tag_facet(conn, kind, f.tags[param], tag_shown)}
              for param, kind in {**OR_FACETS, "tag": "general"}.items()]
    for facet in facets:
        facet["top"], facet["more"] = split_facet(facet["entries"])
        facet["selected"] = len(f.tags[facet["param"]])
        facet["open"] = facet["param"] in OPEN_FACETS or facet["selected"] > 0
    systems = size_facet(conn, f, size_shown)
    return {
        "total": count(conn, f),
        "library_total": conn.execute(
            "SELECT count(*) FROM patterns WHERE deleted_at IS NULL").fetchone()[0],
        "facets": facets,
        "size_systems": systems,
        "chips": active_chips(f, facets, systems),
    }


def active_chips(f: Filters, facets: list[dict], systems: list[dict]) -> list[dict]:
    """Chips for the active filters above the grid, each with the URL that removes it."""
    chips: list[dict] = []
    if f.q:
        chips.append({"label": "Hledat", "text": f"„{f.q}“", "url": f.without(q=True)})
    if f.made:
        chips.append({"label": "Stav", "text": "Ušité" if f.made == "1" else "Neušité",
                      "url": f.without(made=True)})
    if f.fav:
        chips.append({"label": "Stav", "text": "Oblíbené", "url": f.without(fav=True)})
    for facet in facets:
        for t in facet["entries"]:
            if t["checked"]:
                chips.append({"label": facet["label"], "text": t["name"], "color": t["color"],
                              "url": f.without(tag=(facet["param"], t["id"]))})
    if f.sys:
        sizes = [s for system in systems if system["kind"] == f.sys
                 for s in system["sizes"] if s["checked"]]
        if not sizes:
            chips.append({"label": "Velikost", "text": f"{f.sys} (jakákoli)",
                          "url": f.without(sys=True)})
        for s in sizes:
            chips.append({"label": "Velikost", "text": f"{f.sys} {s['label']}",
                          "color": s["color"], "url": f.without(size=s["id"])})
    return chips


@router.get("/")
def library(request: Request, conn: DbConn):
    f = Filters.parse(conn, request.query_params)
    history_restore = request.headers.get("hx-history-restore-request") == "true"
    if is_htmx(request) and not history_restore:
        if f.page > 1:
            # Infinite scroll: just the next page of cards and the next sentinel.
            return render(request, "partials/library_page.html",
                          _results_context(conn, f, f.page))
        ctx = _results_context(conn, f, 1)
        # The sidebar (counts, checked entries) is refreshed out of band with the results.
        ctx.update(_filters_context(conn, f), library_empty=_library_empty(conn), oob=True)
        return render(request, "partials/library_results.html", ctx,
                      headers={"HX-Push-Url": f.url()})
    ctx = _results_context(conn, f, 1)
    ctx.update(
        _filters_context(conn, f),
        library_empty=_library_empty(conn),
        sorts={key: label for key, (label, _) in SORTS.items()},
        bulk_tags={kind: tags_model.list_tags(conn, kind) for kind in tags_model.TAG_KINDS},
    )
    return render(request, "library.html", ctx)


def _library_empty(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM patterns WHERE deleted_at IS NULL LIMIT 1"
                        ).fetchone() is None


# --- multi-select -------------------------------------------------------------------------------


def _redirect(request: Request, url: str) -> Response:
    if is_htmx(request):
        return Response(headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)


def _unique_trash_stamp(conn: sqlite3.Connection) -> str:
    stamp = datetime.now(UTC).replace(microsecond=0)
    while conn.execute("SELECT 1 FROM patterns WHERE deleted_at = ? LIMIT 1",
                       (stamp.isoformat(timespec="seconds"),)).fetchone():
        stamp += timedelta(seconds=1)
    return stamp.isoformat(timespec="seconds")


@router.post("/patterns/bulk")
def bulk(
    request: Request,
    conn: DbConn,
    ids: Annotated[list[str], Form(default_factory=list)],
    exclude: Annotated[list[str], Form(default_factory=list)],
    tag_ids: Annotated[list[str], Form(default_factory=list)],
    action: Annotated[str, Form()] = "",
    all_matching: Annotated[str, Form(alias="all")] = "",
    query: Annotated[str, Form()] = "",
):
    """Apply a multi-select action. Form: ``action``, ``ids`` (the checked cards) or ``all=1``
    with ``query`` (the library query string; every matching pattern minus ``exclude``),
    ``tag_ids`` for add_tags/remove_tags. Redirects back to the library with the same query."""
    if action not in patterns.BULK_ACTIONS:
        raise HTTPException(400, "Neznámá akce.")
    f = Filters.parse(conn, ImmutableMultiDict(parse_qsl(query)))
    f.page = 1
    if all_matching == "1":
        excluded = set(_ints(exclude))
        pattern_ids = [i for i in matching_ids(conn, f) if i not in excluded]
    else:
        pattern_ids = _ints(ids)
    tag_list = _ints(tag_ids)
    if action in ("add_tags", "remove_tags") and not tags_model.get_tags(conn, tag_list):
        raise HTTPException(400, "Vyberte alespoň jeden štítek.")
    back = f.url()
    if not pattern_ids:
        return _redirect(request, back)
    if action == "trash":
        with db.transaction(conn):
            changed = patterns.bulk_apply(conn, pattern_ids, action)
            stamp = _unique_trash_stamp(conn)
            conn.executemany("UPDATE patterns SET deleted_at = ? WHERE id = ?",
                             [(stamp, i) for i in changed])
        response = _redirect(request, back)
        if changed:
            epoch = int(datetime.fromisoformat(stamp).timestamp())
            flash.set(response, "trashed_selection", epoch)
        return response
    patterns.bulk_apply(conn, pattern_ids, action, tag_list)
    response = _redirect(request, back)
    flash.set(response, "saved")
    return response


@router.post("/patterns/bulk/undo/{stamp}")
def bulk_undo(stamp: int, request: Request, conn: DbConn):
    """Undo a bulk trash: restore the patterns trashed together at ``stamp`` (epoch seconds)."""
    try:
        deleted_at = datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        raise HTTPException(404) from None
    ids = [r[0] for r in conn.execute("SELECT id FROM patterns WHERE deleted_at = ?",
                                      (deleted_at,))]
    restored = patterns.restore_many(conn, ids)
    if not restored:
        raise HTTPException(404, "Střihy už v koši nejsou.")
    response = _redirect(request, "/")
    flash.set(response, "restored_many")
    return response


# --- favorite toggle (shared with the detail page) ---------------------------------------------


@router.post("/patterns/{pid}/favorite")
def toggle_favorite(pid: int, request: Request, conn: DbConn):
    try:
        value = patterns.toggle_favorite(conn, pid)
    except NotFound:
        raise HTTPException(404) from None
    if is_htmx(request):
        return render(request, "partials/favorite_button.html", {"pid": pid, "is_favorite": value})
    back = request.headers.get("referer") or f"/patterns/{pid}"
    if not back.startswith(("/", str(request.base_url))):
        back = f"/patterns/{pid}"
    return RedirectResponse(back, status_code=303)
