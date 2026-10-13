"""Housekeeping run at startup (staging cleanup, trash retention)."""

from __future__ import annotations

import logging
import shutil
import time

from robeward.config import Config

log = logging.getLogger(__name__)

STAGING_MAX_AGE_S = 24 * 3600


def clean_staging(config: Config, max_age_s: float = STAGING_MAX_AGE_S) -> int:
    """Remove staging upload directories older than `max_age_s`. Returns the count."""
    removed = 0
    if not config.staging_path.is_dir():
        return 0
    cutoff = time.time() - max_age_s
    for entry in config.staging_path.iterdir():
        try:
            if entry.stat().st_mtime < cutoff:
                if entry.is_dir():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
                removed += 1
        except OSError:
            log.warning("Could not remove staging entry %s", entry, exc_info=True)
    return removed


def purge_old_trash(config: Config) -> int:
    """Permanently delete patterns trashed more than `trash_retention_days` ago
    (no-op when the setting is 0). Returns the count."""
    days = config.trash_retention_days
    if not days or days <= 0:
        return 0
    from robeward.db import connect
    from robeward.models import patterns

    conn = connect(config.db_path)
    try:
        return patterns.purge_trash(conn, config, older_than_days=days)
    finally:
        conn.close()


def on_startup(config: Config) -> None:
    n = clean_staging(config)
    if n:
        log.info("Removed %d stale staging uploads", n)
    try:
        n = purge_old_trash(config)
    except Exception:
        log.exception("Could not purge old trash")
    else:
        if n:
            log.info("Permanently deleted %d patterns from the trash", n)
