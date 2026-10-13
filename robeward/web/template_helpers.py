"""Jinja globals and filters specific to Robe Ward (beyond i18n formatting)."""

from __future__ import annotations

from babel import Locale

from robeward import vocab
from robeward.i18n import PSEUDO_LOCALE


def vocab_name(row, vocab_kind: str | None = None) -> str:
    """Display name of a vocabulary row (sqlite3.Row or dict with slug/name[/kind])."""
    kind = vocab_kind or row["kind"]
    return vocab.display_name(kind, row["slug"], row["name"])


def file_role_name(role: str) -> str:
    return vocab.display_name("file_role", role, None)


def locale_display_name(locale: str) -> str:
    if locale == PSEUDO_LOCALE:
        return "Pseudo (en_XA)"
    try:
        return Locale.parse(locale).get_display_name(locale).capitalize()
    except ValueError:
        return locale


def install(env) -> None:
    env.filters["vocab_name"] = vocab_name
    env.filters["file_role"] = file_role_name
    env.globals["FILE_ROLES"] = list(vocab.FILE_ROLES)
    env.globals["locale_display_name"] = locale_display_name
