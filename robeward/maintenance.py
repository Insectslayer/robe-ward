"""Startup housekeeping."""

import logging

from robeward import db, storage
from robeward.config import Config
from robeward.models import patterns

log = logging.getLogger(__name__)


def startup(config: Config) -> None:
    """Create directories, migrate the database and clean up stale data."""
    config.ensure_dirs()
    conn = db.connect(config.db_path)
    try:
        version = db.migrate(conn)
        log.info("database schema version %s at %s", version, config.db_path)
        if config.trash_retention_days > 0:
            purged = patterns.purge_expired(conn, config, config.trash_retention_days)
            if purged:
                log.info("purged %d patterns from the trash (older than %d days)", purged,
                         config.trash_retention_days)
    finally:
        conn.close()
    removed = storage.clean_staging(config.staging_dir)
    if removed:
        log.info("removed %d stale staging directories", removed)
