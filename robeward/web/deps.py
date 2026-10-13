"""FastAPI dependencies."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

from fastapi import Request

from robeward.config import Config
from robeward.db import connect


def get_config(request: Request) -> Config:
    return request.app.state.config


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """One connection per request (routes are sync `def`, run in the threadpool)."""
    conn = connect(request.app.state.config.db_path)
    try:
        yield conn
    finally:
        conn.close()
