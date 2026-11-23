"""One-shot flash messages carried in a short-lived cookie.

The cookie holds only a message key and an optional numeric id; the text is looked up here when
the next page renders, so nothing user-controlled is echoed from the cookie.
"""

from dataclasses import dataclass

from fastapi import Request
from starlette.responses import Response

COOKIE = "rw_flash"

# key -> (text, undo) ; undo = (label, url template with {id}) or None
MESSAGES: dict[str, tuple[str, tuple[str, str] | None]] = {
    "created": ("Střih byl uložen.", None),
    "saved": ("Změny byly uloženy.", None),
    "trashed": ("Střih byl přesunut do koše.", ("Vrátit zpět", "/patterns/{id}/restore")),
    "trashed_many": ("Vybrané střihy byly přesunuty do koše.", None),
    "restored": ("Střih byl obnoven.", None),
    "purged": ("Střih byl trvale smazán.", None),
    "trash_emptied": ("Koš byl vysypán.", None),
    # Library multi-select: the id is the shared deleted_at of the batch, as epoch seconds.
    "trashed_selection": ("Vybrané střihy byly přesunuty do koše.",
                          ("Vrátit zpět", "/patterns/bulk/undo/{id}")),
    "restored_many": ("Střihy byly obnoveny.", None),
}


@dataclass
class Flash:
    key: str
    id: int | None
    text: str
    undo_label: str | None = None
    undo_url: str | None = None


def set(response: Response, key: str, id: int | None = None) -> None:  # noqa: A001
    if key not in MESSAGES:
        raise KeyError(key)
    value = key if id is None else f"{key}:{int(id)}"
    response.set_cookie(COOKIE, value, max_age=60, httponly=True, samesite="lax")


def pop(request: Request) -> Flash | None:
    raw = request.cookies.get(COOKIE)
    if not raw:
        return None
    key, _, id_text = raw.partition(":")
    if key not in MESSAGES:
        return None
    id_value = int(id_text) if id_text.isdigit() else None
    text, undo = MESSAGES[key]
    flash = Flash(key=key, id=id_value, text=text)
    if undo and id_value is not None:
        flash.undo_label = undo[0]
        flash.undo_url = undo[1].format(id=id_value)
    return flash


def clear(response: Response) -> None:
    response.delete_cookie(COOKIE)
