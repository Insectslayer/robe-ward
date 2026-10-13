"""Message ids used by client-side (Alpine) components.

Every string shown by JavaScript must be listed here; the catalog for the active locale
is embedded into each page and read by `t()` in static/js/app.js. Strings are marked
with N_ (plural pairs with NN_) so `pybabel extract` collects them.
"""

from __future__ import annotations

from robeward.i18n import N_, NN_

JS_MESSAGES: list[str] = [
    N_("Loading…"),
    N_("Something went wrong. Please try again."),
    N_("Remove"),
    N_("Create “%(name)s”"),
    N_("No matches"),
]

# (singular, plural) pairs; `t()` picks the form with Intl.PluralRules.
JS_PLURALS: list[tuple[str, str]] = [
    NN_("%(count)s file", "%(count)s files"),
]
