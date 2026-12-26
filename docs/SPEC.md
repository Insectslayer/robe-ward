# Robe Ward — Design Spec

Status: v1 spec · draft · 2026-11-22

## 1. Overview

Robe Ward is a personal, local-first library for sewing patterns. It stores pattern PDFs in a
managed folder, keeps their metadata in SQLite, and serves a small web UI for browsing, previewing,
editing and projecting patterns. It runs on the user's computer and can be used from other devices
(e.g. a tablet) on the home network.
It uses a local copy of [Pattern Projector](https://github.com/Pattern-Projector/pattern-projector)
to project the patterns directly.

### Goals

- Browse a pattern library as a thumbnail grid with filters and full-text search.
- Preview patterns (cover, page thumbnails) and any of a pattern's files (PDF, image, text).
- Open a pattern file in a locally hosted copy of Pattern Projector with one click.
- Add patterns one by one or in bulk; edit their metadata.
- Find patterns by size.
- Soft-delete patterns to a trash and restore them.
- Bundle a local customized version of Pattern Projector.
- Automatic hand-off of a PDF to Pattern Projector, which handles the projection, and saving PDFs
  stitched in Pattern Projector back into the library.
- **Zero network egress.** The app never contacts the internet: no CDNs, web fonts, analytics,
  update checks or remote API calls.
- **SI units throughout** and **completely in Czech language**.

### Non-goals (v1)

- Multi-user accounts, permissions or authentication.
- Cloud sync or remote access outside the LAN.
- Backup/export (the library folder + DB file can be copied manually; see §11).
- Automatic metadata extraction from PDFs.
- Editing PDFs in Robe Ward itself (layering, page tiling, merging). Stitching is done in Pattern
  Projector (§9).
- Native mobile or desktop app packaging.
- Imperial units or unit conversion.
- Languages other than Czech. The UI text is written in Czech directly; there is no translation
  layer.

## 2. Platforms & deployment

- **Server:** Linux and Windows. Python 3.14+.
- **Clients:** any modern browser (Firefox, Chrome) on localhost or the LAN.
- **Distribution:** a standard Python package (`pyproject.toml`), installed into a virtual
  environment with pip (`python -m venv .venv`, `pip install -e .`) and started with
  `robeward serve`. The project stays uv-compatible but doesn't require uv. No installer in v1.
- **Network binding:** configurable host. Default `127.0.0.1`; set `host = "0.0.0.0"` to enable LAN
  access. No authentication — the home network is trusted. The README must warn about this and
  mention the Windows firewall prompt.

## 3. Tech stack

| Concern | Choice | Notes |
|---|---|---|
| Web framework | FastAPI + Uvicorn | Routing, form handling, file streaming with HTTP Range (`FileResponse`), streamed responses (ZIP download). |
| Form uploads | `python-multipart` | Required by FastAPI for forms. Request size limits are enforced by our own middleware while the body streams in. |
| Templates | Jinja2 | Server-rendered HTML, Czech text. |
| Interactivity | htmx + Alpine.js (CSP build) | Vendored into `static/vendor/`, never loaded from a CDN. |
| Rich-text editor | Milkdown core (headless, on ProseMirror + remark) | Notes and fabric notes, in the style of GitLab's comment editor (§6.6). No theme of its own: the editor, our toolbar and the mode switch are styled in `static/css/editor.css`. Markdown-native (CommonMark + GFM). Bundled by `scripts/build_editor.py` (esbuild) into `static/vendor/editor.min.js`, which is committed, so Node is only needed to update the editor. |
| Markdown rendering | `markdown-it-py` + `mdit-py-plugins` | Notes, fabric notes and `.md` previews. Raw HTML disabled; GFM extensions (tables, strikethrough, task lists) to match the editor; images pointing outside the app are dropped. |
| Styling | Plain CSS | No build step. System font stack only. |
| Database | SQLite via stdlib `sqlite3` | FTS5 for search. WAL mode. Foreign keys enforced (§5). |
| Czech collation | Own pure-Python sort key | Registered with `create_collation`: `ch` after `h`, č ř š ž as separate letters, other diacritics only break ties. The same normalisation backs the case- and diacritic-insensitive name comparison. No ICU or OS locale needed. |
| Migrations | Numbered `.sql` files tracked with `PRAGMA user_version` | Applied automatically at startup. |
| PDF rendering | `pypdfium2` | Validation, page count and size, thumbnails. PDFium is not thread-safe: every call goes through one process-wide lock. |
| Image handling | Pillow | Image validation, thumbnails (WebP). |
| Archives, text, config | stdlib `zipfile`, `tarfile`, `codecs`, `tomllib` | `zipfile` decodes non-UTF-8 names as CP852 (`metadata_encoding`). |
| In-browser PDF viewer | pdf.js (vendored) | A small viewer of our own on the pdf.js library (page canvas + server-rendered thumbnail strip), not the full `viewer.html`. `isEvalSupported: false`; worker loaded from `/static`. |
| Projector | Pattern Projector, local build | See §9. Building it needs `git` and Node.js on the developer's machine, never at runtime. |
| Config / paths | `platformdirs` + TOML config | |
| Packaging / dev | venv + pip, `pytest`, `httpx` (TestClient), `ruff` | End-to-end tests are run by an agent in a real browser (§12). |

Rationale for server rendering over an SPA: the library is small (hundreds of patterns), the server is
on localhost/LAN, and htmx covers search-as-you-type, inline edits and partial reloads without a Node
toolchain. Alpine handles purely local UI state (tag inputs, the size picker, the bulk-import review
table). Logic that needs tests stays on the server: e.g. the bulk-import rows are computed by
`importer` in Python (§6.5), not in JavaScript.

The editor in the browser (Milkdown/remark) and the server renderer (`markdown-it-py`) parse
Markdown independently; both follow CommonMark + GFM, and small differences in rare constructs are
accepted.

### 3.1 Visual design

Calm and neutral, with the colors of a hawfinch (dlask): near-white surfaces, blue-black (wing) text,
cinnamon (head) as the only accent, steel grey-blue (bill) for keyboard focus and pale buff (breast)
for tints. Covers and colored tags are the only other strong colors. Light theme only.

- The colors are CSS variables in `static/css/app.css`; page stylesheets use the role variables
  (`--fg`, `--accent`, `--line`, …), not literal colors, so a dark theme can be added later.
- Header: **Knihovna**, **Koš** and **Nastavení** on the left; **Hromadný import** and **Přidat
  střih** (primary) as buttons on the right.
- Pages get their final design one by one; the grey explanatory notes (`.wf-note`) are wireframe
  leftovers and go away with it. Done: library, pattern detail, Add/Edit form, bulk import.

## 4. Data storage

### 4.1 Directories

Defaults come from `platformdirs`; all paths are overridable in the config.

```
<data_dir>/                      # e.g. ~/.local/share/robeward, %LOCALAPPDATA%\robeward
  robeward.sqlite3
  library/
    <pattern_id>/                # numeric id, never renamed
      files/
        <file_id>-<sanitized-original-name>.<ext>   # .pdf, .jpg/.png/.webp, .txt/.md
  staging/<upload_id>/           # uploads awaiting save; cleaned after 24 h
  cache/
    thumbs/<file_id>/p<page>-<width>.webp   # regenerable, safe to delete
  logs/
<config_dir>/config.toml
```

- Directories are named by id, not by title, so renaming a pattern never moves files.
- When a file is **added**, the source is **copied** into the library unchanged. The original is
  never touched.
- Writes are atomic: copy to a temp file in the same directory, `fsync`, rename.
- A SHA-256 of each file is stored. If an added file's hash already exists, the UI shows a warning
  with a link to the pattern that has it; the user removes the file if it isn't wanted (there are
  no extra "add anyway / skip" buttons).
- The extension of the stored file (chosen by the app from the detected content, not taken from the
  upload) tells PDFs, images and text files apart; there is no separate media-type column.

### 4.2 Config (`config.toml`)

```toml
host = "127.0.0.1"
port = 80                # Linux: ports below 1024 need extra rights; use e.g. 8765 there
data_dir = ""            # empty = platform default
open_browser = true      # open the UI on `serve`
trash_retention_days = 0 # 0 = never auto-purge
projector_dir = ""       # Pattern Projector build; empty = robeward/static/projector
max_upload_mb = 500      # largest accepted upload
allowed_hosts = []       # extra Host header names accepted (besides localhost, IPs, hostname)
```

The config file location comes from `platformdirs` (`~/.config/robeward/config.toml` on Linux,
`%LOCALAPPDATA%\robeward\config.toml` on Windows) and can be overridden with `--config` or the
`ROBEWARD_CONFIG` environment variable; `ROBEWARD_DATA_DIR` overrides `data_dir`. Unknown keys are
an error.

## 5. Data model

The schema diagram is `docs/schema.drawio`.

All timestamps are ISO-8601 UTC text. **All lengths are stored in SI units with the unit in the
column name** (`_cm`, `_m`, `_mm`); there are no unit columns and no conversions. Booleans are
`INTEGER` 0/1.

**Foreign keys** are enforced: `db.connect()` sets `PRAGMA foreign_keys = ON` on every connection.
Delete behaviour:

| Foreign key | On delete | Effect |
|---|---|---|
| `pattern_tags.pattern_id`, `pattern_sizes.pattern_id`, `pattern_files.pattern_id` | `CASCADE` | Purging a pattern is a single `DELETE FROM patterns`; its tag links, size links and file rows go with it. |
| `pattern_tags.tag_id`, `pattern_sizes.size_id` | `CASCADE` | Deleting a tag or size removes it from every pattern; the patterns stay. |
| `tags.color_id`, `sizes.color_id` | `NO ACTION` | A color still in use can't be deleted (only a migration could try). |

Cascades only remove database rows: files on disk and the thumbnail cache are removed by app code
(§6.8). Moving a pattern to the trash only sets `deleted_at` and cascades nothing.

**Indexes.** Primary keys and `UNIQUE` constraints index themselves. In addition:

| Index | Used by |
|---|---|
| `pattern_tags(tag_id)` | Tag filters, usage counts, re-indexing after tag changes, cascades when a tag is deleted. |
| `pattern_sizes(size_id)` | Size filter, usage counts, cascades when a size is deleted. |
| `pattern_files(pattern_id)` | Listing a pattern's files, cascades when a pattern is purged. |
| `pattern_files(sha256)` | Duplicate check on upload. |

The partial unique index for covers (§5.4) contains only cover rows, so it doesn't replace
`pattern_files(pattern_id)`. `patterns(deleted_at)` is deliberately not indexed: most patterns are
active, so it wouldn't narrow library queries.

### 5.1 Colors

#### `colors`

A curated, fixed palette used by tags and sizes. Seeded by a migration and read-only in the app (no
settings page); the list changes only through a new migration.

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| slug | TEXT NOT NULL UNIQUE | Also the CSS class: `.color--<slug>`. |
| name | TEXT NOT NULL | Czech name shown in the color picker. |
| sort_order | INTEGER NOT NULL | Order of the swatches in the picker. |

The actual colors live in `static/css/app.css`, not in the database: inline `style=""` is blocked
by the CSP (§10), so each slug has a class that sets background, text and border together. Every
color is a light background with dark text of the same hue, chosen to stay readable and distinct.

Seeded palette:

| slug | name |
|---|---|
| `gray` | Šedá |
| `red` | Červená |
| `orange` | Oranžová |
| `yellow` | Žlutá |
| `green` | Zelená |
| `teal` | Tyrkysová |
| `blue` | Modrá |
| `purple` | Fialová |
| `pink` | Růžová |
| `brown` | Hnědá |

Entries that reference a color have a nullable `color_id`; `NULL` means the neutral default style.
In forms the color is picked from a row of swatches with a "no color" option.

### 5.2 Tags

#### `tags`

One table for all tag-like facets, partitioned by `kind`. The list is user-extendable; it ships with
**built-in** entries.

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| kind | TEXT NOT NULL | `garment_type`, `audience`, `fabric` or `general`. |
| slug | TEXT | Built-ins only; NULL for user-created tags. `UNIQUE(kind, slug)`. |
| name | TEXT NOT NULL | Display name. `UNIQUE(kind, name COLLATE NOCASE)`. |
| is_hidden | INTEGER | 0/1. Hidden tags aren't offered in pickers and filters but stay on patterns. |
| sort_order | INTEGER | Display order in pickers and filters. |
| color_id | INTEGER FK → colors | NULL = neutral. |

- A non-NULL `slug` marks a built-in tag. Built-ins can be renamed and hidden but not deleted, so
  code and migrations can rely on their slugs.
- User-created tags have `slug = NULL` and can be deleted.
- `NOCASE` only folds ASCII; uniqueness of names (case- and diacritic-insensitive, e.g. "Šaty" =
  "šaty" = "saty") is checked in app code.

Built-in seeds:

| kind | slug → name |
|---|---|
| `garment_type` | `dress` Šaty, `skirt` Sukně, `trousers` Kalhoty, `shorts` Šortky, `jumpsuit` Overal, `top` Top, `shirt` Košile, `t_shirt` Tričko, `blouse` Halenka, `jacket` Bunda, `coat` Kabát, `vest` Vesta, `cardigan` Kardigan, `sweater` Svetr, `hoodie` Mikina, `underwear` Spodní prádlo, `swimwear` Plavky, `sleepwear` Na spaní, `activewear` Sportovní, `accessory` Doplňky, `bag` Taška, `hat` Pokrývka hlavy |
| `audience` | `women` Ženy, `men` Muži, `unisex` Unisex, `kids` Děti, `teens` Dospívající, `baby` Miminka, `plus_size` Nadměrné velikosti, `maternity` Těhotenské |
| `fabric` | `cotton` Bavlna, `linen` Len, `viscose` Viskóza, `silk` Hedvábí, `wool` Vlna, `jersey` Úplet, `sweatshirt` Teplákovina, `fleece` Fleece, `softshell` Softshell, `denim` Džínovina, `flannel` Flanel, `chiffon` Šifon, `satin` Satén, `lining` Podšívka |
| `general` | none (free-form tags are all user-created) |

#### `pattern_tags`

`pattern_tags(pattern_id, tag_id, PRIMARY KEY(pattern_id, tag_id))`. A pattern can have any number
of garment types, audiences, fabrics and general tags (e.g. a set that is both *dress* and *top*,
for *women* and *teens*, sewn from *jersey* or *viscose*).

### 5.3 Sizes

#### `sizes`

Sizes work like tags: one table, partitioned by `kind`, which is the **size system** (e.g. `EU`,
`US`). Unlike tag kinds, size kinds are free text: creating a size with a new kind creates a new
system (e.g. a designer-specific "Named 0–12"). There is no separate size-system table.

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| kind | TEXT NOT NULL | Size system. |
| label | TEXT NOT NULL | The size, e.g. "38", "XL", "116". `UNIQUE(kind, label)`. |
| sort_order | INTEGER NOT NULL | Order within the kind; defines ranges ("34–52"). |
| is_hidden | INTEGER | 0/1. Hidden sizes aren't offered in pickers and filters but stay on patterns. |
| color_id | INTEGER FK → colors | NULL = neutral. |

- Size systems are listed alphabetically by `kind`.
- Renaming a system updates `kind` on all its sizes.
- The color is stored per size; the UI offers a "color for the whole system" action that sets it on
  every size of the kind, and new sizes added to a system take the color the system already uses.
- Seeded sizes have no built-in protection: all sizes can be renamed, hidden and deleted. Seeds are
  inserted once, by a migration.

Seeded systems:

| kind | Sizes |
|---|---|
| `EU` | 30–66, step 2 |
| `US` | 00, 0–30, step 2 |
| `UK` | 4–32, step 2 |
| `Mezinárodní` | XXS, XS, S, M, L, XL, XXL, 3XL, 4XL, 5XL |
| `Dětské` | 50–176, step 6 (the label is the body height in cm) |

#### `pattern_sizes`

`pattern_sizes(pattern_id, size_id, PRIMARY KEY(pattern_id, size_id))` — the exact set of sizes the
pattern includes. A pattern can include sizes from several systems (e.g. EU 34–52 *and* XS–XXL).
Ranges with gaps are representable (e.g. only even letter sizes).

### 5.4 Patterns

#### `patterns`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| name | TEXT NOT NULL | |
| fabric_notes | TEXT | Markdown, rendered safely like `notes`. Free text about fabrics: amounts, which fabric is for what, etc., e.g. "2,4 m při šířce 140 cm (velikost 40); viskóza na podšívku". The recommended fabrics themselves are `fabric` tags. |
| hardware | TEXT | Zips, buttons, etc. required for the finished product. |
| is_made | INTEGER | 0/1. |
| is_favorite | INTEGER | 0/1. |
| notes | TEXT | Markdown, rendered safely (escaped HTML). |
| created_at, updated_at | TEXT | |
| deleted_at | TEXT | NULL = active; set = in trash. |

#### `pattern_files`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| pattern_id | INTEGER FK, ON DELETE CASCADE | |
| kind | TEXT NOT NULL | `instructions`, `pattern` or `other` (see below). |
| is_cover | INTEGER NOT NULL | 0/1, default 0. 1 = this file is the pattern's cover (§5.6). |
| label | TEXT | Optional, e.g. "A4 se švovými přídavky". |
| original_filename | TEXT | |
| stored_path | TEXT | Relative to `library/`. Its extension identifies the file type. |
| sha256 | TEXT | Indexed. |
| size_bytes | INTEGER | |
| page_count | INTEGER | PDFs only; NULL for images and text. |
| page_width_mm, page_height_mm | REAL | Of the first page; used to show the paper size. PDFs only. |
| added_at | TEXT | |

A pattern has **at most one cover**: a partial unique index
`UNIQUE(pattern_id) WHERE is_cover = 1`. A pattern can have any number of files of each kind.

File kinds (a fixed list in code; the Czech labels live in the code too):

| kind | Meaning | File types |
|---|---|---|
| `instructions` | Sewing instructions: steps, illustrations, size chart, fabric requirements. | PDF, JPEG, PNG, WebP, text (`.txt`, `.md`) |
| `pattern` | The pattern pieces, in any layout: A4/Letter for home printing, A0 for a copy shop, or a projector file. The paper size is shown from the page dimensions. | PDF |
| `other` | Anything else: fabric layouts, bonus pieces, photos, a license, notes. | PDF, JPEG, PNG, WebP, text (`.txt`, `.md`) |

Text files must decode as UTF-8 or Windows-1250 (common for older Czech files) and contain no NUL
bytes.

Files have no stored order. The app lists them **by kind** (instructions, pattern, other;
within a kind by name) or **by name**; the name is the label if set, else the original filename,
compared in Czech alphabetical order.

### 5.5 Search index

`patterns_fts` (FTS5): a contentless table (`content=''`, `contentless_delete=1`, rowid = pattern id)
over `name, fabric_notes, hardware, notes, tag_names`. `tag_names` holds the names of all the
pattern's tags (garment types, audiences, fabrics, general). Sizes are not indexed; they're found
with the size filter only (§6.1).

It's kept in sync by app code on every save, and the affected patterns are re-indexed when tags are
renamed, merged or deleted. Tokenizer: `unicode61 remove_diacritics 2` so "šaty" matches "saty".

### 5.6 Cover

The cover is the picture on the library card and the detail page. It is **one of the pattern's own
files**, a PDF (page 1) or an image, marked with `is_cover`. Nothing else is stored for it: the app
shows a cached thumbnail of that file (§11), and the file is listed, downloaded and edited like any
other.

- A file can't be the cover without being a file of the pattern. Text files can't be the cover.
- The cover follows its file: when the file's content is replaced, the cover is the new content
  (none, if that is a text); when the file is removed, the pattern has no cover.
- A pattern without a cover shows a placeholder image, as does a cover that can't be rendered.

In the Czech UI the cover is called **náhled**.

## 6. Features

### 6.1 Library (home page)

- A responsive grid of cards: cover, name, garment types, size summary (e.g. "EU 34–52"), and
  badges (favorite ★, made ✓). Tags and sizes are shown as chips in their color.
- **Search box:** FTS query, debounced (`hx-trigger="input changed delay:250ms"`), replaces the grid
  partial. The URL is updated (`hx-push-url`) so searches are bookmarkable and Back works.
- **Filter sidebar**; up to 1000 px wide (tablet held upright, phone) it is a slide-in drawer opened
  with **Filtry (N)**, so the covers get the full width. Within a facet, multiple values are
  combined with OR; facets are combined with AND.
  - Each facet is a collapsible group. Garment type, audience and size start open, fabric and tags
    closed unless something in them is selected; a closed or open group shows how many of its
    entries are selected. Groups stay open or closed when the results are refreshed.
  - Tags without a color are plain text here, and sizes are neutral toggles, to keep it quiet.
  - Garment type (multi-select, OR).
  - Audience (multi-select, OR).
  - Fabric (multi-select, OR).
  - Tags (multi-select; AND, since general tags are usually refinements).
  - **Size:** one collapsible list per size system, closed unless one of its sizes is selected (or it
    is the only system). Sizes can be ticked across systems; patterns that include any of them match.
  - Made / not made, favorites only.
  - The facets list only entries in use by active patterns (plus any that are selected); hidden
    entries are not offered. Each entry shows its count: without filters the number of active
    patterns that have it; with filters (search included) two numbers, `shown (total)` — the
    patterns among those currently shown, then all active patterns in parentheses. The results
    header shows the pattern count the same way, e.g. "5 střihů (16)".
  - The sidebar is refreshed together with the results, so its counts and ticks stay current.
- **Active filters** are shown as chips above the grid (search text, status, each tag and
  size), each with a × that removes just that filter; with two or more chips a
  **Zrušit vše** link clears them all.
- **Sort:** recently added (default), name, recently updated. Search results follow the chosen sort
  too; there is no relevance ranking.
- Quick toggle of favorite directly on the card (htmx `POST`, swaps the badge).
- **Multi-select:** a **Vybrat** button switches the grid to selection mode with a checkbox on each
  card; a click anywhere on a card (except its favorite star) selects or deselects it. **Vybrat vše
  (N)** selects every pattern matching the current search and filters (not only the loaded cards).
  An action bar applies to the selection:
  - add or remove tags of any kind (garment type, audience, fabric, general);
  - mark as made / not made, favorite / not favorite;
  - move to the trash, after an inline confirmation ("Opravdu přesunout 5 střihů do koše?"), with
    an **Undo** that restores all of them (§6.8).

  Each changed pattern gets a new `updated_at` and is re-indexed. Changing the search or filters
  clears the selection.
- Empty state with an "Add pattern" call to action.
- The page fills the window and doesn't scroll as a whole: the header, toolbar and selection bar stay
  in place, and the filters and the pattern list scroll separately. On phones (and in very low
  windows) the page scrolls normally, since the fixed parts would leave too little room.
- Pagination: infinite scroll via `hx-trigger="intersect once"`, 48 cards per page.

### 6.2 Pattern detail

- **Layout:** two columns. Left: cover, garment type, audience and general tags, sizing (sizes per
  system), materials (fabric chips, fabric notes, hardware) and dates; chips are on the same line as
  their label. Right: the header, files, notes. On phones a small cover sits beside
  the header, followed by files, notes, then the rest of the left column.
- Header: name, favorite and made badges. A **⋮** menu in its corner holds the actions: **Edit**, add to / remove from
  favorites, **Stáhnout vše** and **Delete**.
- **Quick notes:** the notes panel has an edit button that swaps it for the rich-text editor in
  place (htmx), so a note can be added while sewing without opening Edit. Saving uses the same
  `updated_at` check as Edit (§6.6); on a conflict the typed text stays in the editor with a
  "reload" message so it isn't lost.
- **Stáhnout vše** downloads all the pattern's files as one ZIP, streamed and built on the fly
  (stored without compression, since PDFs are already compressed). The ZIP is named after the
  pattern; files keep their original filenames (UTF-8, " (2)" appended on clashes).
- **Files list** (the cover has a **náhled** badge): kind, label, page count, paper size (named when it matches A0–A4 or US Letter
  within ±2 mm, else "W × H mm"), file size. Sorted by kind (default) or by name (§5.4), switchable
  in the list header; sorted by kind, the files are grouped under the kind names. Per-file actions:
  - **Preview** (Czech label **Zobrazit**): opens the preview view (§6.3).
  - **Open**: `GET /files/{id}/raw` with `Content-Disposition: inline` in a new tab (the browser's
    own viewer).
  - **Download**: same with `attachment`.
  - **Project** (PDFs): opens the file in the local Pattern Projector in a new tab (§9). Shown for
    every PDF; highlighted for `pattern` files.

### 6.3 Preview

One preview page for every file type:

- **PDF:** page thumbnail strip (lazy-loaded WebP thumbnails, rendered on demand and cached) and a
  main pane with the vendored pdf.js viewer (zoom, page navigation). Thumbnails for large-format
  pages (A0) are rendered at a capped pixel size to bound memory and time.
- **Image**: the image fitted to the window, with zoom to 100 %.
- **Text** (decoded as UTF-8, else Windows-1250): `.txt` files as escaped, preformatted text;
  `.md` files rendered as Markdown with the same safe renderer as notes (HTML in the file is
  escaped, links get `rel="noreferrer noopener"`, images pointing outside the app aren't loaded).
  A button switches to the raw source. Files over 1 MB show the first 1 MB with a note.

### 6.4 Add pattern

1. Upload one or more files or folders (file picker or drag-and-drop; upload progress shown).
   Accepted types per kind are listed in §5.4. All supported files inside a folder, at any depth,
   become files of this pattern; archives count as folders (§6.4.3).
2. Files are stored in the staging area, hashed and inspected (page count, page size). Duplicates
   are flagged. Each file gets a suggested kind (§6.4.1); the user changes it as needed.
3. The form asks for metadata (same sections as Edit, §6.6).
   The name defaults to the name of the uploaded folder, or else of the first file, without
   extension; the user edits it.
4. **Cover:** the first place of the file list is the highlighted **cover slot** (§6.6). It starts
   with the suggested cover (§6.4.2) and follows the suggestion while files are added, until the
   user changes it.
5. On save, files move from staging into `library/<pattern_id>/files/`:
   DB rows are inserted first, files are written, then commit; on failure the files are removed and
   the transaction is rolled back.
6. Staging directories older than 24 h are cleaned up at startup.

#### 6.4.1 Kind suggestion

`importer.suggest_kind` (shared by single upload, the bulk-import review list and the CLI)
suggests a kind from the filename and the file type. The first matching rule wins:

| # | Condition | Suggested kind |
|---|---|---|
| 1 | The filename contains an instructions keyword | `instructions` |
| 2 | Image or text file | `other` |
| 3 | PDF whose first page is larger than A3 | `pattern` |
| 4 | Any other PDF | `pattern` |

Instructions keywords: návod, instrukce, postup, instructions, instruction, manual, tutorial,
guide, anleitung. They're matched case- and diacritic-insensitively as whole words, with the
filename split on spaces, `_`, `-` and `.` (so `Ella-navod-A4.pdf` → `instructions`). The
PDF content is not analysed (see Non-goals).

#### 6.4.2 Cover suggestion

`importer.suggest_cover` (shared by Add, the bulk-import review list and the CLI) picks the file to
use as the cover. The first match wins; "first" means first by name:

1. the first image;
2. the first `instructions` PDF or image (page 1 of a PDF);
3. the first `pattern` PDF (page 1);
4. no cover.

Filenames are not matched against keywords.

#### 6.4.3 Archives

An archive is **treated as a folder** wherever files are accepted (Add, bulk import, CLI),
including archives inside folders or other archives (at most 3 levels deep). It's unpacked in the
staging area and named after its filename without extension; the archive itself isn't stored.

- Formats (Python standard library): ZIP and TAR (`.tar`, `.tar.gz`/`.tgz`, `.tar.bz2`, `.tar.xz`),
  detected by content.
- ZIP filenames without the UTF-8 flag are decoded as CP852 (what Czech Windows uses), not CP437.
- Limits per outermost archive, including archives inside it: the unpacked size counts against
  `max_upload_mb`, at most 1000 entries. Encrypted archives are rejected with a message. See §10 for
  path safety.

### 6.5 Bulk import

Bulk import creates **many patterns at once**, e.g. when moving an existing collection into Robe
Ward. (Several files for one pattern are added with the Add form, §6.4.)

- **Entry points:** pick multiple files or a folder (`<input webkitdirectory>`) or drag a folder
  onto the page; and a CLI command `robeward import <path>...` for large imports from the server
  machine.
- **Grouping** (`importer.group_files`, shared with the CLI) works on a **tree** of the imported
  folders (archives are folders, §6.4.3):
  - The roots are each picked folder, dropped folder or folder given to the CLI. Individually
    picked or dropped files are loose files at the root.
  - Every folder below a root is a **node**.
  - Unsupported files and hidden or system files (`.DS_Store`, `._x.pdf`, `Thumbs.db`) are skipped
    and listed.
  - Each node has a mode: one pattern (**Spojit do jednoho střihu**) or split (**Rozdělit**).
    - *One pattern:* the node becomes one row with all supported files below it, at any depth.
      The pattern name is the folder's name.
    - *Split:* each folder inside the node becomes a child node with its own mode, and
      each loose file directly inside becomes its own row (name = filename without extension).
      Splitting is therefore recursive.
  - Roots start as split, so a picked collection folder works without any clicks. A root folder
    has the button too: dropping a single pattern's folder and switching it to *one pattern* makes
    one row named after the folder.
- **Guessed mode** for every other node:
  1. If the node contains only a single folder (and no supported files), look at that folder
     instead.
  2. If what's left contains two or more folders and no supported files of its own, guess
     **split**, and guess each child the same way.
  3. Otherwise guess **one pattern**.

  Examples: `Střihy/Named/Ella/…` and `Named/Kalle/…` → `Named` is split, `Ella` and `Kalle` are
  patterns. `Ella/Ella_navod.pdf` + `Ella/A0/…` → one pattern. `Ella/A0/` + `Ella/A4/` with no
  files directly in `Ella` is guessed as split and needs one click to fix.
- **Rows are derived** from the tree and the node modes; they're not stored as a list. The server
  computes them (`importer`, unit-tested): when a switch changes, the page posts the tree's modes
  and the current edits to `POST /import/proposal` and re-renders the returned rows. The page keeps
  only UI state and the upload queue. Switching a node back to *one pattern* collapses its subtree
  into one row again, so the switch is its own undo. Edits are stored where they survive
  regrouping:
  - per file (kind, import checkbox): kept whichever row the file ends up in;
  - per node (name, tags, cover): kept by the node's path, so a row that disappears and comes back
    has its edits again.

  Manual merges and file split-outs (below) don't fit the tree: switching a node clears those
  inside its subtree, after a warning if there are any.
- **Flow:** grouping needs only the paths, so the review list appears right away. The page sends
  the paths to `POST /import/proposal` and gets the proposed tree and the list of files to upload;
  it then uploads the files one by one via `POST /uploads` in the background while the user reviews.
  Each row shows its upload progress. An archive appears as one pending row until it's uploaded and
  unpacked; then its contents and guessed mode are filled in. Duplicate markers appear once a
  file's hash is known. A row can be committed once all its files are uploaded; commit posts one
  row per `POST /import` request (each saved in its own transaction).
- **Layout:** at first only the drop area. Once files are picked: a side column with the drop area
  (made small) and the defaults; next to it the list of patterns with a toolbar that stays visible
  while scrolling. On narrow screens the side column is above the list. Files can be dropped anywhere
  on the page.
- **Defaults for all rows** (**Štítky pro všechny střihy**): garment types, audiences, fabrics and tags
  that are added to every row (like the CLI options below); each row can still be edited.
- **Review list** (Alpine.js), one compact row per proposed pattern, grouped and indented by the tree:
  - a split folder is a heading with its name and **Spojit do jednoho střihu** (one pattern); not
    offered once a pattern from it is imported;
  - a row shows its cover, the name (editable in place), the number of files and the tags; actions
    **Rozdělit** (split: by subfolders, or into single files), **Vynechat** (exclude) and
    **Importovat**. A status is shown only when there's something to say (uploading, failed,
    imported, left out); imported and excluded rows shrink to one line;
  - the number of files opens the details: garment types, audiences, fabrics and tags, and the file
    list with an **import** checkbox and a kind selector (pre-filled by §6.4.1) per file. Duplicate
    files (by hash) start unticked, with a link to the pattern that has them. A row with no ticked
    files is excluded;
  - **cover:** suggested by §6.4.2 from the ticked files; **Použít jako náhled** / **Zrušit náhled**
    on a file changes it, as in the form (§6.6). The cover is always one of the imported files
    (§5.6): when its file is unticked, the next suggestion takes its place;
  - rows ticked with the checkbox in front are merged with **Sloučit vybrané** (undo: **Zrušit
    sloučení**); **Oddělit** on a file makes it a row of its own (undo: **Vrátit zpět**).

  Sizes aren't edited here; they're filled in later via Edit.
- **Commit** imports the patterns one at a time and shows per-row results; successful rows link to
  the new pattern. A failure in one row does not abort the others. Afterwards a summary shows the
  counts ("18 importováno, 2 selhalo"), a filter shows only failed rows, and **Zkusit znovu vše**
  retries every retryable failure. Leaving the page while uploads are running or rows are
  uncommitted asks for confirmation.
- **Failures.** Each row is saved atomically (§6.4 step 5), so a row is never half-imported:

  | Failure | Handling |
  |---|---|
  | Upload interrupted (network, server restarting) | Retried automatically 3 times with backoff, then **Zkusit znovu** on the file. The browser keeps the `File` objects while the page is open, so nothing is picked again. The row can't be committed until the file is uploaded or unticked. |
  | File rejected (invalid PDF, too large, encrypted archive, undecodable text) | Permanent: the file is marked with the reason and unticked; the rest of the row can be committed. |
  | Upload expired (staging cleaned after a server restart) | The commit response lists the missing uploads; the page re-uploads them and repeats the commit automatically. |
  | Invalid row data (empty name, …) | The incorrect fields are highlighted with the message; the user fixes them and commits the row again. |
  | Server error, or no response to the commit | The row shows the error and **Zkusit znovu**. |

  Retrying a commit is safe: a saved row leaves a marker in each of its staging upload directories
  with the pattern id, and a commit with already-used upload ids returns "already imported as
  pattern X" instead of creating a duplicate. The markers are removed with the staging cleanup.
- **CLI:** applies the same grouping and guessed modes, kind suggestion (§6.4.1) and cover
  suggestion (§6.4.2) without review, imports every supported file, and prints a summary. Options:
  - `--dry-run`: print the tree with each node's mode and the resulting patterns, import nothing;
  - `--single <path>` and `--split <path>` (repeatable): override a node's mode; paths are relative
    to the import root, e.g. `--single Named/Ella`, `--split Střihy.zip`;
    `--single .` imports the whole root folder as one pattern;
  - `--no-cover`;
  - `--allow-duplicates`: import files whose hash already exists (skipped by default, like the
    unticked duplicates in the review list);
  - `--garment-type`, `--audience`, `--fabric` and `--tag` defaults (values matched against tag
    names and slugs; unknown values are created).

  The intended workflow is a dry run, one or two overrides, then the import. Each failed row is
  printed with its error and the exit status is 1 if any row failed. Running the same command again
  retries only the failed rows: the imported ones consist of duplicates and are skipped.

### 6.6 Edit pattern

- Same form as Add, prefilled. Sections: Basics, Garment & audience, Sizes, Materials, Status (made,
  favorite), Notes, Files. Files are in the first column (first on narrow screens), the rest in the
  second.
- **Everything is editable** after creation: every field, tag and size, and for files their kind,
  label and content.
- **Garment type / audience / fabric / tags:** four tag inputs, each limited to its `kind`, with
  autocomplete from the list and an inline "Create “…”" option that adds a new user tag. The fabric
  input is in the Materials section.
- **Sizes** (Alpine): add one or more size systems; for each, choose a from–to range which
  checks every size in between, then untick individual sizes if needed. "Add size system…" also
  allows creating a new custom system with its sizes inline.
- **Materials:** fabric tags, fabric notes (Markdown, same editor as Notes) and hardware (free text).
- **Files:** add files, remove a file, change kind/label. Removing needs no confirmation: the file
  is marked as removed with a **Vrátit** (restore) option until the form is saved; the stored file
  is deleted on save. Each row shows a
  thumbnail of page 1.
- **Cover slot:** the first place of the file list is highlighted and holds the cover (§5.6). It can
  be empty; then it shows the placeholder image. The cover is set by:
  - **dragging** a PDF or image from the list into the slot; the file that was there goes back to the
    list. Dragging the file out of the slot to the list leaves the pattern without a cover. With a
    mouse the whole row can be dragged, with touch its handle (so swiping still scrolls the page);
    near the edge of the window the page scrolls;
  - **dropping a file from the computer** on the slot: it's added to the files and becomes the cover;
  - the **Použít jako náhled** / **Zrušit náhled** button of a row, which does the same without
    dragging (keyboard, screen readers).

  Dragging decides only the cover; the other files have no order of their own (§5.4). The change is
  saved with the form.
- **Nahradit soubor** (replace file), e.g. for a corrected version from the designer: uploads a new
  file in place of an existing one, applied when the form is saved. The file keeps its id, kind and
  label; the old content is discarded (no versioning). The new file must be an accepted type for the
  kind (§5.4); `original_filename`, `sha256`, size and page data are recalculated, the stored file is
  renamed if its extension changes, and its thumbnails are deleted. A duplicate hash warns as on
  upload. The write is atomic, as for stitched PDFs (§9.3).
- **Notes:** an editor like GitLab's comment editor (Milkdown, §3), with two modes, both editable:
  - **Náhled:** the user edits the rendered text as in a word processor; a toolbar
    formats it (bold, italic, strikethrough, heading, bulleted and numbered list, task list, quote,
    link, code, horizontal rule; no images);
  - **Markdown:** a plain textarea with the raw Markdown.

  Switching converts the current content (rich → Markdown serialises, Markdown → rich parses), so
  edits made in either mode are kept. The last used mode is remembered per browser. The form
  submits Markdown.
- Validation is done server-side; on error the form partial is re-rendered with messages.
- `updated_at` is used for optimistic concurrency: if the pattern changed since the form was loaded
  (e.g. edited on the tablet), the save is rejected with a "reload" message.

### 6.7 List management

A **Settings → Lists** page with one tab per list: garment types, audiences, fabrics, tags, sizes.

Tags (garment types, audiences, fabrics, general): for each entry, usage count, **rename**, **color**,
**hide/show**, **delete** (user tags only; confirmation shows how many patterns use it),
**merge into…** (re-points all references, then deletes the source), and **reorder** for display
order.

- Usage counts include patterns in the trash (deleting/merging affects them too).
- Names are unique per list, compared case- and diacritic-insensitively.
- Merging a *built-in* source moves its references and then **hides** it, since built-ins can't be
  deleted.
- Tag renames/merges/deletes re-index only the affected patterns (§5.5); `updated_at` is not changed.
  Renaming or deleting sizes and size systems doesn't change it either.

Sizes: the systems are listed collapsed, one line each (name, counts, the first sizes); a click
expands a system to its sizes, and after an action the edited system stays expanded (`?open=<kind>`
in the redirect). Per system: **rename** (updates every size's
`kind`) and **color for the whole system**. Per size: **rename**, **color**, **hide/show**,
**reorder** within the system, and **delete**. Adding sizes takes a comma-separated list of labels;
a new system is created by adding sizes under a new name. Deleting a size that is in use requires
confirmation and removes it from those patterns. A system disappears when its last size is deleted.

Confirmations are inline expandable panels (`<details>`), so the pages need no JavaScript.

### 6.8 Delete, trash and restore

- **Delete** sets `deleted_at`. The pattern disappears from the library and search; its files stay on disk.
- **Trash page** lists deleted patterns with **Restore** and **Delete permanently**, plus **Empty trash**.
- Permanent deletion deletes the `patterns` row (the rest cascades, §5) and removes the
  `library/<pattern_id>/` directory and the thumbnail cache of its files.
- If `trash_retention_days > 0`, items older than that are purged at startup.
- Deleting from the detail page redirects to the library with a "moved to the trash" message and an
  **Undo** button. Flash messages travel in a short-lived cookie holding only a message key and a
  numeric id; the text is looked up when the next page renders.
- Only patterns in the trash can be purged (`POST /patterns/{id}/purge` returns 404 otherwise).

## 7. Workflows

Typical scenarios, end to end. They show how the features fit together; details are in the
referenced sections.

### 7.1 First start

1. Install and run `robeward serve`; the browser opens the empty library (§2).
2. For the tablet: set `host = "0.0.0.0"` and open `http://<computer>` there (§2, §4.2).
3. The empty library offers **Add pattern** and bulk import.

### 7.2 Moving an existing collection in

1. Drop the collection folder or archive on the import page (§6.5).
2. Check the guessed grouping and fix it with **Rozdělit** and **Spojit do jednoho střihu**;
   set defaults for all rows (e.g. audience "Ženy").
3. Check kinds and covers per row, commit, retry failed rows.
4. For a large collection on the server machine: `robeward import --dry-run`, adjust with
   `--single`/`--split`, then import.
5. Refine in the library with multi-select, e.g. tag a group of patterns at once (§6.1).

### 7.3 Adding a newly bought pattern

1. Drop the designer's ZIP (or the files) on **Add pattern** (§6.4).
2. Check the suggested kinds and cover; fill in name, garment type, audience, fabrics, sizes and
   fabric notes.
3. Save.

### 7.4 Finding something to sew

1. Filter by garment type, audience, fabric and size, or search; search also matches tags,
   hardware, fabric notes and notes (§6.1, §5.5).
2. Bookmark useful searches; the URL holds the search and filters.
3. Mark candidates as favorites.

### 7.5 Printing

- Home printer: open the A4 `pattern` file and print from the browser's viewer (§6.2).
- Copy shop: download the A0 file, or **Stáhnout vše** to take everything on a USB stick (§6.2).

### 7.6 Projecting

1. On the computer connected to the projector, open the pattern (locally or over the LAN) and click
   **Project** on a `pattern` file (§6.2).
2. Calibrate in Pattern Projector. For a tiled A4 file, stitch it and export: replace the original,
   add it as a new file, or just download it (§9).
3. Next time, the stitched file opens ready to project.

### 7.7 Sewing

1. Open the instructions on the tablet with **Zobrazit** (§6.3).
2. Add quick notes on the detail page without opening Edit, e.g. "prodloužit o 3 cm" (§6.2).
3. When finished, mark the pattern as made; photos of the result can be added as `other` images
   (§6.6).

### 7.8 Updating a pattern

- The designer releases a corrected version: **Edit → Nahradit soubor**; kind and label stay, the
  old version is discarded (§6.6).
- Anything entered earlier can be changed in Edit: name, tags, sizes, materials, notes, files and
  cover.

### 7.9 Organising

- Tag, mark or trash many patterns at once with multi-select in the library (§6.1).
- **Settings → Lists**: rename, merge, color, hide and reorder tags and sizes (§6.7).

### 7.10 Cleaning up

1. **Delete** moves a pattern to the trash, with **Undo** (§6.8).
2. Restore or delete permanently from the trash, or empty it.

### 7.11 Maintenance

- Backup: stop the app and copy the data directory (§11).
- After manual changes in the data directory: `robeward check`; if needed
  `robeward thumbs --rebuild` and `robeward reindex` (§11).

## 8. Routes

HTML pages (full page or htmx partial depending on the `HX-Request` header):

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Library grid (query params: `q`, `gt`, `aud`, `fab`, `tag`, `size`, `made`, `fav`, `sort`, `page`). |
| GET | `/patterns/new` | Add form. |
| POST | `/patterns` | Create. |
| GET | `/patterns/{id}` | Detail. |
| GET | `/patterns/{id}/edit` | Edit form. |
| POST | `/patterns/{id}` | Update. |
| POST | `/patterns/{id}/favorite` | Toggle favorite (partial). |
| POST | `/patterns/{id}/notes` | Save notes from the detail page (partial; `updated_at` check). |
| GET | `/patterns/{id}/files.zip` | Download all the pattern's files as a ZIP. |
| POST | `/patterns/bulk` | Apply a multi-select action to `ids` (§6.1). |
| POST | `/patterns/{id}/delete` | Move to trash. |
| POST | `/patterns/{id}/restore` | Restore. |
| POST | `/patterns/{id}/purge` | Delete permanently. |
| GET | `/trash` | Trash list. |
| POST | `/trash/empty` | Empty trash. |
| GET | `/import` | Bulk import page. |
| POST | `/uploads` | Upload files to staging; returns inspected file info (JSON for Alpine, or partial). |
| GET | `/uploads/{staged_id}/thumb.webp` | Thumbnail (page 1) of a staged PDF or image (`?w=` width, clamped). |
| POST | `/import/proposal` | Bulk import: the tree and files to upload for given paths; the rows for given node modes and edits (JSON). |
| POST | `/import` | Commit a bulk import (JSON rows; per-row results). |
| GET | `/files/{id}/preview` | Preview page (PDF, image or text). |
| GET | `/files/{id}/raw` | Stream the file (supports HTTP Range for pdf.js). `?download=1` for attachment. |
| GET | `/files/{id}/pages/{n}.webp` | Page thumbnail (`?w=` width, clamped). PDFs and images; images have only page 1. |
| GET | `/patterns/{id}/cover.webp` | Cover image (§5.6), or the placeholder. |
| GET | `/projector`, `/projector/...` | Static local Pattern Projector build (§9). |
| POST | `/files/{id}/stitched` | Stitched PDF exported from Pattern Projector; `mode` = `replace` or `add` (§9.3). |
| GET | `/static/...` | CSS, JS, images and vendored libraries. |
| GET | `/suggest/{vocab}` | Autocomplete for tag kinds and size systems. |
| POST | `/sizes` | Create a custom size system with its sizes inline from the pattern form (JSON). |
| GET | `/about` | Version, offline statement, third-party licenses. |
| GET | `/settings`, `/settings/lists` | Redirect to the first list. |
| GET | `/settings/lists/{kind}` | Tag management; `kind` is `garment_type`, `audience`, `fabric` or `general`. |
| POST | `/settings/lists/{kind}` | Create a tag. |
| POST | `/settings/lists/{kind}/{id}` | `action` = `rename`, `color`, `hide`, `show`, `up` or `down`. |
| POST | `/settings/lists/{kind}/{id}/merge` | Merge into another tag. |
| POST | `/settings/lists/{kind}/{id}/delete` | Delete a tag. |
| GET | `/settings/sizes` | Size systems and their sizes. |
| POST | `/settings/sizes` | Add sizes (`kind` + comma-separated labels); a new `kind` creates a system. |
| POST | `/settings/sizes/system` | For the system given by `kind`: `action` = `rename` or `color`. |
| POST | `/settings/sizes/{id}` | `action` = `rename`, `color`, `hide`, `show`, `up` or `down`. |
| POST | `/settings/sizes/{id}/delete` | Delete a size. |

Mutating requests are POST-only. Because there is no authentication, the server checks the
`Origin`/`Host` headers on POST to block cross-site requests from other websites the user visits
(CSRF/DNS-rebinding protection), and only accepts `Host` values matching configured or local addresses.

## 9. Pattern Projector integration

[Pattern Projector](https://www.patternprojector.com) is an open-source web app
(github.com/Pattern-Projector/pattern-projector, MIT license) that displays a PDF calibrated to a
projector. It can also **stitch** a multipage PDF (e.g. a tiled A4 pattern) into one large sheet and
export the result as a PDF. Robe Ward bundles a patched local build so projection works with no
internet access and stitched PDFs flow back into the library.

### 9.1 Build

- `scripts/build_projector.py` checks out a pinned upstream commit, applies the patches from
  `projector/patches/` and builds a static export into `robeward/static/projector/` (or
  `projector_dir`). The build output is not in the repository. Node.js is needed only to run the
  build, never at runtime.
- Upstream's main branch is frozen (the author is working on a rewrite), so the patches target a
  stable codebase but get no upstream fixes.
- The About page lists Pattern Projector and its license.

### 9.2 Patches

1. **Czech only.** The locale is fixed to `cs` (upstream ships a Czech translation). The language
   switcher and the locale middleware are removed and only the Czech messages are bundled. Text
   added by the patches is written in Czech directly, without translation entries.
2. **Static hosting under `/projector`.** Static export with base path `/projector`; Robe Ward serves
   it as static files.
3. **Loading from Robe Ward.** `/projector/cs/calibrate?file=<file_id>` fetches
   `/files/<file_id>/raw` from the same origin and opens it as if it had been picked with "Open
   File". The parameter is a numeric file id, not a URL, so the page can't be made to fetch
   anything else.
4. **Exporting back to Robe Ward.** When the file came from Robe Ward, the export of a stitched PDF
   offers three choices:
   - **Nahradit původní** (default): replaces the original file in Robe Ward;
   - **Přidat jako nový soubor**: adds the stitched PDF to the same pattern as a new file;
   - **Jen stáhnout**: downloads it, as upstream does.

   The first two send the PDF to `POST /files/<file_id>/stitched` and show the result. Files opened
   with "Open File" keep upstream's download-only export.
5. **Zero egress.** Anything that would contact the internet (analytics, remote fonts, update
   checks) is removed; the no-egress checks (§12) cover the bundled build.

### 9.3 Saving a stitched PDF

`POST /files/{id}/stitched` takes the PDF (multipart) and `mode`:

- The upload is validated like any other (`%PDF-`, opens in `pypdfium2`, `max_upload_mb`) and is
  subject to the usual `Origin`/`Host` checks. Files of a pattern in the trash are rejected (404).
- **`replace`:** the new content is written to the file's `stored_path` atomically (temp file,
  `fsync`, rename) under the same file id, so kind and label are kept. `sha256`,
  `size_bytes`, `page_count` and the page dimensions are recalculated; the file's thumbnail cache is
  deleted. The original content is gone.
- **`add`:** a new `pattern` file is added to the same pattern, with the label "Sešito" and the
  original filename with a "-sesito" suffix.
- Both modes update the pattern's `updated_at`, so an Edit form opened earlier reports a conflict
  instead of overwriting the file list.

## 10. Privacy & security

- No outbound network requests at runtime. All JS/CSS/fonts are vendored. Links in notes are
  rendered as plain links with `rel="noreferrer noopener"`; following them is the user's explicit
  action.
- A test asserts that rendered pages contain no external `src`/`href` resources (other than links
  in user notes), and the dependency list contains no telemetry.
- Uploaded files: PDFs (magic bytes `%PDF-` plus successful `pypdfium2` open), JPEG/PNG/WebP images
  (successfully decoded by Pillow), text files (§5.4) and archives (§6.4.3). Max size configurable
  (default 500 MB).
- Archives: entry names are only used to derive a sanitized base filename, never as paths, so
  entries like `../x` or absolute paths can't escape the staging area. Symlinks, hard links and
  device entries are skipped. The unpacked size is checked while unpacking, so an archive that
  expands far beyond its size (a "zip bomb") is stopped at the limit.
- Covers and thumbnails are always re-encoded by Pillow. Files are served with their content type (text as
  `text/plain` with the detected charset) and `X-Content-Type-Options: nosniff`.
- All stored paths are generated by the app; user-supplied filenames are sanitized and never used to
  build paths outside `library/`.
- Markdown (notes, fabric notes and `.md` files) is rendered with HTML escaped; templates autoescape.
- Content-Security-Policy: `default-src 'self'`; use the CSP-compatible build of Alpine to avoid
  `'unsafe-eval'`.

## 11. Operational concerns

- **Backups:** not a v1 feature. The README documents that stopping the app and copying `<data_dir>`
  is a complete backup, or using `sqlite3 .backup` for the DB while running (WAL mode).
- **Integrity check:** `robeward check` reports DB rows whose files are missing, files in `library/`
  with no DB row, and thumbnail cache directories of deleted files. `--fix` deletes the rows of
  missing files and removes orphaned files and directories (only inside the data directory; symlinks
  are removed, never followed). It is non-interactive, prints every action, and should be run while
  the server is stopped. Exit status 1 = problems found.
- **Thumbnails:** rendered lazily, cached; `robeward thumbs` prints the cache size and
  `robeward thumbs --rebuild` clears the cache and renders the thumbnails the UI uses (every page at
  160 and 320 px for the preview strip, covers at 320 and 640 px for the library cards and the detail page).
- **Search index:** `robeward reindex` rebuilds the FTS table.
- **Logging:** to stdout and a rotating file in `<data_dir>/logs/`. Log messages are in English.
- **Windows:** paths via `pathlib`; avoid filenames illegal on Windows; long-path safe names (truncate
  sanitized filenames to 80 characters).

## 12. Testing

- Unit tests: grouping (tree, guessed modes, overrides), kind and cover suggestion, archive
  unpacking (nesting, limits, unsafe entry names, CP852 names), filename sanitization, FTS queries,
  migrations, size-range expansion, paper-size naming, the cover rules (§5.6), text decoding.
- Integration tests with FastAPI's `TestClient` against a temp data dir: add/edit/delete/restore/
  purge, bulk import (including retried and repeated commits), duplicate detection, range requests,
  concurrency conflict on edit and on quick notes, tag merge/delete with references, size
  rename/delete, saving a stitched PDF (replace and add), replacing a file, one cover per pattern,
  preview of each file type, multi-select actions, ZIP download.
- Fixture files generated in tests (PDFs: A4, Letter, A0, multi-page; JPEG/PNG/WebP images; UTF-8
  and Windows-1250 text).
- No-egress test: rendered pages contain no external resources; optionally run the test suite with
  sockets to non-loopback addresses blocked.
- **End-to-end tests** are run by an agent driving a real browser against a dev server with
  generated fixture data. The scenarios are written in `docs/E2E.md`, complete enough to follow
  without guessing: each lists its preconditions and fixture data, numbered steps naming the exact
  UI elements (Czech labels) and the expected result after each step. They cover the workflows in
  §7, including the bulk-import review list, the editors and the Pattern Projector hand-off.

## 13. Milestones

1. **Skeleton:** config, DB + migrations + seeds, storage, `serve`, base layout with vendored
   htmx/Alpine.
2. **Core CRUD:** add (single), detail, edit with garment types/audiences/tags and colors, files
   with kinds, replacing files, open/download, ZIP download, quick notes.
3. **Sizes:** size systems, size picker, size summary on cards.
4. **Library:** grid, covers, search (FTS), filters including size, sort, favorites, multi-select.
5. **Preview:** thumbnails, pdf.js viewer, image and text preview.
6. **List management** and **trash**.
7. **Bulk import:** UI review list and CLI.
8. **Pattern Projector:** build script with the patches, local hosting, hand-off, saving stitched
   PDFs back, offline audit.
9. **Polish:** tablet layout, `check`/`thumbs`/`reindex` commands, no-egress, README.

## 14. Open items (TODO)

- **Layout of the app:** the library, pattern detail, Add/Edit form and bulk import are done (§3.1, §6.1,
  §6.2, §6.5, §6.6); settings, trash and preview still have the wireframe layout.
- **End-to-end scenarios:** write `docs/E2E.md` (§12) once the layout is settled, since the steps
  name concrete UI elements.
- **Bulk tag picker in the library:** the multi-select action bar has a **Štítky…** panel listing
  every tag of every kind as checkboxes, used to add or remove tags on the selected patterns
  (§6.1). Decide how it should work (e.g. search, creating a new tag, one kind at a time).
