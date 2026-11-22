"""Library (home page). Placeholder until the library is implemented."""

from fastapi import APIRouter, Request

from robeward.web.render import render

router = APIRouter()


@router.get("/")
def library(request: Request):
    return render(request, "library.html")
