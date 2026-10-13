"""Additional CLI subcommands (import, check, thumbs, reindex).

Each feature module registers its command here so __main__ stays small. A command
function has the signature `(config: Config, args: argparse.Namespace) -> int`.
"""

from __future__ import annotations

import argparse


def cmd_reindex(config, args: argparse.Namespace) -> int:
    from robeward import search
    from robeward.db import init_db

    conn = init_db(config.db_path)
    try:
        n = search.reindex_all(conn, search.configured_index_locale(config))
    finally:
        conn.close()
    print(f"Indexed {n} patterns")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("reindex", help="rebuild the full-text search index")
    p.set_defaults(func=cmd_reindex)
