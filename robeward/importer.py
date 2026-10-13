"""Heuristics shared by the add form, bulk import and the CLI: file role suggestion and
pattern name from a filename (SPEC §6.4). Bulk import extends this module with grouping.

Keyword lists are per language and always all applied, whatever the UI language.
Matching is case- and diacritic-insensitive.
"""

from __future__ import annotations

import re
import unicodedata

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


def name_from_filename(filename: str) -> str:
    """Default pattern name: the filename without extension, role keywords and paper
    sizes, with separators turned into spaces. Falls back to the plain stem."""
    stem = _strip_extension(filename)
    words = re.sub(r"[_\-.+]+", " ", stem)
    words = re.sub(r"\s+", " ", words).strip()
    noise = _all(INSTRUCTION_KEYWORDS) + _all(PROJECTOR_KEYWORDS) + _NAME_NOISE
    # Match on a diacritic-free copy but cut from the original, word by word.
    tokens = words.split(" ")
    norm_tokens = [normalize(t) for t in tokens]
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
    result = " ".join(t for t, k in zip(tokens, keep, strict=True) if k).strip(" ,;()[]")
    return result or words or stem
