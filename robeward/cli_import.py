"""``robeward import <path>...``: bulk import from the server machine (SPEC §6.5).

Same grouping, guessed modes, kind and cover suggestion as the import page, without review:
every supported file is staged (archives are unpacked and become folders), the tree is grouped,
``--single``/``--split`` override node modes, and each row is committed with
``bulk_import.commit_row``. Files whose hash already exists are skipped unless
``--allow-duplicates``, so running the same command again imports only the rows that failed.
Output for the user is Czech.
"""

import argparse
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from robeward import bulk_import, db, filetypes, importer, staging, storage
from robeward.config import Config
from robeward.models import ValidationError
from robeward.web.render import file_kind, plural, tag_kind


def _cli_module():
    # Under ``python -m robeward`` the CLI module runs as ``__main__``; register the command
    # there, not in a second copy imported as ``robeward.__main__``.
    main = sys.modules.get("__main__")
    spec = getattr(main, "__spec__", None)
    if spec is not None and spec.name == "robeward.__main__":
        return main
    import robeward.__main__ as cli

    return cli


command = _cli_module().command

TAG_OPTIONS = (("garment_type", "--garment-type"), ("audience", "--audience"),
               ("fabric", "--fabric"), ("general", "--tag"))
MODE_LABELS = {importer.SINGLE: "jeden střih", importer.SPLIT: "rozdělit podle složek"}


class UsageError(Exception):
    """A wrong argument; the message is printed and the exit status is 2."""


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", metavar="cesta",
                        help="složky, archivy (ZIP, TAR) nebo soubory k importu")
    parser.add_argument("--dry-run", action="store_true",
                        help="jen vypsat strom se seskupením a výsledné střihy, nic neimportovat")
    parser.add_argument("--single", action="append", default=[], metavar="cesta",
                        help="složku (nebo archiv) importovat jako jeden střih; cesta je "
                             "relativní ke kořeni importu, „.“ = celý kořen (opakovatelné)")
    parser.add_argument("--split", action="append", default=[], metavar="cesta",
                        help="složku (nebo archiv) rozdělit podle složek (opakovatelné)")
    parser.add_argument("--no-cover", action="store_true", help="nevytvářet náhledy")
    parser.add_argument("--allow-duplicates", action="store_true",
                        help="importovat i soubory, které už v knihovně jsou")
    for kind, option in TAG_OPTIONS:
        parser.add_argument(option, action="append", default=[], dest=kind,
                            metavar="název", help=f"{tag_kind(kind)} pro všechny střihy "
                            "(název nebo slug; neznámé se vytvoří; opakovatelné)")


# --- collecting the files -------------------------------------------------------------------


def collect(paths: list[str]) -> list[tuple[str, Path]]:
    """``(tree path, file on disk)`` for every file given or found in the given folders.

    A folder becomes a root named after the folder; files (and archives) given directly are
    loose files at the top. Two roots with the same name get " (2)", " (3)" … appended.
    """
    found: list[tuple[str, Path]] = []
    taken: set[str] = set()
    for raw in paths:
        path = Path(raw).expanduser()
        if not path.exists():
            raise UsageError(f"Cesta neexistuje: {raw}")
        path = path.resolve()
        name = _unique(path.name or "import", taken)
        if path.is_file():
            found.append((name, path))
            continue
        for folder, dirs, files in os.walk(path):
            dirs.sort()
            here = Path(folder)
            rel = here.relative_to(path).as_posix()
            prefix = name if rel == "." else f"{name}/{rel}"
            for filename in sorted(files):
                file_path = here / filename
                if file_path.is_symlink() or not file_path.is_file():
                    continue
                found.append((f"{prefix}/{filename}", file_path))
            # Hidden folders are listed once as skipped instead of being walked.
            for hidden in [d for d in dirs if filetypes.is_hidden_name(d)]:
                dirs.remove(hidden)
                found.append((f"{prefix}/{hidden}", here / hidden))
    return found


def _unique(name: str, taken: set[str]) -> str:
    candidate, n = name, 1
    while candidate in taken:
        n += 1
        candidate = f"{name} ({n})"
    taken.add(candidate)
    return candidate


def stage(conn: sqlite3.Connection, config: Config, files: list[tuple[str, Path]],
          to_upload: set[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Sources for ``importer.group_files``, staging the files that need it.

    Returns the sources and the ids of the created staging directories.
    """
    sources, upload_ids = [], []
    total = len(to_upload)
    done = 0
    for tree_path, disk_path in files:
        source: dict[str, Any] = {"path": tree_path, "size": None, "upload": None}
        if tree_path in to_upload:
            done += 1
            if sys.stderr.isatty():
                print(f"\rNačítám soubory {done}/{total}…", end="", file=sys.stderr, flush=True)
            result = staging.save_upload(config, conn, disk_path, disk_path.name, tree_path)
            if result.upload_id:
                upload_ids.append(result.upload_id)
            source["upload"] = bulk_import.upload_info(conn, config, result)
        sources.append(source)
    if total and sys.stderr.isatty():
        print(file=sys.stderr)
    return sources, upload_ids


# --- overrides --------------------------------------------------------------------------------


def _strip_archive(path: str) -> str:
    return "/".join(importer.file_stem(p) if importer.is_archive_name(p) else p
                    for p in path.split("/"))


def resolve_node(tree: importer.Tree, raw: str) -> list[str]:
    """Node paths a ``--single``/``--split`` argument names.

    Paths are relative to the import root (with one root folder) or start with a root's name;
    ``.`` names every root. An archive may be named with or without its extension.
    """
    roots = [n.path for n in tree.top.child_nodes() if n.kind == "root"]
    parts = importer.split_path(raw.strip())
    if not parts:  # "." or empty
        if not roots:
            raise UsageError("„.“ lze použít, jen když je zadaná složka.")
        return roots
    rel = "/".join(parts)
    candidates = [rel, *(f"{root}/{rel}" for root in roots)]
    for candidate in candidates:
        if candidate in tree.nodes and candidate:
            return [candidate]
    loose = {_strip_archive(path): path for path in tree.nodes if path}
    matches = [loose[c] for c in map(_strip_archive, candidates) if c in loose]
    if matches:
        return [matches[0]]
    raise UsageError(f"Složka „{raw}“ v importu není (nebo neobsahuje žádné podporované soubory).")


def build_state(tree: importer.Tree, args: argparse.Namespace) -> importer.ImportState:
    modes = {}
    for mode, values in ((importer.SINGLE, args.single), (importer.SPLIT, args.split)):
        for raw in values:
            for node_path in resolve_node(tree, raw):
                modes[node_path] = mode
    defaults = {kind: importer.clean_tag_names(getattr(args, kind) or [])
                for kind, _ in TAG_OPTIONS}
    return importer.ImportState(modes=modes, defaults=defaults,
                                allow_duplicates=args.allow_duplicates)


# --- output -----------------------------------------------------------------------------------


def _file_line(rf: importer.RowFile, row: importer.Row, indent: str) -> str:
    f = rf.file
    rel = (f.path[len(row.node) + 1:] if row.origin == "node" and f.path.startswith(row.node + "/")
           else f.name)
    notes = [file_kind(rf.kind).lower()]
    if f.paper_size:
        notes.append(f.paper_size)
    if rf.is_cover:
        notes.append("náhled" if rf.included else "jen náhled")
    if f.error:
        notes.append(f"odmítnuto: {f.error}")
    elif f.duplicates:
        notes.append("duplicitní (" + ", ".join(d["pattern_name"] for d in f.duplicates) + ")"
                     + ("" if rf.included else ", přeskočí se"))
    return f"{indent}  {'·' if rf.included else '-'} {rel}  [{', '.join(notes)}]"


def print_tree(proposal: importer.Proposal, no_cover: bool) -> None:
    for item, row in _items_with_rows(proposal):
        indent = "  " * max(item["depth"], 0)
        if item["type"] == "node":
            note = "" if item["chosen"] else (
                " (výchozí)" if item["kind"] == "root" else " (odhad)")
            print(f"{indent}{_node_label(item)}  {MODE_LABELS[item['mode']]}{note}")
            continue
        label = f"{indent}→ „{row.name}“"
        if row.switch:
            sw = row.switch
            note = "" if sw["chosen"] else (" (výchozí)" if sw["kind"] == "root" else " (odhad)")
            mode = MODE_LABELS[sw["mode"]] + note if not sw["pending"] else ""
            label = f"{indent}{_node_label(sw)}  {mode} → „{row.name}“"
        status = {importer.EXCLUDED: "  — přeskočí se (žádný soubor k importu)",
                  importer.DONE: "  — už importováno"}.get(row.status, "")
        cover = "" if no_cover or row.status != importer.READY or not row.cover_file else (
            f", náhled: {row.cover_file.file.name}")
        count = plural(len(row.included_files), "soubor", "soubory", "souborů")
        print(f"{label}  ({count}{cover}){status}")
        for rf in row.files:
            print(_file_line(rf, row, indent))


def _node_label(node: dict[str, Any]) -> str:
    """``Ella/`` for a folder, ``Ella.zip/`` for an archive (as named by --single/--split)."""
    return node["path"].rsplit("/", 1)[-1] + "/"


def _items_with_rows(proposal: importer.Proposal):
    rows = iter(proposal.rows)
    for item in proposal.items:
        yield item, next(rows) if item["type"] == "row" else None


def print_skipped(skipped: list[dict[str, str]]) -> None:
    if not skipped:
        return
    print(f"\nPřeskočené soubory ({len(skipped)}):")
    for entry in skipped:
        print(f"  {entry['path']}: {entry['reason']}")


# --- the command ------------------------------------------------------------------------------


def run(config: Config, args: argparse.Namespace) -> int:
    try:
        files = collect(args.paths)
    except UsageError as exc:
        print(exc, file=sys.stderr)
        return 2
    config.ensure_dirs()
    conn = db.open_database(config.db_path)
    upload_ids: list[str] = []
    try:
        first = importer.group_files({"path": p, "size": None} for p, _ in files)
        sources, upload_ids = stage(conn, config, files, set(first.upload))
        tree = importer.group_files(sources)
        try:
            state = build_state(tree, args)
            if not args.dry_run:
                # Resolve the default tags up front: a bad name fails before anything is saved.
                bulk_import.resolve_tags(conn, state.defaults)
        except UsageError as exc:
            print(exc, file=sys.stderr)
            return 2
        except ValidationError as exc:
            print(f"Neplatný štítek: {exc.errors.get('tags', exc)}", file=sys.stderr)
            return 2
        proposal = importer.propose(tree, state)
        if args.dry_run:
            print_tree(proposal, args.no_cover)
            print_skipped(proposal.skipped)
            counts = proposal.counts()
            print("\nZkušební běh, nic se neimportovalo: "
                  + plural(counts[importer.READY], "střih k importu", "střihy k importu",
                           "střihů k importu")
                  + (", " + plural(counts[importer.EXCLUDED], "řádek se přeskočí",
                                   "řádky se přeskočí", "řádků se přeskočí")
                     if counts[importer.EXCLUDED] else "") + ".")
            return 0
        return _import(conn, config, proposal, args.no_cover)
    finally:
        conn.close()
        # Saved patterns hold their own copies; nothing in staging is needed any more.
        for upload_id in upload_ids:
            storage.remove_tree(config.staging_dir / upload_id)


run.add_arguments = add_arguments
command("import", "hromadně importovat střihy ze složek a archivů")(run)


def _import(conn: sqlite3.Connection, config: Config, proposal: importer.Proposal,
            no_cover: bool) -> int:
    imported = failed = skipped = 0
    for row in proposal.rows:
        if row.status != importer.READY:
            skipped += 1
            reason = ("už importováno" if row.status == importer.DONE
                      else "žádný soubor k importu (duplicitní nebo odmítnuté soubory)")
            print(f"- {row.name}: přeskočeno – {reason}")
            continue
        spec = row.commit_spec()
        if no_cover:
            spec["cover"] = None
        result = bulk_import.commit_row(conn, config, spec)
        if result.ok:
            imported += 1
            warning = f" ({result.warning})" if result.warning else ""
            print(f"✓ {row.name} → střih č. {result.pattern_id}{warning}")
        else:
            failed += 1
            print(f"✗ {row.name}: {result.error_text()}")
    print_skipped(proposal.skipped)
    print("\n" + bulk_import.summary_text(imported, failed, skipped) + ".")
    return 1 if failed else 0
