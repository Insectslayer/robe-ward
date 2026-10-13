"""Full-text index maintenance (patterns_fts, rowid = patterns.id).

`index_pattern` is called after every save; it writes the pattern's text columns and
the display names of its tags in the *index locale*. Trashed patterns are removed from
the index. The index locale is the configured language, or the first available locale
with language = "auto" (SPEC §5.3); it's stored in app_meta, and a change triggers a
full rebuild at startup (`sync_index_locale`).

Query building for the library search box: `parse_query` splits user input into terms
(never producing FTS5 syntax), `search_condition` turns them into an SQL condition on
`patterns p` that matches every term against the index or, per SPEC §9.4, against the
names of built-in vocabulary entries in all available locales.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass

from robeward import i18n, vocab
from robeward.config import Config
from robeward.models.common import match_key

META_KEY = "fts_locale"


def configured_index_locale(config: Config) -> str:
    available = i18n.available_locales()
    if config.language and config.language != "auto" and config.language in available:
        return config.language
    return available[0]


def index_locale(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (META_KEY,)).fetchone()
    if row and row[0] in i18n.available_locales():
        return row[0]
    return i18n.available_locales()[0]


def _tag_names(conn: sqlite3.Connection, pattern_id: int) -> str:
    rows = conn.execute("SELECT t.kind, t.slug, t.name FROM pattern_tags pt "
                        "JOIN tags t ON t.id = pt.tag_id WHERE pt.pattern_id = ? "
                        "ORDER BY t.kind, t.id", (pattern_id,)).fetchall()
    return " ".join(vocab.display_name(r["kind"], r["slug"], r["name"]) for r in rows)


def remove_from_index(conn: sqlite3.Connection, pattern_id: int) -> None:
    conn.execute("DELETE FROM patterns_fts WHERE rowid = ?", (pattern_id,))


def index_pattern(conn: sqlite3.Connection, pattern_id: int, locale: str | None = None) -> None:
    """(Re)write the index row of one pattern; removes it if missing or trashed."""
    remove_from_index(conn, pattern_id)
    row = conn.execute("SELECT * FROM patterns WHERE id = ? AND deleted_at IS NULL",
                       (pattern_id,)).fetchone()
    if row is None:
        return
    with i18n.use_locale(locale or index_locale(conn)):
        tag_names = _tag_names(conn, pattern_id)
    conn.execute(
        "INSERT INTO patterns_fts (rowid, name, designer, fabrics, notions, notes, tag_names) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (pattern_id, row["name"], row["designer"] or "", row["fabrics"] or "",
         row["notions"] or "", row["notes"] or "", tag_names))


def reindex_all(conn: sqlite3.Connection, locale: str | None = None) -> int:
    """Rebuild the whole index; returns the number of indexed patterns."""
    locale = locale or index_locale(conn)
    ids = [r[0] for r in conn.execute("SELECT id FROM patterns WHERE deleted_at IS NULL")]
    own_tx = not conn.in_transaction
    if own_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM patterns_fts")
        for pid in ids:
            index_pattern(conn, pid, locale)
    except BaseException:
        if own_tx:
            conn.execute("ROLLBACK")
        raise
    if own_tx:
        conn.execute("COMMIT")
    return len(ids)


def sync_index_locale(conn: sqlite3.Connection, config: Config) -> bool:
    """Rebuild the index if the index locale changed since it was built. Returns True if
    it was rebuilt."""
    wanted = configured_index_locale(config)
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (META_KEY,)).fetchone()
    if row and row[0] == wanted:
        return False
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("INSERT INTO app_meta (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (META_KEY, wanted))
        reindex_all(conn, wanted)
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return True


# --- query building ------------------------------------------------------------------------

# Token characters as the unicode61 tokenizer sees them: letters, digits (and the combining
# marks it folds away); everything else separates tokens.
_TOKEN = re.compile(r"[^\W_]+")
MAX_TERMS = 12
MAX_QUERY_LEN = 200


@dataclass(frozen=True)
class Term:
    text: str  # normalized (casefolded, diacritics removed)
    prefix: bool  # match as a prefix (the last term while typing)

    def fts(self) -> str:
        """The term as an FTS5 string literal (with `*` for prefix queries). The text
        only holds token characters, so quoting makes any input safe."""
        return f'"{self.text}"' + ("*" if self.prefix else "")


def parse_query(text: str | None) -> list[Term]:
    """Split a search box value into terms. The last term is a prefix term unless the
    input ends with whitespace (search-as-you-type)."""
    text = (text or "")[:MAX_QUERY_LEN]
    words = [match_key(w) for w in _TOKEN.findall(unicodedata.normalize("NFC", text))]
    words = [w for w in words if w][:MAX_TERMS]
    trailing_space = bool(text) and text[-1].isspace()
    return [Term(w, prefix=(i == len(words) - 1 and not trailing_space))
            for i, w in enumerate(words)]


def fts_query(terms: list[Term]) -> str:
    """An FTS5 MATCH expression requiring every term (implicit AND)."""
    return " ".join(t.fts() for t in terms)


def _vocab_tokens(conn: sqlite3.Connection) -> list[tuple[int, set[str]]]:
    """[(tag_id, {normalized name tokens})] for built-in tags: the tokens of their names
    in every available locale (and of a user-given name)."""
    out = []
    for row in conn.execute("SELECT id, kind, slug, name FROM tags WHERE slug IS NOT NULL"):
        names = vocab.all_locale_names(row["kind"], row["slug"])
        if row["name"]:
            names.append(row["name"])
        tokens = {match_key(t) for n in names for t in _TOKEN.findall(n)}
        tokens.discard("")
        if tokens:
            out.append((row["id"], tokens))
    return out


def vocab_tag_ids(conn: sqlite3.Connection, term: Term,
                  vocab_tokens: list[tuple[int, set[str]]] | None = None) -> list[int]:
    """Built-in tags whose name in any available locale contains the term as a word (or a
    word starting with it, for a prefix term)."""
    if vocab_tokens is None:
        vocab_tokens = _vocab_tokens(conn)
    out = []
    for tag_id, tokens in vocab_tokens:
        if term.text in tokens or (term.prefix and any(t.startswith(term.text)
                                                       for t in tokens)):
            out.append(tag_id)
    return out


def search_condition(conn: sqlite3.Connection, text: str | None,
                     alias: str = "p") -> tuple[str, list] | None:
    """SQL condition (and parameters) on the patterns table `alias` that is true when
    every search term matches the pattern's index row or one of its tags' names in any
    locale. None when the input contains no searchable terms."""
    terms = parse_query(text)
    if not terms:
        return None
    vocab_tokens = _vocab_tokens(conn)
    parts: list[str] = []
    params: list = []
    for term in terms:
        cond = f"{alias}.id IN (SELECT rowid FROM patterns_fts WHERE patterns_fts MATCH ?)"
        params.append(term.fts())
        tag_ids = vocab_tag_ids(conn, term, vocab_tokens)
        if tag_ids:
            cond = (f"({cond} OR {alias}.id IN (SELECT pattern_id FROM pattern_tags "
                    f"WHERE tag_id IN ({','.join('?' * len(tag_ids))})))")
            params.extend(tag_ids)
        parts.append(cond)
    return " AND ".join(parts), params
