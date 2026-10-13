# Robe Ward — working notes

The design spec is `SPEC.md`; it is the source of truth for features and the data model.

## Environment

- Python 3.14, virtualenv in `.venv` (no uv). Install: `.venv/bin/pip install -e ".[dev]"`.
- Tests: `.venv/bin/pytest -q`. Lint: `.venv/bin/ruff check robeward tests` (must be clean).
- Run: `ROBEWARD_DATA_DIR=$PWD/dev-data .venv/bin/robeward serve --no-browser`
  (`dev-data/` is git-ignored).
- Commit to `master`, small focused commits; never push. End commit messages with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Conventions

- **Zero egress.** Never reference CDNs or external URLs in templates/JS/CSS. Third-party JS
  lives in `robeward/static/vendor/`. Don't add dependencies that phone home.
- **Database:** stdlib `sqlite3` via `robeward.db.connect()` (autocommit mode). Wrap writes in
  `with transaction(conn):`. Schema changes = new numbered file in `robeward/migrations/`
  (never edit an applied migration). Sort user-visible text with `COLLATE LOCALE`.
  Timestamps are ISO-8601 UTC text (`datetime.now(UTC).isoformat(timespec="seconds")`).
- **Units:** SI only; the unit is part of the column/field name (`_cm`, `_m`, `_mm`).
- **Routes:** one module per area in `robeward/web/routes/`, each exposing `router`; register
  it in `routes/__init__.py`. Routes are sync `def`, get the DB via `Depends(get_db)`.
  Render with `robeward.web.render.render(request, template, ctx)`. Return a partial
  (`templates/partials/…`) when `is_htmx(request)`, otherwise the full page.
  Mutations are POST only (forms post back; use 303 redirects after success; on htmx
  requests use `HX-Redirect`/`HX-Location` headers or swap a partial).
- **Templates:** every user-visible string goes through `{{ _("…") }}`, `{% trans %}`,
  `ngettext`/`pgettext`. Use placeholders, never concatenate sentences. Format numbers
  and dates with the filters `|num`, `|date`, `|datetime`, `|money(currency)`,
  `|si("cm")`, `|filesize`. Vocabulary rows: `row|vocab_name("garment_type")`; file roles:
  `role|file_role`.
- **Python strings:** `from robeward.i18n import _, ngettext, pgettext, N_, NP_, NN_`.
  Mark strings at import time with `N_`, translate at render time.
- **JS / Alpine:** Alpine is the **CSP build** — no inline JS expressions beyond what the
  CSP build supports; put logic in components registered with
  `RW.component("name", () => ({...}))` in a file under `robeward/static/js/`, loaded in
  the page's `{% block scripts %}` (before Alpine). JS strings: `RW.t(msgid, params)`,
  `RW.tn(singular, n, params)`; every JS msgid must be listed in `robeward/i18n_js.py`.
  No inline `<script>` or `style=""` attributes (CSP blocks them); use classes in
  `static/css/app.css`. htmx `hx-on` attributes are not allowed (they use eval).
- **After changing user-visible strings:** run `.venv/bin/robeward i18n update` and commit
  the updated `robeward/locales/` files; `tests/test_skeleton.py::test_catalog_complete`
  fails otherwise.
- **Tests:** fixtures in `tests/conftest.py` (`config`, `conn`, `app`, `client`); generate
  fixture PDFs in tests (see `tests/pdfs.py` once it exists), don't commit binary PDFs.
