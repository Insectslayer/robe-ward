"""Factories for tests: staged uploads and patterns with files, tags and sizes.

Typical use::

    pid = create_pattern(conn, config, "Ella",
                         files={"Ella návod.pdf": pdfs.a4_pdf(), "Ella A0.pdf": pdfs.a0_pdf()},
                         cover="cover.jpg", extra={"cover.jpg": pdfs.jpeg_bytes()},
                         tags={"garment_type": ["Šaty"], "general": ["léto"]},
                         sizes={"EU": ["36", "38", "40"]})
"""

import io

from robeward import staging
from robeward.models import patterns
from robeward.models import tags as tags_model
from tests import pdfs


def stage(config, conn, data: bytes, name: str, rel_path: str | None = None):
    """Upload ``data`` to the staging area; returns the (first) ``StagedFile``."""
    result = staging.save_upload(config, conn, io.BytesIO(data), name, rel_path)
    assert result.error is None, result.error
    return result.files[0]


def stage_all(config, conn, data: bytes, name: str) -> list:
    """Upload ``data`` (e.g. an archive); returns all its staged files."""
    result = staging.save_upload(config, conn, io.BytesIO(data), name)
    assert result.error is None, result.error
    return result.files


def tag_ids(conn, tags: dict[str, list[str]]) -> list[int]:
    """Ids of tags given as ``{kind: [names]}`` (created when missing)."""
    return [tags_model.find_or_create(conn, kind, name)
            for kind, names in tags.items() for name in names]


def size_ids(conn, sizes: dict[str, list[str]]) -> list[int]:
    """Ids of existing sizes given as ``{system: [labels]}``."""
    ids = []
    for kind, labels in sizes.items():
        for label in labels:
            row = conn.execute("SELECT id FROM sizes WHERE kind = ? AND label = ?",
                               (kind, label)).fetchone()
            assert row is not None, (kind, label)
            ids.append(row[0])
    return ids


def create_pattern(
    conn,
    config,
    name: str = "Ella",
    *,
    files: dict[str, bytes | tuple[bytes, str]] | None = None,
    cover: str | None = None,
    extra: dict[str, bytes] | None = None,
    tags: dict[str, list[str]] | None = None,
    sizes: dict[str, list[str]] | None = None,
    **fields,
) -> int:
    """Create a pattern through ``patterns.create``; returns its id.

    ``files`` maps filenames to content, or to ``(content, kind)`` to override the suggested
    kind. ``cover`` names the file (from ``files`` or ``extra``) to make the cover from; files in
    ``extra`` are only uploaded, not stored ("Jen jako náhled"). Other keyword arguments are
    ``PatternInput`` fields (``notes``, ``is_made`` …).
    """
    staged = {}
    new_files = []
    for filename, value in (files or {}).items():
        data, kind = value if isinstance(value, tuple) else (value, None)
        item = stage(config, conn, data, filename)
        staged[filename] = item
        new_files.append({"staged_id": item.id, "kind": kind or item.suggested_kind})
    for filename, data in (extra or {}).items():
        staged[filename] = stage(config, conn, data, filename)
    cover_spec = {"staged_id": staged[cover].id} if cover else None
    data = patterns.PatternInput(
        name=name,
        tag_ids=tag_ids(conn, tags or {}),
        size_ids=size_ids(conn, sizes or {}),
        **fields,
    )
    return patterns.create(conn, config, data, new_files, cover_spec)


def sample_pattern(conn, config, name: str = "Ella") -> int:
    """A pattern with instructions, an A0 pattern PDF, a photo, a cover, tags and sizes."""
    return create_pattern(
        conn, config, name,
        files={f"{name} návod.pdf": pdfs.a4_pdf(pages=3), f"{name} A0.pdf": pdfs.a0_pdf(),
               "hotovo.png": pdfs.png_bytes()},
        cover="cover.jpg", extra={"cover.jpg": pdfs.jpeg_bytes((300, 400))},
        tags={"garment_type": ["Šaty"], "audience": ["Ženy"], "fabric": ["Úplet"]},
        sizes={"EU": ["36", "38", "40"], "Mezinárodní": ["S", "M"]},
        fabric_notes="2,4 m při šířce 140 cm", hardware="skrytý zip 40 cm",
    )
