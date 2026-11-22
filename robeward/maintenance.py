"""Startup housekeeping."""

import logging

from robeward import db, storage
from robeward.config import Config

log = logging.getLogger(__name__)


def startup(config: Config) -> None:
    """Create directories, migrate the database and clean up stale data."""
    config.ensure_dirs()
    conn = db.connect(config.db_path)
    try:
        version = db.migrate(conn)
        log.info("database schema version %s at %s", version, config.db_path)
    finally:
        conn.close()
    removed = storage.clean_staging(config.staging_dir)
    if removed:
        log.info("removed %d stale staging directories", removed)
