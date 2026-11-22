"""Import helpers shared by Add, bulk import and the CLI.

- ``suggest_kind``: the suggested file kind from the filename and type (SPEC §6.4.1);
- ``suggest_cover``: the file to generate the cover from (SPEC §6.4.2).

The bulk-import tree grouping (``group_files``, §6.5) belongs in this module too.
"""

import re
from collections.abc import Callable, Iterable
from typing import Any

from robeward import czech, filetypes, pdf

#: Instructions keywords (§6.4.1), compared case- and diacritic-insensitively.
INSTRUCTIONS_KEYWORDS = frozenset(
    czech.fold(word)
    for word in ("návod", "instrukce", "postup", "instructions", "instruction", "manual",
                 "tutorial", "guide", "anleitung")
)
_WORD_SEPARATORS = re.compile(r"[\s_\-.]+")


def filename_words(name: str) -> list[str]:
    """Folded words of a filename, split on whitespace, ``_``, ``-`` and ``.``."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    return [w for w in _WORD_SEPARATORS.split(czech.fold(base)) if w]


def has_instructions_keyword(name: str) -> bool:
    return any(word in INSTRUCTIONS_KEYWORDS for word in filename_words(name))


def suggest_kind(
    original_name: str,
    type: str | None,
    page_width_mm: float | None = None,
    page_height_mm: float | None = None,
) -> str:
    """Suggest ``instructions``, ``pattern`` or ``other`` for a file (§6.4.1; never ``cover``).

    1. an instructions keyword in the filename → ``instructions``;
    2. image or text → ``other``;
    3. PDF larger than A3 → ``pattern``; 4. any other PDF → ``pattern``.
    """
    if has_instructions_keyword(original_name):
        return "instructions"
    if type != filetypes.FileType.PDF:
        return "other"
    if (page_width_mm is not None and page_height_mm is not None
            and pdf.is_larger_than_a3(page_width_mm, page_height_mm)):
        return "pattern"  # rule 3: large-format PDFs are pattern sheets
    return "pattern"


def _field(item: Any, names: tuple[str, ...]) -> Any:
    for name in names:
        if isinstance(item, dict):
            if name in item:
                return item[name]
        elif hasattr(item, name):
            return getattr(item, name)
    return None


def _default_name(item: Any) -> str:
    return _field(item, ("name", "original_name", "original_filename")) or ""


def _default_type(item: Any) -> str | None:
    return _field(item, ("type",))


def _default_kind(item: Any) -> str | None:
    return _field(item, ("kind", "suggested_kind"))


def suggest_cover[T](
    files: Iterable[T],
    *,
    name_of: Callable[[T], str] = _default_name,
    type_of: Callable[[T], str | None] = _default_type,
    kind_of: Callable[[T], str | None] = _default_kind,
) -> T | None:
    """Pick the file to generate the cover from (§6.4.2), or ``None`` for no cover.

    The first image; else the first ``instructions`` PDF or image; else the first ``pattern``
    PDF. "First" is by name in Czech alphabetical order. Items may be ``StagedFile`` objects or
    dicts; by default the name is read from ``name``/``original_name``/``original_filename``, the
    type from ``type`` and the kind from ``kind``/``suggested_kind`` (override with ``name_of``,
    ``type_of`` and ``kind_of``).
    """
    ordered = sorted(files, key=lambda f: czech.sort_key(name_of(f)))
    rules: tuple[Callable[[T], bool], ...] = (
        lambda f: filetypes.is_image(type_of(f)),
        lambda f: kind_of(f) == "instructions" and type_of(f) in filetypes.COVER_SOURCE_TYPES,
        lambda f: kind_of(f) == "pattern" and filetypes.is_pdf(type_of(f)),
    )
    for rule in rules:
        for item in ordered:
            if rule(item):
                return item
    return None
