"""FastAPI dependencies."""

import sqlite3
from collections.abc import Iterator

from fastapi import Request

from robeward import db
from robeward.config import Config


def get_config(request: Request) -> Config:
    return request.app.state.config


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    conn = db.connect(request.app.state.config.db_path)
    try:
        yield conn
    finally:
        conn.close()
