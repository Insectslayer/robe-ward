"""One-shot flash messages carried in a short-lived cookie.

The cookie holds only a message key and an optional numeric pattern id
(`trashed.12`), never user text; the message is looked up and translated when the
next full page is rendered (SPEC §9.1), then the cookie is cleared. Flashes with an
`undo` action render a small form that restores the pattern.
"""

from __future__ import annotations

import re

from fastapi import Request
from starlette.responses import Response

from robeward.i18n import N_, _

COOKIE = "rw_flash"
MAX_AGE_S = 60

# key -> (msgid, has undo button)
MESSAGES: dict[str, tuple[str, bool]] = {
    "trashed": (N_("Pattern moved to the trash."), True),
    "restored": (N_("Pattern restored."), False),
    "purged": (N_("Pattern deleted permanently."), False),
    "emptied": (N_("Trash emptied."), False),
}

_VALUE = re.compile(r"^([a-z_]+)(?:\.(\d{1,12}))?$")


def set_flash(response: Response, key: str, pattern_id: int | None = None) -> Response:
    if key not in MESSAGES:
        raise ValueError(f"unknown flash {key!r}")
    value = key if pattern_id is None else f"{key}.{int(pattern_id)}"
    response.set_cookie(COOKIE, value, max_age=MAX_AGE_S, httponly=True, samesite="lax")
    return response


def peek(request: Request) -> dict | None:
    """The pending flash as {message, undo_id} (translated), or None."""
    match = _VALUE.match(request.cookies.get(COOKIE, ""))
    if not match or match.group(1) not in MESSAGES:
        return None
    msgid, undo = MESSAGES[match.group(1)]
    pattern_id = int(match.group(2)) if match.group(2) else None
    return {"message": _(msgid), "undo_id": pattern_id if undo else None}


def clear(response: Response) -> None:
    response.delete_cookie(COOKIE, httponly=True, samesite="lax")
