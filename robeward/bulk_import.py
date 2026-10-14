"""Bulk import (SPEC §6.5): turning a reviewed row into a pattern, and the CLI flow.

The grouping rule itself lives in `robeward.importer.group_files` (pure); this module
adds the parts that touch the database and the filesystem, shared by the web UI
(`web/routes/imports.py`) and `robeward import`.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from robeward import importer, pdf, storage
from robeward.config import Config
from robeward.models import files as files_model
from robeward.models import patterns as patterns_model
from robeward.models import tags as tags_model
from robeward.models.editor import FileEntry, PatternChanges, save_pattern

log = logging.getLogger(__name__)

MAX_NAME_LEN = 200
MAX_DESIGNER_LEN = 200


@dataclass
class ImportRow:
    """A pattern to create: fields, tag refs per kind (ids or names to get-or-create)
    and staged files (`FileEntry` with key "upload:<token>")."""

    name: str
    designer: str | None = None
    tags: dict[str, list[int | str]] = field(default_factory=dict)
    files: list[FileEntry] = field(default_factory=list)


def import_row(conn: sqlite3.Connection, config: Config, row: ImportRow) -> int:
    """Create the pattern in its own transaction (via `save_pattern`); returns its id.
    Raises ValidationError or storage.StorageError; nothing is kept on failure."""
    fields = patterns_model.PatternFields(name=row.name, designer=row.designer,
                                          currency=config.currency)
    changes = PatternChanges(fields=fields, tags={k: list(v) for k, v in row.tags.items()},
                             files=list(row.files), cover_source="auto")
    return save_pattern(conn, config, changes)


# --- CLI -----------------------------------------------------------------------------------

@dataclass
class CliResult:
    imported: list[tuple[int, str, int]] = field(default_factory=list)  # (id, name, n files)
    planned: list[importer.ProposedPattern] = field(default_factory=list)  # dry run
    duplicates: list[importer.ProposedFile] = field(default_factory=list)
    skipped: list[importer.SkippedFile] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)  # (path or pattern, message)


def collect_sources(paths: list[Path]) -> tuple[list[importer.SourceFile], list[tuple[str, str]]]:
    """Files to import from CLI arguments. A file argument is a loose file; a directory
    argument is an import root (walked recursively, following no symlinked directories).
    Returns (sources with absolute paths as `ref`, errors)."""
    sources: list[importer.SourceFile] = []
    errors: list[tuple[str, str]] = []
    for i, arg in enumerate(paths):
        if arg.is_file():
            sources.append(importer.SourceFile(path=storage.printable_name(arg.name),
                                               ref=str(arg.resolve())))
        elif arg.is_dir():
            root = arg.resolve()
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames.sort()
                for name in sorted(filenames):
                    full = Path(dirpath) / name
                    if not full.is_file():
                        continue
                    rel = storage.printable_name(full.relative_to(root).as_posix())
                    sources.append(importer.SourceFile(path=rel, ref=str(full), root=f"{i}"))
        else:
            errors.append((str(arg), "no such file or directory"))
    return sources, errors


def _inspect_sources(sources: list[importer.SourceFile]) -> list[tuple[str, str]]:
    """Fill sha256 and page size of the PDFs among `sources` (in place); invalid PDFs are
    removed from the list and returned as errors."""
    errors = []
    for src in list(sources):
        parts = importer.split_path(src.path)
        if not parts or importer.skip_reason(parts):
            continue  # reported as skipped by the grouping
        path = Path(src.ref)
        try:
            info = pdf.inspect(path)
            src.sha256 = storage.sha256_file(path)
        except (pdf.InvalidPdf, OSError) as exc:
            log.info("Not importing %s: %s", path, exc)
            errors.append((src.ref, "not a PDF file, or it can't be opened"))
            sources.remove(src)
            continue
        src.page_width_mm, src.page_height_mm = info.page_width_mm, info.page_height_mm
    return errors


def run_cli_import(conn: sqlite3.Connection, config: Config, paths: list[Path], *,
                   dry_run: bool = False, designer: str | None = None,
                   tag_defaults: dict[str, list[str]] | None = None) -> CliResult:
    """Group the files under `paths` and import every pattern that isn't fully made of
    duplicates (duplicate files are left out of their pattern). Originals are only read."""
    result = CliResult()
    sources, result.errors = collect_sources(paths)
    result.errors += _inspect_sources(sources)
    proposal = importer.group_files(
        sources, lambda sha: files_model.find_duplicates(conn, sha))
    result.skipped = proposal.skipped
    tags = {k: list(v) for k, v in (tag_defaults or {}).items() if v}
    for pattern in proposal.patterns:
        result.duplicates += [f for f in pattern.files if f.excluded]
        files = [f for f in pattern.files if not f.excluded]
        if not files:
            continue
        if dry_run:
            pattern.files = files
            result.planned.append(pattern)
            continue
        tokens: list[str] = []
        try:
            entries = []
            for f in files:
                with open(f.ref, "rb") as stream:
                    meta = files_model.stage_pdf(config, stream, f.filename)
                tokens.append(meta["upload_id"])
                entries.append(FileEntry(key=f"upload:{meta['upload_id']}", role=f.role))
            name = pattern.name[:MAX_NAME_LEN].strip() or files[0].filename
            pid = import_row(conn, config, ImportRow(name=name, designer=designer,
                                                     tags=tags, files=entries))
        except Exception as exc:  # one failing pattern must not stop the others
            log.warning("Import of %s failed", pattern.folder or files[0].path, exc_info=True)
            result.errors.append((pattern.folder or files[0].path, str(exc) or type(exc).__name__))
            for token in tokens:
                storage.discard_staged(config, token)
            continue
        result.imported.append((pid, name, len(files)))
    return result


def print_summary(result: CliResult, out: TextIO, dry_run: bool = False) -> None:
    def where(f: importer.ProposedFile) -> str:
        if f.library_duplicates:
            d = f.library_duplicates[0]
            return f"already in the library (pattern {d['pattern_id']}: {d['pattern_name']})"
        return f"same file as {f.batch_duplicate_of}"

    if dry_run:
        print(f"Dry run: would import {len(result.planned)} patterns", file=out)
        for p in result.planned:
            print(f"  {p.name}", file=out)
            for f in p.files:
                print(f"    [{f.role}] {f.path}", file=out)
    else:
        print(f"Imported {len(result.imported)} patterns", file=out)
        for pid, name, n in result.imported:
            print(f"  #{pid} {name} ({n} files)", file=out)
    if result.duplicates:
        print(f"Skipped {len(result.duplicates)} duplicate files", file=out)
        for f in result.duplicates:
            print(f"  {f.path}: {where(f)}", file=out)
    if result.skipped:
        print(f"Skipped {len(result.skipped)} other files", file=out)
        for s in result.skipped:
            reason = "hidden or system file" if s.reason == importer.SKIP_HIDDEN else "not a PDF"
            print(f"  {s.path}: {reason}", file=out)
    if result.errors:
        print(f"Errors: {len(result.errors)}", file=out)
        for what, message in result.errors:
            print(f"  {storage.printable_name(what)}: {storage.printable_name(message)}",
                  file=out)


def resolve_cli_tags(values: dict[str, list[str]]) -> dict[str, list]:
    """Tag defaults from the command line, unchanged (names/slugs are matched and unknown
    ones created by `save_pattern` → `tags.resolve_tag_refs`). Validates lengths early."""
    out: dict[str, list] = {}
    for kind, names in values.items():
        clean = [" ".join(n.split()) for n in names if n and n.strip()]
        for n in clean:
            if len(n) > tags_model.MAX_TAG_LEN:
                raise ValueError(f"tag name too long: {n!r}")
        out[kind] = clean
    return out
