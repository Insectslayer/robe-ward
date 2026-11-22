"""Autocomplete and small JSON helpers for the pattern form (SPEC §6.6, §8).

- ``GET /suggest/{vocab}?q=``: tags of a kind (``garment_type``, ``audience``, ``fabric``,
  ``general``) or size systems (``size_system``) matching ``q``;
- ``POST /suggest/cover``: the suggested cover among uploaded files (``importer.suggest_cover``),
  so the Add form can preselect it while files are still being uploaded;
- ``POST /sizes``: create a custom size system inline from the size picker.
"""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from robeward import czech, importer
from robeward.models import ValidationError
from robeward.models import sizes as sizes_model
from robeward.models import tags as tags_model
from robeward.web.deps import DbConn

router = APIRouter()

MAX_SUGGESTIONS = 30


def _match_rank(folded_query: str, name: str) -> int | None:
    """0 = the name (or one of its words) starts with the query, 1 = contains it, None = no."""
    folded = czech.fold(name)
    if folded.startswith(folded_query) or any(w.startswith(folded_query)
                                               for w in folded.split()):
        return 0
    return 1 if folded_query in folded else None


def _filter(items: list[dict], query: str, name_key: str) -> list[dict]:
    """Items matching ``query`` (case- and diacritic-insensitive): prefix matches first, each
    group in Czech alphabetical order. An empty query keeps the given (display) order."""
    folded_query = czech.fold(query or "")
    if not folded_query:
        return items
    ranked = []
    for item in items:
        rank = _match_rank(folded_query, item[name_key])
        if rank is not None:
            ranked.append((rank, czech.sort_key(item[name_key]), item))
    ranked.sort(key=lambda r: (r[0], r[1]))
    return [item for _, _, item in ranked]


def tag_suggestions(conn, kind: str, query: str) -> list[dict]:
    tags = tags_model.list_tags(conn, kind)
    return [{"id": t["id"], "name": t["name"], "color": t["color"]}
            for t in _filter(tags, query, "name")[:MAX_SUGGESTIONS]]


def system_suggestions(conn, query: str) -> list[dict]:
    systems = [{"kind": s["kind"],
                "sizes": [{"id": z["id"], "label": z["label"], "color": z["color"]}
                          for z in s["sizes"]]}
               for s in sizes_model.systems(conn)]
    return _filter(systems, query, "kind")[:MAX_SUGGESTIONS]


@router.get("/suggest/{vocab}")
def suggest(vocab: str, conn: DbConn, q: Annotated[str, Query(max_length=200)] = ""):
    """JSON list: tags ``[{"id", "name", "color"}]`` (non-hidden) or, for ``size_system``,
    systems ``[{"kind", "sizes": [{"id", "label", "color"}]}]``."""
    if vocab == "size_system":
        return system_suggestions(conn, q)
    if vocab not in tags_model.TAG_KINDS:
        raise HTTPException(404)
    return tag_suggestions(conn, vocab, q)


class CoverCandidate(BaseModel):
    id: str
    name: str
    type: str | None = None
    kind: str | None = None


@router.post("/suggest/cover")
def suggest_cover(files: list[CoverCandidate]):
    """``{"id": <id of the suggested file> | null}`` for the files of the Add form (§6.4.2)."""
    best = importer.suggest_cover([f.model_dump() for f in files])
    return {"id": best["id"] if best else None}


class NewSizeSystem(BaseModel):
    kind: str = ""
    labels: str | list[str] = ""


@router.post("/sizes")
def create_size_system(body: NewSizeSystem, conn: DbConn):
    """Create a size system; ``labels`` is a list or a comma-separated string.

    200: ``{"kind", "sizes": [{"id", "label", "color"}]}``; 422: ``{"errors": {field: msg}}``.
    """
    labels = body.labels if isinstance(body.labels, list) else sizes_model.parse_labels(body.labels)
    try:
        ids = sizes_model.create_system(conn, body.kind, labels)
    except ValidationError as exc:
        return JSONResponse({"errors": exc.errors}, status_code=422)
    created = sizes_model.get_sizes(conn, ids)
    created.sort(key=lambda s: s["sort_order"])
    return {"kind": created[0]["kind"],
            "sizes": [{"id": s["id"], "label": s["label"], "color": s["color"]} for s in created]}
