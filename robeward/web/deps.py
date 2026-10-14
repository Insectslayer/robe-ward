"""FastAPI dependencies."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request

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


def limit_body(request: Request, max_bytes: int) -> Request:
    """The request with its body capped at `max_bytes` while it streams in (413 past it).

    A Content-Length check alone misses chunked requests, and the form parser would
    spool the whole body to disk (or JSON into memory) before any size check ran."""
    length = request.headers.get("content-length")
    if length and length.isdecimal() and int(length) > max_bytes:
        raise HTTPException(413)
    receive = request.receive
    total = 0

    async def limited_receive():
        nonlocal total
        message = await receive()
        if message["type"] == "http.request":
            total += len(message.get("body", b""))
            if total > max_bytes:
                raise HTTPException(413)
        return message

    return Request(request.scope, limited_receive)


# Annotated aliases for route signatures (avoids calls in argument defaults).
DB = Annotated[sqlite3.Connection, Depends(get_db)]
Cfg = Annotated[Config, Depends(get_config)]
