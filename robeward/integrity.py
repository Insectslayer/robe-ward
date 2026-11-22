"""Integrity check of the data directory (SPEC §11, ``robeward check``).

Finds ``pattern_files`` rows whose stored file is missing, entries in ``library/`` that no row
refers to, and thumbnail cache entries of files that no longer exist. ``fix`` deletes those rows
and removes the orphaned entries; it only ever removes paths inside the data directory, and
symlinks are removed themselves, never followed. Meant to run while the server is stopped.
"""

import logging
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from robeward import db, storage
from robeward.config import Config

log = logging.getLogger(__name__)

MISSING_FILE = "missing_file"
ORPHAN_FILE = "orphan_file"
ORPHAN_THUMBS = "orphan_thumbs"


@dataclass
class Problem:
    kind: str  # MISSING_FILE, ORPHAN_FILE or ORPHAN_THUMBS
    path: Path  # absolute path (for a missing file: where it should be)
    message: str  # Czech, for the CLI
    file_id: int | None = None


def _rel(config: Config, path: Path) -> str:
    try:
        return path.relative_to(config.data_path).as_posix()
    except ValueError:
        return str(path)


def _describe(entry: Path) -> str:
    if entry.is_symlink():
        return "Symbolický odkaz"
    if entry.is_dir():
        return "Složka"
    return "Soubor"


def find_problems(conn: sqlite3.Connection, config: Config) -> list[Problem]:
    """All problems, in a stable order: missing files, library orphans, thumbnail orphans."""
    problems: list[Problem] = []
    referenced: set[str] = set()  # stored paths (relative to library/) of files that exist
    good_ids: set[int] = set()
    rows = conn.execute(
        """
        SELECT f.id, f.pattern_id, f.stored_path, f.original_filename, p.name AS pattern_name
        FROM pattern_files f JOIN patterns p ON p.id = f.pattern_id ORDER BY f.id
        """
    ).fetchall()
    for row in rows:
        stored = row["stored_path"] or ""
        path = config.library_dir / stored
        parts = PurePosixPath(stored).parts
        inside = bool(stored) and ".." not in parts and not PurePosixPath(stored).is_absolute()
        # A regular file inside the library (a symlink counts as missing: it isn't ours).
        if inside and path.is_file() and not path.is_symlink() and storage.is_within(
                path, config.library_dir):
            referenced.add(PurePosixPath(stored).as_posix())
            good_ids.add(row["id"])
            continue
        name = row["original_filename"] or PurePosixPath(stored).name
        problems.append(Problem(
            MISSING_FILE, path,
            f"Chybí soubor {_rel(config, path) if inside else repr(stored)} "
            f"(soubor #{row['id']} „{name}“ střihu #{row['pattern_id']} "
            f"„{row['pattern_name']}“).",
            file_id=row["id"],
        ))

    pattern_ids = {r[0] for r in conn.execute("SELECT id FROM patterns")}
    problems.extend(_library_orphans(config, pattern_ids, referenced))
    problems.extend(_thumb_orphans(config, good_ids))
    return problems


def _orphan(config: Config, entry: Path, why: str) -> Problem:
    return Problem(ORPHAN_FILE, entry, f"{_describe(entry)} {why}: {_rel(config, entry)}")


def _scan(directory: Path) -> list[Path]:
    try:
        return sorted(Path(e.path) for e in os.scandir(directory))
    except FileNotFoundError:
        return []


def _real_dir(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _library_orphans(config: Config, pattern_ids: set[int],
                     referenced: set[str]) -> list[Problem]:
    """Entries of ``library/<pattern_id>/files/`` without a row, and anything else in there."""
    problems = []
    if not _real_dir(config.library_dir):
        return problems
    for pattern_dir in _scan(config.library_dir):
        name = pattern_dir.name
        if not (name.isdigit() and int(name) in pattern_ids and _real_dir(pattern_dir)):
            problems.append(_orphan(config, pattern_dir, "bez střihu v databázi"))
            continue
        for entry in _scan(pattern_dir):
            if entry.name != "files" or not _real_dir(entry):
                problems.append(_orphan(config, entry, "navíc ve složce střihu"))
                continue
            for item in _scan(entry):
                rel = f"{name}/files/{item.name}"
                if rel not in referenced:
                    problems.append(_orphan(config, item, "bez záznamu v databázi"))
    return problems


def _thumb_orphans(config: Config, good_ids: set[int]) -> list[Problem]:
    problems = []
    if not _real_dir(config.thumbs_dir):
        return problems
    for entry in _scan(config.thumbs_dir):
        name = entry.name
        if name.isdigit() and int(name) in good_ids and _real_dir(entry):
            continue
        problems.append(Problem(
            ORPHAN_THUMBS, entry,
            f"Náhledy neexistujícího souboru: {_rel(config, entry)}"
            if name.isdigit() else
            f"{_describe(entry)} v mezipaměti náhledů navíc: {_rel(config, entry)}",
        ))
    return problems


def _safe_to_remove(config: Config, path: Path) -> bool:
    """True if ``path`` (not following a final symlink) lies inside the data directory."""
    if path.name in ("", ".", ".."):
        return False
    try:
        parent = path.parent.resolve()
        parent.relative_to(config.data_path.resolve())
    except (OSError, ValueError):
        return False
    return parent / path.name != config.data_path.resolve()


def fix(conn: sqlite3.Connection, config: Config, problems: list[Problem]) -> list[str]:
    """Repair ``problems``; returns the actions taken (Czech), one line each."""
    actions = []
    missing = [p for p in problems if p.kind == MISSING_FILE and p.file_id is not None]
    if missing:
        with db.transaction(conn):
            for problem in missing:
                conn.execute("DELETE FROM pattern_files WHERE id = ?", (problem.file_id,))
                actions.append(f"Smazán záznam souboru #{problem.file_id}.")
    # (Thumbnails of the missing files were already reported as orphans.)
    for problem in problems:
        if problem.kind == MISSING_FILE:
            continue
        path = problem.path
        if not os.path.lexists(path):
            continue
        if not _safe_to_remove(config, path):
            actions.append(f"Přeskočeno (mimo datovou složku): {path}")
            continue
        what = _describe(path)
        storage.remove_tree(path)
        if os.path.lexists(path):
            actions.append(f"Nepodařilo se odstranit: {_rel(config, path)}")
            log.warning("cannot remove %s", path)
        else:
            actions.append(f"Odstraněno ({what.lower()}): {_rel(config, path)}")
    return actions
