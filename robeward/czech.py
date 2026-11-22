"""Czech alphabetical ordering and diacritic-insensitive comparison.

Czech sorts ``ch`` as a single letter after ``h``, and treats č, ř, š, ž as letters of their own.
The other accented letters (á, ď, é, ě, í, ň, ó, ť, ú, ů, ý) only break ties between otherwise
equal strings. Case breaks ties last (lowercase first).

``sort_key`` implements this without ICU or the OS locale; ``collate`` wraps it for
``sqlite3.Connection.create_collation``; ``fold`` gives the case- and diacritic-insensitive form
used to compare names ("Šaty" == "šaty" == "saty").
"""

import unicodedata
from functools import lru_cache

# Primary letters in Czech alphabetical order. "ch" is one letter.
_ALPHABET = [
    "a", "b", "c", "č", "d", "e", "f", "g", "h", "ch", "i", "j", "k", "l", "m",
    "n", "o", "p", "q", "r", "ř", "s", "š", "t", "u", "v", "w", "x", "y", "z", "ž",
]  # fmt: skip
_PRIMARY = {letter: 1000 + i for i, letter in enumerate(_ALPHABET)}
# Letters that are their own primary letter despite the diacritic.
_OWN_LETTERS = {"č", "ř", "š", "ž"}

_SPACE = 1
_PUNCT = 2
_DIGIT = 100  # digits sort before letters
_OTHER = 5000  # letters of other scripts sort after the Czech alphabet


def _base_and_accent(ch: str) -> tuple[str, int]:
    """Split a lowercase character into its base letter and an accent rank (0 = none)."""
    if ch in _OWN_LETTERS:
        return ch, 0
    decomposed = unicodedata.normalize("NFD", ch)
    base = decomposed[0]
    if len(decomposed) == 1:
        return base, 0
    # Rank accents by their combining mark so that e.g. "é" and "ě" differ consistently.
    return base, 1 + sum(ord(m) for m in decomposed[1:]) % 997


@lru_cache(maxsize=4096)
def sort_key(text: str) -> tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]:
    """Return a key that orders strings the Czech way."""
    primary: list[int] = []
    secondary: list[int] = []
    tertiary: list[int] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        low = ch.lower()
        upper = 1 if ch != low else 0
        if low == "c" and i + 1 < n and text[i + 1].lower() == "h":
            primary.append(_PRIMARY["ch"])
            secondary.append(0)
            tertiary.append(upper)
            i += 2
            continue
        i += 1
        if ch.isspace():
            primary.append(_SPACE)
            secondary.append(0)
            tertiary.append(0)
            continue
        if ch.isdigit():
            primary.append(_DIGIT + (unicodedata.digit(ch, 0)))
            secondary.append(0)
            tertiary.append(0)
            continue
        base, accent = _base_and_accent(low)
        if base in _PRIMARY:
            primary.append(_PRIMARY[base])
        elif ch.isalpha():
            primary.append(_OTHER + ord(base))
        else:
            primary.append(_PUNCT)
            accent = ord(ch)
        secondary.append(accent)
        tertiary.append(upper)
    return tuple(primary), tuple(secondary), tuple(tertiary)


def collate(a: str, b: str) -> int:
    """Comparison function for ``create_collation``."""
    ka, kb = sort_key(a), sort_key(b)
    return (ka > kb) - (ka < kb)


def fold(text: str) -> str:
    """Case- and diacritic-insensitive form of ``text``, with whitespace collapsed."""
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.casefold().split())
