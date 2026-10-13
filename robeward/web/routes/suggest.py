"""JSON endpoints for Alpine components: autocomplete and inline size-system creation."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import JSONResponse

from robeward import sizes
from robeward.db import transaction
from robeward.models import ValidationError
from robeward.models import patterns as patterns_model
from robeward.models import tags as tags_model
from robeward.models.common import match_key
from robeward.web.deps import DB

router = APIRouter()

SUGGEST_LIMIT = 20


@router.get("/suggest/{vocab}")
def suggest(vocab: str, conn: DB, q: str = ""):
    """[{"id": …, "name": …}] (designer: [{"name": …}]) matching `q`, best first.

    vocab: designer, garment_type, audience, general, size_system, measurement_type.
    """
    q = q[:100]
    if vocab == "designer":
        items = [{"name": n} for n in patterns_model.designers(conn, q, SUGGEST_LIMIT)]
    elif vocab in tags_model.KINDS:
        items = [{"id": t["id"], "name": t["display_name"]}
                 for t in tags_model.suggest_tags(conn, vocab, q, SUGGEST_LIMIT)]
    elif vocab in ("size_system", "measurement_type"):
        rows = (sizes.list_systems(conn) if vocab == "size_system"
                else sizes.list_measurement_types(conn))
        key = match_key(q)
        items = [{"id": r["id"], "name": r["display_name"]} for r in rows
                 if key in match_key(r["display_name"])][:SUGGEST_LIMIT]
    else:
        raise HTTPException(404)
    return JSONResponse(items)


@router.post("/size-systems")
def create_size_system(conn: DB, name: Annotated[str, Form()] = "",
                       sizes_text: Annotated[str, Form(alias="sizes")] = ""):
    """Create a custom size system from the pattern form. Returns
    {"id", "name", "sizes": [{"id", "label"}]} or 422 {"error", "field"}."""
    try:
        with transaction(conn):
            system_id = sizes.create_size_system(conn, name, sizes.parse_size_labels(sizes_text))
    except ValidationError as exc:
        return JSONResponse({"error": exc.message, "field": exc.field}, status_code=422)
    system = sizes.get_system(conn, system_id)
    return JSONResponse({"id": system["id"], "slug": None, "name": system["display_name"],
                         "sizes": [{"id": s["id"], "label": s["label"]}
                                   for s in system["sizes"]]})
