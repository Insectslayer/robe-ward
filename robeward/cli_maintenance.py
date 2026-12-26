"""Maintenance commands (SPEC §11): ``robeward check``, ``thumbs`` and ``reindex``.

Output for the user is Czech. The commands open the database directly; run them while the
server is stopped (``check --fix`` and ``thumbs --rebuild`` in particular).
"""

import argparse
import sqlite3
import sys
from collections.abc import Callable

from robeward import db, filetypes, integrity, search, storage, thumbs
from robeward.config import Config
from robeward.web.render import fmt_filesize, plural


def _cli_module():
    # Under ``python -m robeward`` the CLI module runs as ``__main__``; register the commands
    # there, not in a second copy imported as ``robeward.__main__``.
    main = sys.modules.get("__main__")
    spec = getattr(main, "__spec__", None)
    if spec is not None and spec.name == "robeward.__main__":
        return main
    import robeward.__main__ as cli

    return cli


command = _cli_module().command

#: Widths rendered by ``thumbs --rebuild``: the preview strip (1x and 2x), and the cover on
#: library cards and the detail page.
STRIP_WIDTHS = (160, 320)
COVER_WIDTHS = (320, 640)


def arguments(add: Callable[[argparse.ArgumentParser], None]):
    """Attach ``add_arguments`` to a command function (apply below ``@command``)."""

    def wrap(run):
        run.add_arguments = add
        return run

    return wrap


def _open(config: Config) -> sqlite3.Connection | None:
    if not config.db_path.exists():
        print(f"Databáze nebyla nalezena: {config.db_path}", file=sys.stderr)
        return None
    return db.open_database(config.db_path)


# --- check --------------------------------------------------------------------------------------


@command("check", "zkontrolovat databázi, soubory knihovny a mezipaměť náhledů")
@arguments(lambda p: p.add_argument(
    "--fix", action="store_true",
    help="smazat záznamy chybějících souborů a odstranit osiřelé soubory a složky"))
def check(config: Config, args: argparse.Namespace) -> int:
    conn = _open(config)
    if conn is None:
        return 2
    try:
        problems = integrity.find_problems(conn, config)
        for problem in problems:
            print(problem.message)
        if not problems:
            print(f"V pořádku: žádné problémy v {config.data_path}.")
            return 0
        print(f"Nalezené problémy: {len(problems)}.")
        if args.fix:
            for action in integrity.fix(conn, config, problems):
                print(action)
            print("Opraveno.")
        else:
            print("Opravíte je příkazem „robeward check --fix“ (při zastaveném serveru).")
        return 1
    finally:
        conn.close()


# --- thumbs -------------------------------------------------------------------------------------


@command("thumbs", "velikost mezipaměti náhledů; --rebuild ji vytvoří znovu")
@arguments(lambda p: p.add_argument(
    "--rebuild", action="store_true",
    help="smazat mezipaměť a vykreslit náhledy stran PDF (160 a 320 px) a obálek (640 px)"))
def thumbs_command(config: Config, args: argparse.Namespace) -> int:
    if not args.rebuild:
        print(f"Mezipaměť náhledů: {fmt_filesize(thumbs.cache_size(config))} "
              f"({config.thumbs_dir})")
        return 0
    conn = _open(config)
    if conn is None:
        return 2
    try:
        rendered, failed = rebuild_thumbnails(conn, config)
    finally:
        conn.close()
    print(f"Vykresleno: {plural(rendered, 'náhled', 'náhledy', 'náhledů')}; "
          f"mezipaměť má {fmt_filesize(thumbs.cache_size(config))}.")
    if failed:
        print(f"Nepodařilo se vykreslit: {failed}.")
        return 1
    return 0


def rebuild_thumbnails(conn: sqlite3.Connection, config: Config,
                       echo: Callable[[str], None] = print) -> tuple[int, int]:
    """Clear the cache and render what the UI uses; returns (rendered, failed)."""
    storage.remove_tree(config.thumbs_dir)
    config.thumbs_dir.mkdir(parents=True, exist_ok=True)
    echo("Mezipaměť náhledů smazána.")
    rows = conn.execute(
        """
        SELECT f.*, p.name AS pattern_name FROM pattern_files f
        JOIN patterns p ON p.id = f.pattern_id ORDER BY f.pattern_id, f.id
        """
    ).fetchall()
    rendered = failed = 0
    for row in rows:
        file_type = filetypes.type_for_path(row["stored_path"])
        jobs = []
        if filetypes.is_pdf(file_type):
            jobs = [(page, width) for page in range(1, (row["page_count"] or 1) + 1)
                    for width in STRIP_WIDTHS]
        if row["is_cover"]:
            jobs += [(1, width) for width in COVER_WIDTHS if (1, width) not in jobs]
        if not jobs:
            continue
        done = sum(thumbs.thumbnail_path(config, row, page, width) is not None
                   for page, width in jobs)
        rendered += done
        failed += len(jobs) - done
        count = plural(done, "náhled", "náhledy", "náhledů")
        line = f"{row['pattern_name']} – {row['original_filename']}: {count}"
        if done < len(jobs):
            line += f" (chyba u {len(jobs) - done})"
        echo(line)
    return rendered, failed


# --- reindex ------------------------------------------------------------------------------------


@command("reindex", "znovu vytvořit vyhledávací index")
def reindex(config: Config, args: argparse.Namespace) -> int:
    conn = _open(config)
    if conn is None:
        return 2
    try:
        count = search.reindex_all(conn)
    finally:
        conn.close()
    print(f"Vyhledávací index obnoven: {plural(count, 'střih', 'střihy', 'střihů')}.")
    return 0
