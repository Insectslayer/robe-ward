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
    N_("%(name)s (in the trash)"),
    N_("Please wait until all uploads have finished."),
    N_("%(measurement)s for size %(size)s, in cm"),
    # Bulk import (static/js/import.js)
    N_("An uploaded file has expired. Please upload it again."),
    N_("Reading files…"),
    N_("Uploading file %(done)s of %(total)s…"),
    N_("All files of this pattern are duplicates, so it is excluded. Include it to import "
       "it anyway."),
    N_("Importing…"),
    N_("Imported:"),
    N_("Already in your library:"),
    N_("Same file as %(path)s in this import."),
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
    # Bulk import
    NN_("%(count)s file uploaded.", "%(count)s files uploaded."),
    NN_("%(count)s file was skipped.", "%(count)s files were skipped."),
    NN_("%(included)s of %(count)s file included", "%(included)s of %(count)s files included"),
    NN_("%(count)s file is a duplicate and excluded.",
        "%(count)s files are duplicates and excluded."),
    NN_("%(count)s row selected", "%(count)s rows selected"),
    NN_("Import %(count)s pattern", "Import %(count)s patterns"),
    NN_("%(count)s pattern imported.", "%(count)s patterns imported."),
    NN_("%(count)s pattern could not be imported.", "%(count)s patterns could not be imported."),
]
