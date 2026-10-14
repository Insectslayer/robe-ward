# Robe Ward — Design Spec

Status: v1 spec · 2026-10-13

## 1. Overview

Robe Ward is a personal, local-first library for sewing patterns. It stores pattern PDFs in a
managed folder, keeps their metadata in SQLite, and serves a small web UI for browsing, previewing,
editing and projecting patterns. It runs on the user's computer and can be used from other devices
(e.g. a tablet) on the home network.

### Goals

- Browse a pattern library as a thumbnail grid with filters and full-text search.
- Preview patterns (cover, page thumbnails) and open any of a pattern's PDFs in full.
- Open a locally hosted copy of Pattern Projector with one click, ready to load the pattern file.
- Add patterns one by one or in bulk; edit their metadata.
- Find patterns by structured size or by body measurements.
- Soft-delete patterns to a trash and restore them.
- **Zero network egress.** The app never contacts the internet: no CDNs, web fonts, analytics,
  update checks or remote API calls.
- **SI units throughout** and **localizable from day one** (English only in v1).

### Non-goals (v1)

- Multi-user accounts, permissions or authentication.
- Cloud sync or remote access outside the LAN.
- Backup/export (the library folder + DB file can be copied manually; see §11).
- Automatic metadata extraction from PDFs.
- Editing PDFs (layering, page tiling, merging).
- Automatic hand-off of a PDF to Pattern Projector (upstream has no way to load a file from a URL);
  the user loads the file manually (§8). Candidate for a future version.
- Native mobile or desktop app packaging.
- Imperial units or unit conversion.
- Translations other than English (the infrastructure is in place; see §9).

## 2. Platforms & deployment

- **Server:** Linux and Windows. Python 3.14+.
- **Clients:** any modern browser (Firefox, Chrome, Safari on iPad/Android tablets) on localhost or the LAN.
- **Distribution:** a standard Python package (`pyproject.toml`), installed into a virtual
  environment with pip (`python -m venv .venv`, `pip install -e .`) and started with
  `robeward serve`. The project stays uv-compatible but doesn't require uv. No installer in v1.
- **Network binding:** configurable host. Default `127.0.0.1`; set `host = "0.0.0.0"` to enable LAN
  access. No authentication — the home network is trusted. The README must warn about this and
  mention the Windows firewall prompt.

## 3. Tech stack

| Concern | Choice | Notes |
|---|---|---|
| Web framework | FastAPI + Uvicorn | Async file streaming, form handling, simple routing. |
| Templates | Jinja2 + `jinja2.ext.i18n` | Server-rendered HTML, gettext in templates. |
| Interactivity | htmx + Alpine.js | Vendored into `static/vendor/`, never loaded from a CDN. |
| Styling | Plain CSS (optionally Pico.css, vendored) | No build step. System font stack only. |
| Database | SQLite via stdlib `sqlite3` | FTS5 for search. WAL mode. |
| Migrations | Numbered `.sql` files tracked with `PRAGMA user_version` | Applied automatically at startup. |
| Localization | Babel (gettext catalogs, number/date/currency formatting) | See §9. |
| PDF rendering | `pypdfium2` | Thumbnails, page count, page size. Permissive license, wheels for Linux/Windows. |
| Image handling | Pillow | Cover upload resizing, WebP thumbnails. |
| In-browser PDF viewer | pdf.js (vendored) | Used for the preview page; "Open full PDF" uses the browser's viewer. |
| Projector | Pattern Projector, local build | See §8. |
| Config / paths | `platformdirs` + TOML config | |
| Packaging / dev | venv + pip, `pytest`, `ruff` | |

Rationale for server rendering over an SPA: the library is small (hundreds of patterns), the server is
on localhost/LAN, and htmx covers search-as-you-type, inline edits and partial reloads without a Node
toolchain. Alpine handles purely local UI state (tag inputs, the size picker, the measurement grid,
the bulk-import review table).

## 4. Data storage

### 4.1 Directories

Defaults come from `platformdirs`; all paths are overridable in the config.

```
<data_dir>/                      # e.g. ~/.local/share/robeward, %LOCALAPPDATA%\robeward
  robeward.sqlite3
  library/
    <pattern_id>/                # numeric id, never renamed
      files/
        <file_id>-<sanitized-original-name>.pdf
      cover/
        cover.webp               # uploaded cover, if any
  staging/<upload_id>/           # uploads awaiting save; cleaned after 24 h
  cache/
    thumbs/<file_id>/p<page>-<width>.webp   # regenerable, safe to delete
  logs/
<config_dir>/config.toml
```

- Directories are named by id, not by title, so renaming a pattern never moves files.
- When a file is **added**, the source is **copied** into the library. The original is never touched.
- Writes are atomic: copy to a temp file in the same directory, `fsync`, rename.
- A SHA-256 of each file is stored. If an added file's hash already exists, the UI warns and offers
  to add it anyway or skip.

### 4.2 Config (`config.toml`)

```toml
host = "127.0.0.1"
port = 8765
data_dir = ""            # empty = platform default
open_browser = true      # open the UI on `serve`
trash_retention_days = 0 # 0 = never auto-purge
language = "auto"        # "auto" = negotiate from Accept-Language; or a locale code, e.g. "en"
currency = "EUR"         # default currency for new patterns
projector_dir = ""       # Pattern Projector build; empty = robeward/static/projector
max_upload_mb = 500      # largest accepted PDF upload
allowed_hosts = []       # extra Host header names accepted (besides localhost, IPs, hostname)
pseudo_locale = false    # offer the en_XA pseudo-locale (translation/layout testing)
```

The config file location comes from `platformdirs` (`~/.config/robeward/config.toml` on Linux,
`%LOCALAPPDATA%\robeward\config.toml` on Windows) and can be overridden with `--config` or the
`ROBEWARD_CONFIG` environment variable; `ROBEWARD_DATA_DIR` overrides `data_dir`. Unknown keys are
an error.

## 5. Data model

All timestamps are ISO-8601 UTC text. **All lengths are stored in SI units with the unit in the
column name** (`_cm`, `_m`, `_mm`); there are no unit columns and no conversions.

### 5.1 Vocabularies (extendable, localizable)

Several fields draw from user-extendable lists. Each list ships with **built-in** entries that are
translatable, and the user can add their own.

Common rule for all vocabulary tables:

- Built-in rows have a stable `slug` and `name = NULL`; their display name comes from the gettext
  catalog (the msgids live in `robeward/vocab.py`, so `pybabel extract` picks them up).
- User-created rows have `slug = NULL` and a literal `name`, shown as-is in every language.
- Renaming a built-in row sets `name`, which then overrides the translation.
- Built-in rows can be hidden (`is_hidden = 1`) but not deleted, so migrations can rely on their slugs.

#### `tags`

One table for all tag-like facets, partitioned by `kind`:

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| kind | TEXT NOT NULL | `garment_type`, `audience` or `general`. |
| slug | TEXT | Built-ins only. `UNIQUE(kind, slug)`. |
| name | TEXT | User-created or renamed. `UNIQUE(kind, name COLLATE NOCASE)`. |
| is_hidden | INTEGER | 0/1. |
| sort_order | INTEGER | Display order in pickers and filters. |

Built-in seeds:

- `garment_type`: dress, skirt, trousers, shorts, jumpsuit, top, shirt, t_shirt, blouse, jacket,
  coat, vest, cardigan, sweater, hoodie, underwear, swimwear, sleepwear, activewear, accessory, bag, hat.
- `audience`: women, men, unisex, kids, teens, baby, plus_size, maternity.
- `general`: none (free-form tags are all user-created).

#### `pattern_tags`

`pattern_tags(pattern_id, tag_id, PRIMARY KEY(pattern_id, tag_id))`. A pattern can have any number
of garment types, audiences and general tags (e.g. a set that is both *dress* and *top*, for *women*
and *teens*).

#### `size_systems` and `sizes`

| `size_systems` column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| slug, name, is_hidden, sort_order | | Vocabulary rule above. |

| `sizes` column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| system_id | INTEGER FK | |
| label | TEXT NOT NULL | Not translated, e.g. "38", "XL", "116". `UNIQUE(system_id, label)`. |
| ordinal | INTEGER NOT NULL | Order within the system; defines ranges ("34–52"). |

Built-in systems (seeded with their sizes):

| Slug | Sizes |
|---|---|
| `eu_women` | 30–64, step 2 |
| `eu_men` | 42–66, step 2 |
| `letter` | XXS, XS, S, M, L, XL, XXL, 3XL, 4XL, 5XL |
| `kids_height` | 50–176 cm, step 6 (the label is the body height in cm) |
| `us_women` | 00, 0–30, step 2 |
| `uk_women` | 4–32, step 2 |

Users add designer-specific systems (e.g. "Named Clothing 0–12") with their own ordered sizes.

#### `measurement_types`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| slug, name, is_hidden, sort_order | | Vocabulary rule above. |
| is_filterable | INTEGER | Offered in the "fits my measurements" filter. |

Built-in seeds: height, bust, high_bust, underbust, waist, high_hip, hip, neck, shoulder_width,
back_length, arm_length, inseam, thigh. All values are body measurements in **cm**.

### 5.2 Patterns

#### `patterns`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| name | TEXT NOT NULL | |
| designer | TEXT | Brand or designer; autocomplete from distinct values. |
| difficulty | INTEGER | 1–5, NULL = unknown. |
| fabrics | TEXT | Recommended fabrics. |
| fabric_requirement | TEXT | Free text in SI units, e.g. "2.4 m at 140 cm width (size 40)". The form hint shows that format. |
| fabric_width_cm | REAL | Optional: fabric width the requirement refers to. |
| fabric_length_max_m | REAL | Optional: fabric needed for the largest size; enables sorting/filtering by fabric need. |
| notions | TEXT | Zips, buttons, interfacing… |
| source_url | TEXT | Stored only; never fetched by the app. |
| purchase_date | TEXT | Date. |
| price | NUMERIC | |
| currency | TEXT | ISO 4217; defaults to the config `currency`. |
| license | TEXT | e.g. "personal use", "small-batch commercial". |
| is_made | INTEGER | 0/1. |
| rating | INTEGER | 1–5, meaningful when made. |
| is_favorite | INTEGER | 0/1. |
| notes | TEXT | Markdown, rendered safely (escaped HTML). |
| cover_source | TEXT | `auto` or `upload`. |
| cover_file_id | INTEGER FK → pattern_files | Which file's first page is the auto cover. NULL = choose automatically. |
| created_at, updated_at | TEXT | |
| deleted_at | TEXT | NULL = active; set = in trash. |

#### `pattern_sizes`

`pattern_sizes(pattern_id, size_id, PRIMARY KEY(pattern_id, size_id))` — the exact set of sizes the
pattern includes. A pattern can include sizes from several systems (e.g. EU 34–52 *and* letter XS–XXL).
Ranges with gaps are representable (e.g. only even letter sizes).

#### `pattern_measurements` (size chart)

| Column | Type | Notes |
|---|---|---|
| pattern_id | INTEGER FK | |
| size_id | INTEGER FK | Must be one of the pattern's sizes (enforced in app code). |
| measurement_type_id | INTEGER FK | |
| value_cm | REAL NOT NULL | Body measurement in cm. |

Primary key `(pattern_id, size_id, measurement_type_id)`.

#### `pattern_files`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| pattern_id | INTEGER FK, ON DELETE CASCADE | |
| role | TEXT | `instructions`, `print` (A4/Letter), `copyshop` (A0/large format), `projector`, `other`. A fixed enum, labels translated. |
| label | TEXT | Optional, e.g. "A4 with seam allowance". |
| original_filename | TEXT | |
| stored_path | TEXT | Relative to `library/`. |
| sha256 | TEXT | Indexed. |
| size_bytes | INTEGER | |
| page_count | INTEGER | |
| page_width_mm, page_height_mm | REAL | Of the first page; used to suggest a role and to show the paper size. |
| sort_order | INTEGER | |
| added_at | TEXT | |

### 5.3 Search index

`patterns_fts` (FTS5): an external-content table over `name, designer, fabrics, notions, notes,
tag_names`, where `tag_names` holds the **display names** of all the pattern's tags (garment types,
audiences, general) in the configured index language. It's kept in sync by app code on every save,
and fully rebuilt when tags are renamed/merged or the index language changes. Tokenizer:
`unicode61 remove_diacritics 2` so "šaty" matches "saty".

With `language = "auto"` the index uses the first available locale (`en` in v1); see §9.

### 5.4 Automatic cover selection

When `cover_source = auto`: use `cover_file_id` if set, else the first `instructions` file, else the
first file by `sort_order`. Render page 1.

## 6. Features

### 6.1 Library (home page)

- A responsive grid of cards: cover, name, designer, garment types, size summary (e.g. "EU 34–52"),
  and badges (favorite ★, made ✓, difficulty).
- **Search box:** FTS query, debounced (`hx-trigger="input changed delay:250ms"`), replaces the grid
  partial. The URL is updated (`hx-push-url`) so searches are bookmarkable and Back works.
- **Filter sidebar** (collapsible drawer on narrow screens). Within a facet, multiple values are
  combined with OR; facets are combined with AND.
  - Garment type (multi-select, OR).
  - Audience (multi-select, OR).
  - Tags (multi-select; AND, since general tags are usually refinements).
  - **Size:** pick a size system and one or more sizes → patterns that include any of them.
  - **Fits my measurements:** enter values (cm) for any filterable measurement type (e.g. bust 92,
    waist 74, hip 100) and a tolerance (default ±2 cm) → patterns with at least one size whose chart
    matches *every* entered measurement within tolerance. The matching size label is shown on the
    card ("fits 40"). Patterns without a chart for those measurement types don't match; a counter shows
    "N patterns have no size chart" with a link to list them.
    The filter applies only while its **"Only patterns with a size that fits"** checkbox is ticked
    (`fit=1`); values entered without it are kept in the form but don't filter. The "list them" link
    shows the patterns without a chart for the entered measurement types (`nochart=1`).
  - Difficulty range, made / not made, favorites only.
  - The measurement values entered (and the tolerance) are remembered per browser (localStorage)
    and filled in when the URL brings none.
  - The garment type, audience and tag facets list only entries in use by active patterns (plus
    any that are selected), each with its usage count; hidden vocabulary entries are not offered.
- **Sort:** recently added (default), name, designer, recently updated, rating, fabric needed
  (`fabric_length_max_m`, least first; patterns without it last). Search results follow the chosen
  sort too; there is no relevance ranking.
- Quick toggle of favorite directly on the card (htmx `POST`, swaps the badge).
- Empty state with an "Add pattern" call to action.
- Pagination: infinite scroll via `hx-trigger="revealed"`, 48 cards per page.

### 6.2 Pattern detail

- Header: cover, name, designer, garment type and audience chips, badges, and **Edit**, **Delete** buttons.
- Metadata panels: sizing (sizes per system), materials, provenance, notes.
- **Size chart:** table with sizes as rows and measurement types as columns, values in cm.
- **Files list:** role, label, page count, paper size (named when it matches A0–A4 or US Letter
  within ±2 mm, else "W × H mm"), file size. Per-file actions:
  - **Preview**: opens the preview view (§6.3).
  - **Open PDF**: `GET /files/{id}/raw` with `Content-Disposition: inline` in a new tab (the browser's
    own PDF viewer).
  - **Download**: same with `attachment`.
  - **Project**: opens the local Pattern Projector in a new tab and shows a hint for loading this
    file there manually (§8). Shown for every file; highlighted for `projector` and `copyshop` roles.

### 6.3 Preview

- Page thumbnail strip (lazy-loaded WebP thumbnails, rendered on demand and cached).
- Main pane: vendored pdf.js viewer with zoom and page navigation.
- Thumbnails for large-format pages (A0) are rendered at a capped pixel size to bound memory and time.

### 6.4 Add pattern

1. Upload one or more PDFs (file picker or drag-and-drop; upload progress shown).
2. Files are stored in the staging area, hashed and inspected (page count, page size). Duplicates are flagged.
3. The form asks for metadata (same sections as Edit, §6.6). A role is suggested for each file:
   - first page ≥ A1 → `copyshop`;
   - filename matches an `instructions` keyword → `instructions`;
   - filename contains "projector" → `projector`;
   - A4/Letter → `print`;
   - otherwise `other`.

   Role keywords are a per-language list in the code (e.g. "instruction", "anleitung", "návod",
   "manual") and match regardless of the UI language. The name defaults to the filename without
   extension and without role keywords.
4. On save, files move from staging into `library/<pattern_id>/files/`: DB rows are inserted first,
   files are moved, then commit; on failure the files are removed and the transaction is rolled back.
5. Staging directories older than 24 h are cleaned up at startup.

### 6.5 Bulk import

- Entry points: pick multiple files or a folder (`<input webkitdirectory>`) or drag a folder onto the
  page; and a CLI command `robeward import <path>...` for large imports from the server machine.
- **Grouping rule:** files in the same immediate subfolder become one pattern (subfolder name →
  pattern name); loose files at the top level each become their own pattern.
  The "top level" is each picked folder, dropped folder or folder given to the CLI (its own
  name is not used); individually picked/dropped files are loose. Files nested deeper (e.g.
  `Ella/A0/x.pdf`) belong to their immediate-subfolder pattern (`Ella`). Non-PDF and hidden
  or system files (`.DS_Store`, `._x.pdf`, `Thumbs.db`) are skipped and listed. A dropped
  single pattern folder therefore yields one row per file, which the user merges.
- Grouping runs on the server (`importer.group_files`, shared with the CLI): the page asks
  `POST /import/proposal` which paths to upload, uploads them one by one via `POST /uploads`,
  then posts the upload ids to `POST /import/proposal` again to get the rows. Commit posts one
  row per `POST /import` request (each saved in its own transaction).
- **Review table** (Alpine.js): one row per proposed pattern with editable name, designer, garment
  types, audiences and tags; expandable file list with role selectors; the ability to merge rows,
  split a file out, or exclude a row. Duplicates (by hash) are pre-excluded and marked. Sizes and
  size charts aren't edited here; they're filled in later via Edit.
- **Commit** imports the patterns one at a time and shows per-row results. A failure in one row does
  not abort the others.
- The CLI applies the same grouping and role heuristics without review, prints a summary, and
  supports `--dry-run`, `--designer`, `--garment-type`, `--audience` and `--tag` defaults (values
  matched against vocabulary names/slugs; unknown values are created).

### 6.6 Edit pattern

- Same form as Add, prefilled. Sections: Basics, Garment & audience, Sizes, Size chart, Materials,
  Provenance & tracking, Notes, Files, Cover.
- **Garment type / audience / tags:** three tag inputs, each limited to its `kind`, with autocomplete
  from the vocabulary and an inline "Create “…”" option that adds a new user entry.
- **Sizes** (Alpine): add one or more size systems; for each, choose a from–to range which
  checks every size in between, then untick individual sizes if needed. "Add size system…" also
  allows creating a new custom system with its sizes inline.
- **Size chart** (Alpine): a grid with the pattern's sizes as rows; the user adds measurement-type
  columns (defaults suggested: bust, waist, hip; height for `kids_height`). Numeric inputs in cm,
  accepting the locale's decimal separator. Removing a size from the Sizes section removes its chart row.
- **Fabric requirement:** the free text plus the optional structured width (cm) and maximum length (m).
- **Files:** add files, remove a file (removing it deletes the stored file after confirmation),
  change role/label, reorder.
- **Cover:** "Automatic" (with a picker for which file to use) or "Upload image" (JPEG/PNG/WebP;
  resized to max 1200 px, stored as WebP). Uploading replaces any previous cover.
- Validation is done server-side; on error the form partial is re-rendered with messages.
- `updated_at` is used for optimistic concurrency: if the pattern changed since the form was loaded
  (e.g. edited on the tablet), the save is rejected with a "reload" message.

### 6.7 Vocabulary management

A **Settings → Lists** page with one tab per vocabulary: garment types, audiences, tags, size systems
(with their sizes), measurement types. For each entry: usage count, **rename**, **hide/show**
(built-ins), **delete** (user entries; confirmation shows how many patterns use it), **merge into…**
(re-points all references, then deletes the source), and **reorder** for display order. Size systems
also allow adding, renaming and reordering sizes; deleting a size that is in use requires confirmation
and removes it from those patterns and their charts.

Details (as implemented):

- Usage counts include patterns in the trash (deleting/merging affects them too).
- Names are unique per list, compared case- and diacritic-insensitively against every other
  entry's display name and, for built-ins that aren't renamed, their names in all locales. Renaming a
  built-in to its default name clears the override; **Reset to default name** does the same.
- Hide/show is offered for every entry (not only built-ins); hidden entries stay on patterns.
- **Merge** is offered for tags and measurement types, not size systems (sizes are system-specific).
  Merging a *built-in* source moves its references and then **hides** it, since built-ins can't be
  deleted. Measurement-type merges keep the target's value where a size has values for both.
- A size system keeps at least one size (otherwise seeding would re-create a built-in's sizes).
- Tag renames/merges/deletes re-index only the affected patterns; `updated_at` is not changed.
- Confirmations are inline expandable panels (`<details>`), so the pages need no JavaScript.

### 6.8 Delete, trash and restore

- **Delete** sets `deleted_at`. The pattern disappears from the library and search; its files stay on disk.
- **Trash page** lists deleted patterns with **Restore** and **Delete permanently**, plus **Empty trash**.
- Permanent deletion removes DB rows and the `library/<pattern_id>/` directory and thumbnail cache.
- If `trash_retention_days > 0`, items older than that are purged at startup.
- Deleting from the detail page redirects to the library with a "moved to the trash" message and an
  **Undo** button. Flash messages travel in a short-lived cookie holding only a message key and a
  numeric id; the text is translated when the next page renders.
- Only patterns in the trash can be purged (`POST /patterns/{id}/purge` returns 404 otherwise).

## 7. Routes

HTML pages (full page or htmx partial depending on the `HX-Request` header):

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Library grid (query params: `q`, `gt`, `aud`, `tag`, `sys`, `size`, `fit`, `m_<measurement type id>`, `tol`, `nochart`, `dmin`, `dmax`, `made`, `fav`, `sort`, `page`). |
| GET | `/patterns/new` | Add form. |
| POST | `/patterns` | Create. |
| GET | `/patterns/{id}` | Detail. |
| GET | `/patterns/{id}/edit` | Edit form. |
| POST | `/patterns/{id}` | Update. |
| POST | `/patterns/{id}/favorite` | Toggle favorite (partial). |
| POST | `/patterns/{id}/delete` | Move to trash. |
| POST | `/patterns/{id}/restore` | Restore. |
| POST | `/patterns/{id}/purge` | Delete permanently. |
| GET | `/trash` | Trash list. |
| POST | `/trash/empty` | Empty trash. |
| GET | `/import` | Bulk import page. |
| POST | `/uploads` | Upload files to staging; returns inspected file info (JSON for Alpine, or partial). |
| POST | `/import/proposal` | Bulk import: which paths to upload / proposed patterns for staged uploads (JSON). |
| POST | `/import` | Commit a bulk import (JSON rows; per-row results). |
| GET | `/files/{id}/preview` | Preview page. |
| GET | `/files/{id}/raw` | Stream the PDF (supports HTTP Range for pdf.js). `?download=1` for attachment. |
| GET | `/files/{id}/pages/{n}.webp` | Page thumbnail (`?w=` width, clamped). |
| GET | `/patterns/{id}/cover.webp` | Cover image. |
| GET | `/projector`, `/projector/...` | Static local Pattern Projector build (§8); locale-less URLs redirect to a locale. |
| GET | `/static/...` | CSS, JS, images and vendored libraries. |
| GET | `/suggest/{vocab}` | Autocomplete for designer, tag kinds, size systems, measurement types. |
| POST | `/size-systems` | Create a custom size system inline from the pattern form (JSON). |
| GET | `/about` | Version, offline statement, third-party licenses. |
| GET | `/settings/lists/{vocab}` | Vocabulary management; `vocab` is `garment_type`, `audience`, `general`, `size_system` or `measurement_type`. |
| POST | `/settings/lists/{vocab}` | Create entry. |
| POST | `/settings/lists/{vocab}/{id}` | `action` = `rename`, `reset_name`, `hide`, `show`, `up` or `down`. |
| POST | `/settings/lists/{vocab}/{id}/merge` | Merge into another entry. |
| POST | `/settings/lists/{vocab}/{id}/delete` | Delete entry. |
| GET | `/settings`, `/settings/lists` | Redirect to the first list. |
| GET | `/settings/lists/{vocab}/{id}` | Sizes of a size system; for other vocabularies redirects to the entry in its list. |
| POST | `/settings/lists/size_system/{id}/sizes` | Add sizes (comma-separated labels). |
| POST | `/settings/lists/size_system/{id}/sizes/{size_id}` | Rename or reorder a size. |
| POST | `/settings/lists/size_system/{id}/sizes/{size_id}/delete` | Delete a size. |
| GET | `/i18n/{locale}.json` | Client-side message catalog for Alpine components (§9). |
| POST | `/lang` | Language switcher: stores the chosen locale in the `rw_lang` cookie, redirects to `next`. |

Mutating requests are POST-only. Because there is no authentication, the server checks the
`Origin`/`Host` headers on POST to block cross-site requests from other websites the user visits
(CSRF/DNS-rebinding protection), and only accepts `Host` values matching configured or local addresses.

## 8. Pattern Projector integration

[Pattern Projector](https://www.patternprojector.com) is an open-source web app
(github.com/Pattern-Projector/pattern-projector) that displays a PDF calibrated to a projector. Robe
Ward bundles a local build so projection works with no internet access.

- **Build:** a script `scripts/build_projector.py` clones a pinned tag of the upstream repo, builds a
  static export, and copies it into `robeward/static/projector/`. The build output ships with the
  release (or is built once on install), so running the app never needs Node or the network.
  The build output is not committed to the repository; the user runs the script once.
- **Not built:** if `static/projector/` is missing, "Project" shows a dialog explaining how to run
  `scripts/build_projector.py` instead of opening the projector; the Download/Copy path actions
  still work.
- **Serving:** mounted at `/projector/` on the Robe Ward origin (the build sets the upstream base
  path accordingly), so it stays a stable, same-machine origin.
  Upstream (Next.js 13, next-intl) builds as a static export with
  `basePath: "/projector"` after small build-time patches (the next-intl middleware is replaced by
  `generateStaticParams`, the service worker and web manifest are dropped). Robe Ward redirects locale-less projector URLs
  (`/projector/`, `/projector/calibrate`) to the upstream locale closest to the request's, and
  "Project" opens `/projector/<locale>/calibrate`. `/projector/` responses have their own CSP:
  Next.js emits inline scripts, which are allowed by their per-page SHA-256 hashes (computed when
  served), plus inline styles; everything else stays `'self'` and frames are blocked.
- **Manual loading (v1):** upstream can't receive a file from another page, so there is no automatic
  hand-off. "Project" on a file:
  1. opens the local Pattern Projector in a new tab;
  2. shows a dialog on the Robe Ward page with the file's name and role, a **Download** button (the
     way to get the file on a tablet), and the file's full path on the server machine with a **Copy
     path** button (for when the browser runs on the same computer);
  3. the user picks the file with Pattern Projector's own file picker.
- **Future:** automatic hand-off, e.g. via an upstream contribution that loads a PDF from a URL
  parameter, or a small build-time patch. Not in v1.
- **Language:** if upstream is localized, pass the current Robe Ward locale through (URL or its own
  setting) where supported.
- **Offline audit:** the build script fails if the export references external hosts (scan for
  `http(s)://` in emitted HTML/JS/CSS, allowlisting license/comment text), and upstream analytics or
  telemetry must be disabled or patched out.
  The script removes Google Analytics, the Buy Me a Coffee widget and YouTube embeds, builds with
  Next.js telemetry off, and allowlists only hosts that appear as plain links or namespace strings;
  any external URL in a resource position (`src=`, `<link href=`, CSS `url()`) fails the audit.
  It needs git and Node.js ≥ 18 (upstream's vendored Yarn release is run with `node`).
- Projector calibration data is stored by Pattern Projector itself in the browser's local storage,
  which is per-origin; keep the Robe Ward origin (host + port) stable so calibration is not lost.
- Respect the upstream license; keep its LICENSE file and attribution in the build output and the
  app's About page.

## 9. Localization

Localization is built in from the first commit; v1 ships only `en`, but adding a language must
require only a new catalog (and, optionally, translated vocabulary names), with no code changes.

### 9.1 UI strings

- All user-facing strings go through gettext: `_()` / `ngettext()` in Python, `{% trans %}` /
  `{{ _('…') }}` in Jinja2 (`jinja2.ext.i18n`, `newstyle_gettext = True` for safe `%`-formatting).
- Catalogs: `robeward/locales/<locale>/LC_MESSAGES/messages.po`, compiled `.mo` built at package
  time. Workflow via Babel: `pybabel extract` (config in `babel.cfg` covering `.py`, `.html`, and
  the vocabulary module), `pybabel update`, `pybabel compile`. The `robeward i18n` CLI subcommand wraps these.
- No string concatenation to build sentences; use placeholders (`_('%(count)s patterns', count=n)`
  via `ngettext`) so translators can reorder words and handle plurals (e.g. Czech has three plural forms).
- Translator comments (`# Translators: …`) on ambiguous short strings like "Print" (the file role)
  vs "Print" (the verb). Use `pgettext` contexts where the same English word has different meanings.
- Alpine components get their strings from `/i18n/{locale}.json`, generated from the same catalog
  (messages marked with a `js` context or listed in `robeward/i18n_js.py`), inlined into the page as
  `<script type="application/json">` to avoid an extra request. A tiny `t(key, params)` helper does
  interpolation and plural selection (plural rules from Babel, exported with the catalog).
- Server-side validation messages and flash messages are translated at render time, not stored.
- A CI/test check fails if `pybabel extract` finds strings missing from the `en` catalog or if any
  template contains untranslated literal text outside `trans` blocks (a simple linter over templates
  with an allowlist for symbols like ★ and numbers).

### 9.2 Locale selection

- `language = "auto"`: negotiate per request from `Accept-Language` against available locales
  (Babel `negotiate_locale`), falling back to `en`. Different devices on the LAN may therefore see
  different languages.
- `language = "<code>"`: force that locale for everyone.
- A language switcher appears in the footer once more than one locale is available; the choice is
  stored in a cookie and wins over `Accept-Language`.
- `<html lang="…">` reflects the active locale. Layout uses CSS logical properties
  (`margin-inline-start`, etc.) so a future right-to-left language needs only `dir="rtl"`.

### 9.3 Formatting

- Numbers, dates and currency are formatted with Babel for the active locale
  (`format_decimal`, `format_date`, `format_currency`) via Jinja filters (`|num`, `|date`, `|money`).
- Numeric inputs accept the locale's decimal separator (`92,5` and `92.5` both parse in a
  comma-decimal locale); parsing happens server-side with Babel's `parse_decimal`. Inputs use
  `inputmode="decimal"` rather than `type="number"` to avoid browser-specific locale behavior.
- Units are always SI and are rendered by a `|si` filter, e.g. `value_cm|si("cm")` → "92,5 cm"
  with a locale-appropriate non-breaking space.
- Sorting text (names, designers, vocabulary entries) uses a locale-aware key in Python (casefold +
  diacritic-insensitive), not SQLite `NOCASE`, which is ASCII-only. A custom SQLite collation
  registered on the connection provides the same ordering for `ORDER BY`.

### 9.4 Data

- Built-in vocabulary entries (garment types, audiences, size systems, measurement types) and file
  roles are translated through the catalog (§5.1). User-created entries and all pattern content
  (names, notes, …) are user data and are never translated.
- Search: the FTS index stores tag display names in the index language (§5.3). Additionally, the
  search query is matched against built-in vocabulary names in *all* available locales, and matching
  slugs are added to the query, so "šaty" finds dresses even when the index language is English.
- Filenames, slugs and database values never depend on the UI language.

## 10. Privacy & security

- No outbound network requests at runtime. All JS/CSS/fonts are vendored. Source URLs are rendered
  as plain links with `rel="noreferrer noopener"`; following them is the user's explicit action.
- A test asserts that rendered pages contain no external `src`/`href` resources (other than user
  source links), and the dependency list contains no telemetry.
- Uploaded files: only PDFs accepted (magic bytes `%PDF-` plus successful `pypdfium2` open); max size
  configurable (default 500 MB). Cover uploads: JPEG/PNG/WebP, decoded and re-encoded by Pillow.
- All stored paths are generated by the app; user-supplied filenames are sanitized and never used to
  build paths outside `library/`.
- Notes markdown is rendered with HTML escaped; templates autoescape.
- Content-Security-Policy: `default-src 'self'`; use the CSP-compatible build of Alpine to avoid
  `'unsafe-eval'`.

## 11. Operational concerns

- **Backups:** not a v1 feature. The README documents that stopping the app and copying `<data_dir>`
  is a complete backup, or using `sqlite3 .backup` for the DB while running (WAL mode).
- **Integrity check:** `robeward check` reports DB rows whose files are missing, files in `library/`
  with no DB row, and chart rows for sizes the pattern no longer has, with an option to fix them.
  It also reports uploaded covers missing on disk and thumbnail cache directories of deleted files.
  `--fix` deletes the rows of missing files and stale chart rows, removes orphaned files and
  directories (only inside the data directory; symlinks are removed, never followed) and switches
  patterns with a missing uploaded cover back to the automatic cover. It is non-interactive, prints
  every action, and should be run while the server is stopped. Exit status 1 = problems found.
- **Thumbnails:** rendered lazily, cached; `robeward thumbs` prints the cache size and
  `robeward thumbs --rebuild` clears the cache and renders the thumbnails the UI uses (every page at
  160 and 320 px for the preview strip, page 1 at 640 px for automatic covers).
- **Search index:** `robeward reindex` rebuilds the FTS table.
- **Logging:** to stdout and a rotating file in `<data_dir>/logs/`. Log messages are in English
  (not localized).
- **Windows:** paths via `pathlib`; avoid filenames illegal on Windows; long-path safe names (truncate
  sanitized filenames to 80 characters).

## 12. Project layout

```
robe-ward/
  pyproject.toml
  babel.cfg
  README.md
  SPEC.md
  CLAUDE.md              # working notes for contributors/agents
  robeward/
    __main__.py          # CLI: serve, i18n; registers the commands in cli_extra.py
    cli_extra.py         # CLI: import, check, thumbs, reindex
    config.py            # config.toml loading, derived paths
    db.py                # connection, migrations, custom collation
    migrations/0001_init.sql ...
    seeds.py             # built-in vocabularies and size systems (by slug)
    vocab.py             # translatable names of built-ins and file roles (gettext msgids)
    models/              # domain layer
      common.py          #   timestamps, errors, name matching, file-aware write transaction
      patterns.py        #   create/update/read, favorite, trash/restore/purge
      editor.py          #   saving a pattern with tags, files, sizes, chart and cover at once
      files.py           #   staged uploads, adding/removing files, roles, order
      covers.py          #   automatic and uploaded covers
      tags.py            #   tags of the three kinds
      vocab_admin.py     #   Settings → Lists operations (rename, hide, merge, delete, reorder)
    library.py           # library query: filters, sorting, paging
    search.py            # FTS sync, query building, multi-locale vocab matching
    sizes.py             # size systems, ranges, size chart, measurement-fit query
    storage.py           # library paths, staging, atomic copy, hashing
    pdf.py               # inspect, render pages, paper-size naming
    thumbs.py            # thumbnail cache (render on demand, rebuild)
    importer.py          # role heuristics + bulk-import grouping (shared by UI and CLI)
    bulk_import.py       # committing reviewed import rows; CLI import flow
    integrity.py         # `robeward check`
    maintenance.py       # startup housekeeping (staging cleanup, trash retention)
    projector.py         # locating the Pattern Projector build, locales, CSP hashes
    i18n.py              # locale negotiation, Babel filters, pseudo-locale, JS catalog export
    i18n_js.py           # message ids used by Alpine components
    i18n_check.py        # catalog completeness check
    locales/messages.pot, locales/en/LC_MESSAGES/messages.po
    web/
      app.py             # FastAPI app, middleware (Host/Origin check, CSP, locale)
      deps.py            # FastAPI dependencies (DB connection, config)
      render.py          # Jinja environment, render() helper
      template_helpers.py# Jinja globals and filters
      flash.py           # one-shot flash messages (cookie)
      pattern_form.py    # add/edit form parsing and validation
      routes/            # core, library, patterns, files, preview, suggest, trash,
                         # settings, imports, projector
      templates/         # base.html, library.html, patterns/, files/, settings/, partials/ ...
    static/
      css/               # app.css + per-page stylesheets
      js/                # Alpine components, RW.t() helper
      img/
      vendor/            # htmx, alpine (CSP build), pdfjs
      projector/         # built Pattern Projector (not in the repository)
  scripts/build_projector.py
  tests/
```

## 13. Testing

- Unit tests: role heuristics, grouping, filename sanitization, FTS queries, migrations, size-range
  expansion, measurement-fit query (tolerance edges, multiple measurements, missing charts), paper-size
  naming, locale-aware decimal parsing.
- Integration tests with FastAPI's `TestClient` against a temp data dir: add/edit/delete/restore/purge,
  bulk import, duplicate detection, range requests, concurrency conflict on edit, vocabulary
  merge/delete with references.
- i18n tests: catalog completeness, template literal-text linter, and a **pseudo-locale** (`en_XA`,
  generated automatically, e.g. "Pättèrñ ńàmé [!!!]") used in a test run to catch untranslated strings
  and layout assumptions; pseudo-locale and decimal-comma formatting are checked on key pages.
- Fixture PDFs generated in tests (A4, Letter, A0, multi-page).
- No-egress test: rendered pages contain no external resources; optionally run the test suite with
  sockets to non-loopback addresses blocked.

## 14. Milestones

1. **Skeleton:** config, DB + migrations + seeds, storage, `serve`, base layout with vendored
   htmx/Alpine, **i18n plumbing** (Babel, Jinja ext, filters, locale negotiation, pseudo-locale, JS catalog).
2. **Core CRUD:** add (single), detail, edit with garment types/audiences/tags, files with roles,
   open/download PDF.
3. **Sizes:** size systems, size picker, size chart, size summary on cards.
4. **Library:** grid, covers (auto + upload), search (FTS), filters including size and
   "fits my measurements", sort, favorites.
5. **Preview:** thumbnails, pdf.js viewer.
6. **Vocabulary management** and **trash**.
7. **Bulk import:** UI review table and CLI.
8. **Pattern Projector:** build script, local hosting, "Project" dialog, offline audit.
9. **Polish:** tablet layout, `check`/`thumbs`/`reindex` commands, no-egress and i18n tests,
   README.

## 15. Decisions & future work

- Size charts hold **body measurements only**; finished-garment measurements aren't planned.
- The seeded size systems, garment types, audiences and measurement types are the v1 starting set;
  they can be changed in later migrations (by slug) or by the user via Settings → Lists.
- Future versions: automatic PDF hand-off to Pattern Projector, backup/export, further languages.
