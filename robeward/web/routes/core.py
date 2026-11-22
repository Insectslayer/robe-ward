"""About page and other app-wide pages."""

from fastapi import APIRouter, Request

from robeward.web.render import render

router = APIRouter()


@router.get("/about")
def about(request: Request):
    return render(request, "about.html")
