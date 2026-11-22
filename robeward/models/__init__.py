"""Domain services: every function takes a connection (and the config when files are involved)
and wraps its writes in ``db.transaction``."""

import sqlite3
from datetime import datetime, timedelta

from robeward import db


class ValidationError(Exception):
    """Invalid input; ``errors`` maps a form field to a Czech message."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


class NotFound(Exception):
    """The requested record doesn't exist (or isn't in the required state)."""


class ConflictError(Exception):
    """The record changed since the form was loaded (optimistic concurrency, SPEC §6.6)."""

    message = "Střih se mezitím změnil (např. na jiném zařízení). Načtěte stránku znovu."

    def __init__(self, current_updated_at: str | None = None) -> None:
        super().__init__(self.message)
        self.current_updated_at = current_updated_at


def next_timestamp(previous: str | None) -> str:
    """``db.now()``, but always later than ``previous`` (two saves within one second must still
    get different ``updated_at`` values for the conflict check)."""
    current = db.now()
    if previous and current <= previous:
        later = datetime.fromisoformat(previous) + timedelta(seconds=1)
        current = later.isoformat(timespec="seconds")
    return current


def touch_pattern(conn: sqlite3.Connection, pattern_id: int) -> str:
    """Give the pattern a new ``updated_at``; returns it. Call inside a transaction."""
    row = conn.execute("SELECT updated_at FROM patterns WHERE id = ?", (pattern_id,)).fetchone()
    if row is None:
        raise NotFound(pattern_id)
    stamp = next_timestamp(row[0])
    conn.execute("UPDATE patterns SET updated_at = ? WHERE id = ?", (stamp, pattern_id))
    return stamp
