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


def cmd_import(config, args: argparse.Namespace) -> int:
    import sys
    from pathlib import Path

    from robeward import bulk_import
    from robeward.db import init_db

    config.ensure_dirs()
    conn = init_db(config.db_path)
    try:
        try:
            tags = bulk_import.resolve_cli_tags({
                "garment_type": args.garment_type, "audience": args.audience,
                "general": args.tag})
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        designer = " ".join((args.designer or "").split())[:bulk_import.MAX_DESIGNER_LEN]
        result = bulk_import.run_cli_import(
            conn, config, [Path(p) for p in args.paths], dry_run=args.dry_run,
            designer=designer or None, tag_defaults=tags)
    finally:
        conn.close()
    bulk_import.print_summary(result, sys.stdout, dry_run=args.dry_run)
    return 1 if result.errors else 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("reindex", help="rebuild the full-text search index")
    p.set_defaults(func=cmd_reindex)

    p = sub.add_parser(
        "import", help="import PDF files and folders as patterns",
        description="Import PDFs as patterns. Files directly in a given folder (or given "
                    "as arguments) each become a pattern; files below a subfolder become "
                    "one pattern named after it. Files are copied, never moved; duplicates "
                    "of library files are skipped.")
    p.add_argument("paths", nargs="+", metavar="path", help="PDF file or folder")
    p.add_argument("--dry-run", action="store_true", help="only show what would be imported")
    p.add_argument("--designer", help="designer for all imported patterns")
    p.add_argument("--garment-type", action="append", default=[], metavar="X",
                   help="garment type (name or slug; created if unknown); repeatable")
    p.add_argument("--audience", action="append", default=[], metavar="X",
                   help="audience (name or slug; created if unknown); repeatable")
    p.add_argument("--tag", action="append", default=[], metavar="X",
                   help="tag (created if unknown); repeatable")
    p.set_defaults(func=cmd_import)
