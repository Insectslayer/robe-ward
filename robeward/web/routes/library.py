"""Library (home page). Placeholder page until the library is implemented, plus the favorite
toggle shared by library cards and the detail page."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from robeward.models import NotFound, patterns
from robeward.web.deps import DbConn
from robeward.web.render import is_htmx, render

router = APIRouter()


@router.get("/")
def library(request: Request):
    return render(request, "library.html")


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
