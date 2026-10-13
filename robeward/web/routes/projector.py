"""Serves the local Pattern Projector build under /projector/ (SPEC §8).

The export is a static Next.js site built with the base path `/projector`. Pages are
`<locale>.html`, `<locale>/calibrate.html` etc.; upstream's locale-redirecting middleware
can't run in a static export, so locale-less page URLs (`/projector/`, `/projector/calibrate`)
are redirected here to the closest upstream locale. Responses carry the projector's own CSP
(see robeward.projector.csp), not the app's stricter one.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse
from starlette.responses import Response

from robeward import i18n, projector
from robeward.projector import BASE_PATH
from robeward.web.deps import Cfg
from robeward.web.render import render

router = APIRouter()

_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".txt": "text/plain; charset=utf-8",  # RSC payloads of the static export
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ico": "image/x-icon",
    ".map": "application/json",
}


def _media_type(path: Path) -> str:
    return _TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] \
        or "application/octet-stream"


def _serve(path: Path, status_code: int = 200) -> Response:
    rel = path.as_posix()
    immutable = "/_next/static/" in rel
    headers = {
        "content-security-policy": projector.csp_for(path),
        "cache-control": "public, max-age=31536000, immutable" if immutable else "no-cache",
    }
    return FileResponse(path, status_code=status_code, media_type=_media_type(path),
                        headers=headers)


def _not_built(request: Request) -> Response:
    return render(request, "projector_missing.html",
                  {"build_command": projector.BUILD_COMMAND}, status_code=404)


@router.get("/projector", include_in_schema=False)
def projector_root() -> Response:
    return RedirectResponse(BASE_PATH + "/", status_code=307)


@router.get("/projector/{subpath:path}", include_in_schema=False)
def projector_file(subpath: str, request: Request, config: Cfg) -> Response:
    st = projector.status(config)
    if not st.built:
        return _not_built(request)
    path = projector.resolve(st.directory, subpath)
    if path is not None:
        return _serve(path)

    # A page URL without a locale (upstream links to "/calibrate" and "/"): redirect to
    # the locale closest to Robe Ward's, as upstream's middleware would.
    parts = [p for p in subpath.split("/") if p]
    looks_like_page = not parts or "." not in parts[-1]
    if looks_like_page and st.locales and (not parts or parts[0] not in st.locales):
        locale = st.pick_locale(i18n.get_locale())
        rest = "/".join(parts)
        target = f"{BASE_PATH}/{locale}" + (f"/{rest}" if rest else "")
        if request.url.query:
            target += "?" + request.url.query
        return RedirectResponse(target, status_code=307)

    not_found = projector.resolve(st.directory, "404.html")
    if not_found is not None and looks_like_page:
        return _serve(not_found, status_code=404)
    return Response(status_code=404, headers={"content-security-policy": projector.csp()})
