"""Heuristics shared by the add form, bulk import and the CLI: file role suggestion and
pattern name from a filename (SPEC §6.4), and the grouping of a bulk import into proposed
patterns (SPEC §6.5; `group_files`).

Keyword lists are per language and always all applied, whatever the UI language.
Matching is case- and diacritic-insensitive.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from robeward import pdf

# Words that mark an instructions file, per language (normalized: lowercase, no accents).
INSTRUCTION_KEYWORDS: dict[str, list[str]] = {
    "en": ["instruction", "manual", "tutorial", "sewing guide", "booklet"],
    "de": ["anleitung", "anweisung"],
    "cs": ["navod", "instrukce"],
    "sk": ["navod"],
    "fr": ["notice", "explication"],
    "es": ["instrucciones"],
    "it": ["istruzioni"],
    "nl": ["handleiding", "instructie"],
    "pl": ["instrukcja"],
    "da": ["vejledning"],
    "sv": ["instruktion", "beskrivning"],
}

PROJECTOR_KEYWORDS: dict[str, list[str]] = {
    "en": ["projector"],
    "de": ["projektor", "beamer"],
    "cs": ["projektor"],
    "fr": ["projecteur"],
    "es": ["proyector"],
    "it": ["proiettore"],
}

# Additional tokens removed when deriving a pattern name from a filename.
_NAME_NOISE = ["copyshop", "copy shop", "a0", "a1", "a2", "a3", "a4", "us letter", "letter",
               "print at home", "printathome", "pattern pieces", "layers"]

ROLE_ORDER = ["instructions", "print", "copyshop", "projector", "other"]


def normalize(text: str) -> str:
    """Lowercase, strip diacritics, and turn separators (_ - . +) into spaces."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    base = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[\s_\-.+]+", " ", base).strip()


def _all(keywords: dict[str, list[str]]) -> list[str]:
    return sorted({k for words in keywords.values() for k in words}, key=len, reverse=True)


def _contains_any(text: str, keywords: dict[str, list[str]]) -> bool:
    norm = normalize(text)
    return any(k in norm for k in _all(keywords))


def suggest_role(filename: str, page_width_mm: float | None,
                 page_height_mm: float | None) -> str:
    """Role for a new file, in the order: ≥ A1 → copyshop; instructions keyword →
    instructions; projector keyword → projector; A4/Letter → print; else other."""
    if pdf.is_large_format(page_width_mm, page_height_mm):
        return "copyshop"
    if _contains_any(filename, INSTRUCTION_KEYWORDS):
        return "instructions"
    if _contains_any(filename, PROJECTOR_KEYWORDS):
        return "projector"
    if pdf.is_home_print(page_width_mm, page_height_mm):
        return "print"
    return "other"


def _strip_extension(filename: str) -> str:
    name = re.split(r"[/\\]", filename)[-1]
    stem, dot, ext = name.rpartition(".")
    return stem if dot and stem and len(ext) <= 5 else name


def _strip_punctuation(text: str) -> str:
    """Strip separators and *unbalanced* brackets at both ends: "(Ella" → "Ella", but
    "Top (1)" stays; empty brackets left by removed keywords ("Ella ()") go too."""
    pairs = {"(": ")", "[": "]"}
    while True:
        before = text
        text = re.sub(r"\(\s*\)|\[\s*\]", " ", text).strip(" ,;-")
        for o, c in pairs.items():
            if text.startswith(o) and text.count(o) > text.count(c):
                text = text[1:]
            if text.endswith(c) and text.count(c) > text.count(o):
                text = text[:-1]
            if (text.startswith(o) and text.endswith(c) and text.count(o) == 1
                    and text.count(c) == 1):
                text = text[1:-1]
            if text.startswith(c):
                text = text[1:]
            if text.endswith(o):
                text = text[:-1]
        if text == before:
            return text


def name_from_filename(filename: str) -> str:
    """Default pattern name: the filename without extension, role keywords and paper
    sizes, with separators turned into spaces. Falls back to the plain stem."""
    stem = _strip_extension(filename)
    words = re.sub(r"[_\-.+]+", " ", stem)
    words = re.sub(r"\s+", " ", words).strip()
    noise = _all(INSTRUCTION_KEYWORDS) + _all(PROJECTOR_KEYWORDS) + _NAME_NOISE
    # Match on a diacritic-free copy but cut from the original, word by word.
    tokens = words.split(" ")
    norm_tokens = [normalize(t.strip("()[]")) for t in tokens]
    keep = [True] * len(tokens)
    for i in range(len(tokens)):
        for n in (3, 2, 1):  # multi-word keywords first
            phrase = " ".join(norm_tokens[i:i + n])
            if len(norm_tokens[i:i + n]) == n and any(
                    phrase == k or (n == 1 and phrase.startswith(k) and len(k) >= 5)
                    for k in noise):
                for j in range(i, i + n):
                    keep[j] = False
                break
    result = _strip_punctuation(" ".join(t for t, k in zip(tokens, keep, strict=True) if k))
    return result or words or stem


# --- bulk import grouping (SPEC §6.5) ------------------------------------------------------
#
# Input: files with a path relative to an import *root* (a picked or dropped folder, or a
# directory given to the CLI; loose picked files have just their filename). Rule:
#
# - files directly in a root are "loose": each becomes its own pattern, named with
#   `name_from_filename`;
# - files anywhere below an immediate subfolder of a root become one pattern named after
#   that subfolder (nested folders such as "A0/" or "Projector/" stay in their pattern);
# - non-PDF files (by extension) and hidden files (".DS_Store", "._x.pdf") are skipped and
#   reported; empty folders produce nothing;
# - a file whose SHA-256 is already in the library, or appeared earlier in the batch, is
#   marked as a duplicate and pre-excluded; a pattern whose files are all excluded is
#   pre-excluded as well.

SKIP_NOT_PDF = "not_pdf"
SKIP_HIDDEN = "hidden"


@dataclass
class SourceFile:
    """A file to import. `ref` is opaque to the grouping (a staging token or a filesystem
    path); `root` distinguishes several picked/dropped folders or CLI arguments."""

    path: str
    ref: str
    sha256: str | None = None
    page_width_mm: float | None = None
    page_height_mm: float | None = None
    root: str = ""


@dataclass
class ProposedFile:
    path: str  # normalized, "/"-separated, relative to the root
    filename: str
    ref: str
    role: str
    sha256: str | None = None
    page_width_mm: float | None = None
    page_height_mm: float | None = None
    # Library files with the same hash (as returned by the duplicate lookup).
    library_duplicates: list[dict] = field(default_factory=list)
    # Path of the earlier file in this batch with the same hash.
    batch_duplicate_of: str | None = None

    @property
    def is_duplicate(self) -> bool:
        return bool(self.library_duplicates) or self.batch_duplicate_of is not None

    @property
    def excluded(self) -> bool:
        return self.is_duplicate


@dataclass
class ProposedPattern:
    name: str
    folder: str | None  # the subfolder the pattern comes from; None for a loose file
    root: str
    files: list[ProposedFile]

    @property
    def excluded(self) -> bool:
        return all(f.excluded for f in self.files)


@dataclass
class SkippedFile:
    path: str
    reason: str  # SKIP_NOT_PDF or SKIP_HIDDEN
    root: str = ""


@dataclass
class Proposal:
    patterns: list[ProposedPattern]
    skipped: list[SkippedFile]


def split_path(path: str) -> list[str]:
    """Path components of a relative path with '/' or '\\' separators; drops empty, '.'
    and drive/UNC prefix parts and resolves nothing upwards ('..' is dropped)."""
    parts = [p.strip() for p in re.split(r"[/\\]+", path or "")]
    parts = [p for p in parts if p and p not in (".", "..")]
    if parts and re.fullmatch(r"[A-Za-z]:", parts[0]):
        parts = parts[1:]
    return parts


def is_pdf_name(filename: str) -> bool:
    return filename.casefold().endswith(".pdf")


def skip_reason(parts: list[str]) -> str | None:
    """Why a file (given its path components) is not imported, or None."""
    if any(p.startswith(".") for p in parts) or parts[-1].casefold() in ("thumbs.db",
                                                                          "desktop.ini"):
        return SKIP_HIDDEN
    if not is_pdf_name(parts[-1]):
        return SKIP_NOT_PDF
    return None


def _path_key(path: str) -> tuple:
    """Sort key: case- and accent-insensitive components, the extension left out so
    "Top.pdf" sorts before "Top (1).pdf"."""
    parts = split_path(path)
    if parts:
        parts[-1] = _strip_extension(parts[-1])
    return tuple(normalize(p) for p in parts), path


def _pattern_key(pattern: ProposedPattern) -> tuple:
    if pattern.folder is not None:
        return ((normalize(pattern.folder),), pattern.folder), pattern.root
    return _path_key(pattern.files[0].path), pattern.root


def group_files(files: Iterable[SourceFile],
                library_duplicates: Callable[[str], list[dict]] | None = None,
                earlier: Mapping[str, str] | None = None) -> Proposal:
    """Propose patterns for a batch of files (see the rule above).

    `library_duplicates(sha256)` returns library files with that hash (e.g.
    `models.files.find_duplicates`); files without a sha256 are never duplicates.
    `earlier` maps hashes of files from previous batches of the same import (still
    waiting for review) to their paths; files with those hashes are batch duplicates.
    Patterns and files are ordered by path (case- and accent-insensitively)."""
    groups: dict[tuple[str, str | None, str], ProposedPattern] = {}
    skipped: list[SkippedFile] = []
    for src in sorted(files, key=lambda f: (f.root, _path_key(f.path))):
        parts = split_path(src.path)
        if not parts:
            continue
        reason = skip_reason(parts)
        if reason:
            skipped.append(SkippedFile("/".join(parts), reason, src.root))
            continue
        filename = parts[-1]
        proposed = ProposedFile(
            path="/".join(parts), filename=filename, ref=src.ref,
            role=suggest_role(filename, src.page_width_mm, src.page_height_mm),
            sha256=src.sha256, page_width_mm=src.page_width_mm,
            page_height_mm=src.page_height_mm)
        if len(parts) == 1:
            # Keyed by `ref`: loose files may share a name (e.g. `robeward import
            # a/Top.pdf b/Top.pdf`) and must still become separate patterns.
            key = (src.root, None, src.ref)
            groups[key] = ProposedPattern(name_from_filename(filename), None, src.root,
                                          [proposed])
        else:
            key = (src.root, parts[0], "")
            if key not in groups:
                groups[key] = ProposedPattern(parts[0], parts[0], src.root, [])
            groups[key].files.append(proposed)

    patterns = sorted(groups.values(), key=_pattern_key)
    seen: dict[str, str] = dict(earlier or {})
    for pattern in patterns:
        for f in pattern.files:
            if not f.sha256:
                continue
            if f.sha256 in seen:
                f.batch_duplicate_of = seen[f.sha256]
            else:
                seen[f.sha256] = f.path
                if library_duplicates is not None:
                    f.library_duplicates = list(library_duplicates(f.sha256))
    return Proposal(patterns, skipped)
