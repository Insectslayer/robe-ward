"""FastAPI dependencies."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request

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


# Annotated aliases for route signatures (avoids calls in argument defaults).
DB = Annotated[sqlite3.Connection, Depends(get_db)]
Cfg = Annotated[Config, Depends(get_config)]
