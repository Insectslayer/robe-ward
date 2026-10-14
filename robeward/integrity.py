"""Integrity check of the data directory against the database (`robeward check`, SPEC §11).

Problems found:

- `missing_file`: a `pattern_files` row whose stored PDF is missing (or whose path is invalid).
- `orphan_path`: a file or directory in `library/` (or the thumbnail cache) with no DB row.
- `stale_chart`: size-chart rows for sizes the pattern no longer includes.
- `missing_cover`: a pattern set to an uploaded cover whose image is missing.

`fix_problems` repairs them: rows of missing files and stale chart rows are deleted,
orphaned paths are removed, and patterns with a missing uploaded cover switch back to the
automatic cover. Nothing outside the data directory is ever touched (symbolic links are
removed as links, never followed).
"""

from __future__ import annotations

import contextlib
import shutil
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from robeward import storage
from robeward.config import Config
from robeward.db import transaction

MISSING_FILE = "missing_file"
ORPHAN_PATH = "orphan_path"
STALE_CHART = "stale_chart"
MISSING_COVER = "missing_cover"


@dataclass
class Problem:
    kind: str
    message: str
    pattern_id: int | None = None
    file_id: int | None = None
    size_id: int | None = None
    path: Path | None = None


@dataclass
class Report:
    problems: list[Problem] = field(default_factory=list)

    def of_kind(self, kind: str) -> list[Problem]:
        return [p for p in self.problems if p.kind == kind]


def _stored_file(config: Config, stored_path: str) -> Path | None:
    try:
        return storage.library_file(config, stored_path)
    except storage.StorageError:
        return None


def _orphans_in_library(config: Config, conn: sqlite3.Connection) -> list[Path]:
    root = config.library_path
    if not root.is_dir():
        return []
    pattern_ids = {r[0] for r in conn.execute("SELECT id FROM patterns")}
    uploaded = {r[0] for r in conn.execute(
        "SELECT id FROM patterns WHERE cover_source = 'upload'")}
    known_files = set()
    for (stored_path,) in conn.execute("SELECT stored_path FROM pattern_files"):
        path = _stored_file(config, stored_path)
        if path is not None:
            known_files.add(path)
    root_resolved = root.resolve()
    orphans: list[Path] = []
    for entry in sorted(root.iterdir()):
        pid = int(entry.name) if entry.name.isdigit() else None
        if entry.is_symlink() or not entry.is_dir() or pid not in pattern_ids:
            orphans.append(entry)
            continue
        for sub in sorted(entry.iterdir()):
            if sub.is_symlink() or not sub.is_dir() or sub.name not in ("files", "cover"):
                orphans.append(sub)
            elif sub.name == "files":
                for f in sorted(sub.iterdir()):
                    resolved = (root_resolved / entry.name / "files" / f.name)
                    if f.is_symlink() or not f.is_file() or resolved not in known_files:
                        orphans.append(f)
            else:  # cover/
                for f in sorted(sub.iterdir()):
                    if (f.is_symlink() or f.name != "cover.webp" or not f.is_file()
                            or pid not in uploaded):
                        orphans.append(f)
    return orphans


def _orphans_in_thumbs(config: Config, conn: sqlite3.Connection) -> list[Path]:
    root = config.cache_path / "thumbs"
    if not root.is_dir():
        return []
    file_ids = {r[0] for r in conn.execute("SELECT id FROM pattern_files")}
    return [e for e in sorted(root.iterdir())
            if e.is_symlink() or not e.is_dir() or not e.name.isdigit()
            or int(e.name) not in file_ids]


def check(conn: sqlite3.Connection, config: Config) -> Report:
    report = Report()
    add = report.problems.append

    for row in conn.execute("SELECT id, pattern_id, stored_path FROM pattern_files ORDER BY id"):
        path = _stored_file(config, row["stored_path"])
        if path is None or not path.is_file():
            add(Problem(MISSING_FILE, f"pattern {row['pattern_id']}: file {row['id']} is "
                        f"missing ({row['stored_path']})", pattern_id=row["pattern_id"],
                        file_id=row["id"]))

    for path in _orphans_in_library(config, conn):
        kind = "directory" if path.is_dir() and not path.is_symlink() else "file"
        add(Problem(ORPHAN_PATH, f"{kind} without a database row: "
                    f"{path.relative_to(config.data_path)}", path=path))
    for path in _orphans_in_thumbs(config, conn):
        add(Problem(ORPHAN_PATH, f"thumbnails of a deleted file: "
                    f"{path.relative_to(config.data_path)}", path=path))

    for row in conn.execute(
            "SELECT DISTINCT m.pattern_id, m.size_id, s.label FROM pattern_measurements m "
            "JOIN sizes s ON s.id = m.size_id "
            "WHERE NOT EXISTS (SELECT 1 FROM pattern_sizes ps WHERE ps.pattern_id = "
            "m.pattern_id AND ps.size_id = m.size_id) ORDER BY m.pattern_id, m.size_id"):
        add(Problem(STALE_CHART, f"pattern {row['pattern_id']}: size chart has a row for size "
                    f"{row['label']!r}, which the pattern doesn't include",
                    pattern_id=row["pattern_id"], size_id=row["size_id"]))

    for row in conn.execute("SELECT id FROM patterns WHERE cover_source = 'upload' ORDER BY id"):
        if not storage.cover_path(config, row["id"]).is_file():
            add(Problem(MISSING_COVER, f"pattern {row['id']}: uploaded cover image is missing",
                        pattern_id=row["id"]))
    return report


def _remove_path(config: Config, path: Path) -> None:
    """Remove a file, directory tree or symlink inside the data directory."""
    data = config.data_path.resolve()
    parent = path.parent.resolve()
    if not (parent == data or parent.is_relative_to(data)):
        raise ValueError(f"refusing to remove {path}: outside the data directory")
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path)


def fix_problems(conn: sqlite3.Connection, config: Config, report: Report) -> list[str]:
    """Repair everything in `report`; returns a description of each action taken."""
    done: list[str] = []
    with transaction(conn):
        for p in report.of_kind(MISSING_FILE):
            conn.execute("UPDATE patterns SET cover_file_id = NULL WHERE cover_file_id = ?",
                         (p.file_id,))
            conn.execute("DELETE FROM pattern_files WHERE id = ?", (p.file_id,))
            done.append(f"removed the database row of missing file {p.file_id} "
                        f"(pattern {p.pattern_id})")
        for p in report.of_kind(STALE_CHART):
            conn.execute("DELETE FROM pattern_measurements WHERE pattern_id = ? AND size_id = ?",
                         (p.pattern_id, p.size_id))
            done.append(f"removed stale size-chart row of pattern {p.pattern_id} "
                        f"(size id {p.size_id})")
        for p in report.of_kind(MISSING_COVER):
            conn.execute("UPDATE patterns SET cover_source = 'auto' WHERE id = ?",
                         (p.pattern_id,))
            done.append(f"switched pattern {p.pattern_id} to the automatic cover")
    for p in report.of_kind(MISSING_FILE):
        storage.remove_thumbs(config, [p.file_id])
    for p in report.of_kind(ORPHAN_PATH):
        assert p.path is not None
        try:
            _remove_path(config, p.path)
        except (OSError, ValueError) as exc:
            done.append(f"could not remove {p.path}: {exc}")
        else:
            done.append(f"removed {p.path.relative_to(config.data_path)}")
    with contextlib.suppress(OSError):
        config.library_path.mkdir(parents=True, exist_ok=True)
    return done
