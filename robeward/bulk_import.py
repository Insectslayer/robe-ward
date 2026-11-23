"""Bulk import (SPEC §6.5): loading staged uploads into the import tree and committing rows.

Shared by the web page (``POST /import/proposal`` and ``POST /import``) and the CLI
(``robeward import``). The grouping itself lives in ``importer`` (pure functions).

Committing one row:

- the row is ``{"name", "tags": {kind: [names]}, "files": [{"staged_id", "kind"}],
  "cover": {"staged_id"} | None}`` (``importer.Row.commit_spec``);
- tags are given by name and resolved with ``tags.find_or_create`` (names and built-in slugs,
  unknown names are created);
- the pattern is saved atomically by ``patterns.create(..., cover_optional=True)``; a cover that
  can't be generated is not fatal (``warning``);
- each saved staged file gets an import marker (``staging.mark_imported``), so committing the
  same row again answers "already imported as pattern X" instead of creating a duplicate.
"""

import sqlite3
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from robeward import importer, staging
from robeward.config import Config
from robeward.models import ValidationError
from robeward.models import patterns as patterns_model
from robeward.models import tags as tags_model
from robeward.web.render import plural

IMPORTED = "imported"
ALREADY_IMPORTED = "already_imported"
MISSING_UPLOADS = "missing_uploads"
INVALID = "invalid"

MSG_NO_FILES = "Řádek neobsahuje žádný soubor k importu."
MSG_COVER_FAILED = "Náhled se nepodařilo vytvořit, střih je importován bez náhledu."
MSG_MISSING = ("Některé nahrané soubory už na serveru nejsou (např. po restartu), "
               "je třeba je nahrát znovu.")

# Commits are checked and saved under one lock, so a double-clicked commit can't create the
# pattern twice (the server runs sync routes in a thread pool, the CLI is single-threaded).
_commit_lock = threading.Lock()


@dataclass
class CommitResult:
    status: str  # IMPORTED, ALREADY_IMPORTED, MISSING_UPLOADS or INVALID
    pattern_id: int | None = None
    pattern_name: str | None = None
    errors: dict[str, str] = field(default_factory=dict)  # field → Czech message (INVALID)
    missing: list[str] = field(default_factory=list)  # staged ids (MISSING_UPLOADS)
    warning: str | None = None
    message: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in (IMPORTED, ALREADY_IMPORTED)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "pattern_id": self.pattern_id,
            "pattern_name": self.pattern_name,
            "url": f"/patterns/{self.pattern_id}" if self.pattern_id else None,
            "errors": self.errors,
            "missing": self.missing,
            "warning": self.warning,
            "message": self.message,
        }

    def error_text(self) -> str:
        """One line for the CLI."""
        if self.status == INVALID:
            return " ".join(dict.fromkeys(self.errors.values()))
        return self.message or ""


def resolve_tags(conn: sqlite3.Connection, tags: Mapping[str, Iterable[str]]) -> list[int]:
    """Tag ids for ``{kind: [names]}``; names match tag names or built-in slugs, unknown
    names become new tags. Raises ``ValidationError`` (key ``tags``) for an invalid name."""
    ids: list[int] = []
    for kind in importer.TAG_KINDS:
        for name in importer.clean_tag_names(tags.get(kind) or []):
            try:
                ids.append(tags_model.find_or_create(conn, kind, name))
            except ValidationError as exc:
                raise ValidationError({"tags": f"„{name[:40]}“: {exc.errors['name']}"}) from exc
    return list(dict.fromkeys(ids))


def _parse_spec(
    spec: Mapping[str, Any],
) -> tuple[str, dict[str, list[str]], list[dict], str | None]:
    name = spec.get("name")
    name = name if isinstance(name, str) else ""
    raw_tags = spec.get("tags") if isinstance(spec.get("tags"), Mapping) else {}
    tags = {kind: [str(t) for t in raw_tags.get(kind) or [] if isinstance(t, str)]
            for kind in importer.TAG_KINDS if isinstance(raw_tags.get(kind), list)}
    files = []
    for item in spec.get("files") or []:
        if isinstance(item, Mapping) and isinstance(item.get("staged_id"), str):
            new = {"staged_id": item["staged_id"]}
            if isinstance(item.get("kind"), str) and item["kind"]:
                new["kind"] = item["kind"]
            files.append(new)
    cover = spec.get("cover")
    cover_id = (cover["staged_id"] if isinstance(cover, Mapping)
                and isinstance(cover.get("staged_id"), str) else None)
    return name, tags, files, cover_id


def already_imported(conn: sqlite3.Connection, config: Config,
                     staged_ids: Iterable[str]) -> dict | None:
    """The pattern one of these staged files was already saved into (if it still exists)."""
    for staged_id in staged_ids:
        pattern_id = staging.imported_pattern(config, staged_id)
        if pattern_id is not None:
            row = patterns_model.get(conn, pattern_id, include_deleted=True)
            if row is not None:
                return row
    return None


def commit_row(conn: sqlite3.Connection, config: Config, spec: Mapping[str, Any]) -> CommitResult:
    """Import one row as a new pattern (see the module docstring)."""
    name, tags, files, cover_id = _parse_spec(spec)
    staged_ids = list(dict.fromkeys([*(f["staged_id"] for f in files),
                                     *([cover_id] if cover_id else [])]))
    with _commit_lock:
        existing = already_imported(conn, config, staged_ids)
        if existing is not None:
            return CommitResult(ALREADY_IMPORTED, existing["id"], existing["name"],
                                message=f"Už importováno jako střih „{existing['name']}“.")
        errors = patterns_model.PatternInput(name=name).validate()
        if not files:
            errors["files"] = MSG_NO_FILES
        if errors:
            return CommitResult(INVALID, errors=errors)
        try:
            staging.require_staged(config, staged_ids)
            data = patterns_model.PatternInput(name=name, tag_ids=resolve_tags(conn, tags))
            pattern_id = patterns_model.create(
                conn, config, data, files, {"staged_id": cover_id} if cover_id else None,
                cover_optional=True)
        except staging.MissingUploads as exc:
            return CommitResult(MISSING_UPLOADS, missing=exc.staged_ids, message=MSG_MISSING)
        except ValidationError as exc:
            return CommitResult(INVALID, errors=exc.errors)
        for staged_id in staged_ids:
            staging.mark_imported(config, staged_id, pattern_id)
    detail = patterns_model.detail(conn, pattern_id)
    warning = MSG_COVER_FAILED if cover_id and detail and detail["cover"] is None else None
    return CommitResult(IMPORTED, pattern_id, detail["pattern"]["name"] if detail else name,
                        warning=warning)


# --- loading uploads into the tree --------------------------------------------------------------


def staged_info(conn: sqlite3.Connection, config: Config,
                staged: staging.StagedFile) -> dict[str, Any]:
    """A staged file for ``importer.group_files``: import marker and current duplicates.

    Duplicates are looked up again (a row committed meanwhile may hold the same file); the
    pattern the file itself was imported into doesn't count.
    """
    data = staged.as_dict()
    imported = staging.imported_pattern(config, staged.id)
    if imported is not None and patterns_model.get(conn, imported, include_deleted=True) is None:
        imported = None
    data["imported_pattern"] = imported
    data["duplicates"] = [d for d in staging.find_duplicates(conn, staged.sha256)
                          if d["pattern_id"] != imported]
    return data


def upload_info(conn: sqlite3.Connection, config: Config,
                result: staging.UploadResult) -> dict[str, Any]:
    """An upload result for ``importer.group_files``."""
    if result.error:
        return {"files": [], "skipped": [], "error": result.error}
    return {"files": [staged_info(conn, config, f) for f in result.files],
            "skipped": list(result.skipped), "error": None}


def load_sources(conn: sqlite3.Connection, config: Config,
                 picked: Iterable[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Sources for ``importer.group_files`` from the page's picked files.

    Each picked file is ``{"path", "size", "upload_id"?, "error"?}``. Returns the sources and
    the paths whose upload expired (staging cleaned up): those are uploaded again.
    """
    sources, expired = [], []
    for item in picked:
        path = str(item.get("path") or "")
        size = item.get("size") if isinstance(item.get("size"), int) else None
        upload = None
        upload_id = item.get("upload_id")
        error = item.get("error")
        if isinstance(upload_id, str) and upload_id:
            result = staging.get_upload(config, upload_id)
            if result is None:
                expired.append(path)
            else:
                upload = upload_info(conn, config, result)
        elif isinstance(error, str) and error:
            upload = {"files": [], "skipped": [], "error": error[:500]}
        sources.append({"path": path, "size": size, "upload": upload})
    return sources, expired


def summary_text(imported: int, failed: int, skipped: int = 0) -> str:
    """Czech result counts, e.g. "18 importováno, 2 selhalo"."""
    parts = [plural(imported, "importován", "importovány", "importováno"),
             plural(failed, "selhal", "selhaly", "selhalo")]
    if skipped:
        parts.append(plural(skipped, "přeskočen", "přeskočeny", "přeskočeno"))
    return ", ".join(parts)
