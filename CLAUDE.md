# Robe Ward — working notes

The design spec is `docs/SPEC.md`; it is the source of truth for features and the data model.
The schema diagram is `docs/schema.drawio`; keep it and `docs/SPEC.md` §5 in sync. The user edits the
diagram in draw.io too: edit the file in place (never regenerate it) and check it for changes first.

## Environment

- Python 3.15, virtualenv in `.venv` (no uv). Install: `.venv/bin/pip install -e ".[dev]"`.
- Tests: `.venv/bin/pytest -q`. Lint: `.venv/bin/ruff check robeward tests` (must be clean).
- Run: `ROBEWARD_DATA_DIR=$PWD/dev-data .venv/bin/robeward serve --no-browser --port 8765`
  (`dev-data/` is git-ignored; the default port 80 needs extra rights on Linux).
- Commit to `master`, small focused commits; never push. End commit messages with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Conventions

- **Zero egress.** Never reference CDNs or external URLs in templates/JS/CSS. Third-party JS
  lives in `robeward/static/vendor/`. Don't add dependencies that phone home.
- **Database:** stdlib `sqlite3` via `robeward.db.connect()` (autocommit mode). Wrap writes in
  `with transaction(conn):`. Schema changes = new numbered file in `robeward/migrations/`
  (never edit an applied migration). Sort user-visible text with a Czech-aware collation
  (`ch` after `h`, diacritics in Czech order), not plain `NOCASE`.
  Timestamps are ISO-8601 UTC text (`datetime.now(UTC).isoformat(timespec="seconds")`).
- **Units:** SI only; the unit is part of the column/field name (`_cm`, `_m`, `_mm`).
- **Routes:** one module per area in `robeward/web/routes/`, each exposing `router`; register
  it in `routes/__init__.py`. Routes are sync `def`, get the DB and config via the `DbConn` / `AppConfig`
  annotations from `robeward.web.deps`.
  Render with `robeward.web.render.render(request, template, ctx)`. Return a partial
  (`templates/partials/…`) when `is_htmx(request)`, otherwise the full page.
  Mutations are POST only (forms post back; use 303 redirects after success; on htmx
  requests use `HX-Redirect`/`HX-Location` headers or swap a partial).
- **Language:** the app is Czech only, with no translation layer. Write user-visible text in
  Czech directly in templates, Python and JS (no gettext, no message catalogs). Get Czech plural
  forms right (1 vzor, 2–4 vzory, 5+ vzorů). Log messages and code comments are in English.
- **Templates:** format numbers and dates in Czech style (decimal comma, `22. 11. 2026`) with the
  filters `|num`, `|date`, `|datetime`, `|si("cm")`, `|filesize`. File kinds: `kind|file_kind`.
  Tag and size colors are CSS classes `.color--<slug>` (see `docs/SPEC.md` §5.1).
- **CSS:** use the role variables from `static/css/app.css` (`--fg`, `--accent`, `--line`, …; palette in
  `docs/SPEC.md` §3.1), no literal colors in page stylesheets where a variable fits. Don't add `.wf-note`s.
- **JS / Alpine:** Alpine is the **CSP build** — no inline JS expressions beyond what the
  CSP build supports; put logic in components registered with
  `RW.component("name", () => ({...}))` in a file under `robeward/static/js/`, loaded in
  the page's `{% block scripts %}` (before Alpine). No inline `<script>` or `style=""`
  attributes (CSP blocks them); use classes in `static/css/app.css`. htmx `hx-on` attributes are not allowed (they use eval).
- **Tests:** fixtures in `tests/conftest.py` (`config`, `conn`, `app`, `client`); generate
  fixture PDFs and images in tests (see `tests/pdfs.py` once it exists), don't commit binary
  fixtures.
