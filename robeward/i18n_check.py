"""Catalog completeness checks (used by `robeward i18n check` and the test suite)."""

from __future__ import annotations

import tempfile
from pathlib import Path

from babel.messages.pofile import read_po

from robeward.i18n import LOCALES_DIR


def extract_catalog():
    from robeward.__main__ import _extract

    with tempfile.TemporaryDirectory() as tmp:
        pot = Path(tmp) / "messages.pot"
        rc = _extract(pot)
        if rc:
            raise RuntimeError("pybabel extract failed")
        with pot.open("rb") as f:
            return read_po(f)


def _keys(catalog) -> set[tuple[str | None, str]]:
    out = set()
    for msg in catalog:
        if not msg.id:
            continue
        msgid = msg.id[0] if isinstance(msg.id, tuple | list) else msg.id
        out.add((msg.context, msgid))
    return out


def check_catalogs() -> list[str]:
    """Return problems: msgids in the source missing from a locale catalog, and
    untranslated entries in non-English catalogs."""
    problems = []
    source = _keys(extract_catalog())
    for po_path in sorted(LOCALES_DIR.glob("*/LC_MESSAGES/messages.po")):
        locale = po_path.parent.parent.name
        with po_path.open("rb") as f:
            catalog = read_po(f, locale=locale)
        have = _keys(catalog)
        for ctx, msgid in sorted(source - have, key=lambda k: (k[0] or "", k[1])):
            problems.append(f"{locale}: missing {ctx + ' | ' if ctx else ''}{msgid!r}")
        if locale != "en":
            for msg in catalog:
                strings = msg.string if isinstance(msg.string, tuple | list) else [msg.string]
                if msg.id and not all(strings):
                    problems.append(f"{locale}: untranslated {msg.id!r}")
    return problems
