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


def cmd_check(config, args: argparse.Namespace) -> int:
    from robeward import integrity
    from robeward.db import init_db

    if not config.db_path.exists():
        print(f"No database at {config.db_path}; nothing to check.")
        return 0
    conn = init_db(config.db_path)
    try:
        report = integrity.check(conn, config)
        for p in report.problems:
            print(p.message)
        if not report.problems:
            print("No problems found.")
            return 0
        print(f"{len(report.problems)} problem(s) found.")
        if not args.fix:
            print("Run `robeward check --fix` (with the server stopped) to repair them.")
            return 1
        for line in integrity.fix_problems(conn, config, report):
            print(f"fixed: {line}")
    finally:
        conn.close()
    return 0


def cmd_thumbs(config, args: argparse.Namespace) -> int:
    from robeward import i18n, thumbs
    from robeward.db import init_db

    count, size = thumbs.cache_stats(config)
    print(f"Thumbnail cache: {count} images, {i18n.format_filesize(size)} "
          f"({config.cache_path / 'thumbs'})")
    if not args.rebuild:
        return 0
    conn = init_db(config.db_path)
    try:
        def progress(row):
            if args.verbose:
                print(f"file {row['id']}: {row['page_count']} page(s)")

        rendered, failed = thumbs.rebuild(conn, config, progress)
    finally:
        conn.close()
    count, size = thumbs.cache_stats(config)
    print(f"Rendered {rendered} thumbnails; cache now {count} images, "
          f"{i18n.format_filesize(size)}.")
    if failed:
        print(f"{failed} file(s) could not be rendered (see the log; `robeward check` "
              "finds missing files).")
        return 1
    return 0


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

    p = sub.add_parser(
        "check", help="check the library folder against the database",
        description="Report database rows whose files are missing, files in the library "
                    "folder without a database row, size-chart rows for sizes a pattern no "
                    "longer has, and uploaded covers missing on disk. Stop the server "
                    "before using --fix.")
    p.add_argument("--fix", action="store_true",
                   help="remove orphaned files and rows (only inside the data directory)")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("thumbs", help="show the thumbnail cache size or rebuild it")
    p.add_argument("--rebuild", action="store_true",
                   help="clear the cache and render all page thumbnails and covers again")
    p.set_defaults(func=cmd_thumbs)
