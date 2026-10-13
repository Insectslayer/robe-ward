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
    # Pattern form (static/js/pattern_form.js)
    N_("Remove %(name)s"),
    N_("The file is too large."),
    N_("Remove “%(name)s” from this pattern? The stored file is deleted when you save."),
    N_("This file is already in your library:"),
    N_("Keep it to add it anyway, or remove it to skip."),
    N_("Please wait until all uploads have finished."),
    N_("%(measurement)s for size %(size)s, in cm"),
    # PDF preview (static/js/preview.js)
    N_("The PDF could not be displayed. Use “Open PDF” to view it in the browser."),
    N_("This page could not be displayed."),
    N_("Page %(num)s"),
    # Project dialog (static/js/projector.js)
    N_("Path copied."),
    N_("Couldn't copy automatically. The path is selected: copy it with Ctrl+C (⌘C on a Mac)."),
]

# (singular, plural) pairs; `t()` picks the form with Intl.PluralRules.
JS_PLURALS: list[tuple[str, str]] = [
    NN_("%(count)s file", "%(count)s files"),
    NN_("%(count)s file will be deleted when you save.",
        "%(count)s files will be deleted when you save."),
]
