# Robe Ward

Robe Ward is a personal, local-first library for sewing patterns. It keeps your pattern PDFs in a
managed folder, stores their metadata (designer, garment types, sizes, size charts, fabric needs,
notes…) in SQLite, and serves a small web UI for browsing, searching, previewing, editing and
projecting patterns. It runs on your own computer and can also be used from a tablet or phone on
your home network.

- Thumbnail grid with full-text search and filters (garment type, audience, tags, size, difficulty,
  and "fits my measurements" based on each pattern's size chart).
- PDF preview with page thumbnails (pdf.js), and one-click access to a locally hosted copy of
  [Pattern Projector](https://github.com/Pattern-Projector/pattern-projector).
- Add patterns one by one, or import whole folders in bulk (web UI or command line).
- Trash with restore; user-editable vocabularies (garment types, audiences, tags, size systems,
  measurement types).
- **Zero network egress:** the app never contacts the internet — no CDNs, web fonts, analytics or
  update checks. All scripts and styles are served locally.
- SI units throughout; translatable (English in v1).

The design is described in [SPEC.md](SPEC.md).

## Requirements

- Python **3.14** or newer, on Linux or Windows (macOS should work but isn't tested).
- Any modern browser (Firefox, Chrome, Safari, including on tablets).

## Install

```sh
git clone <this repository> robe-ward
cd robe-ward
python3.14 -m venv .venv
.venv/bin/pip install -e .          # Windows: .venv\Scripts\pip install -e .
```

The project doesn't require uv, but works with it.

## Running

```sh
.venv/bin/robeward serve             # Windows: .venv\Scripts\robeward serve
```

This starts the server on <http://127.0.0.1:8765/> and opens it in your browser.

| Flag | Meaning |
|---|---|
| `--host HOST` | Address to bind to (overrides `host` in the config). |
| `--port PORT` | Port (overrides `port`). |
| `--no-browser` | Don't open a browser window. |
| `--config FILE` | Use this config file (global option: `robeward --config FILE serve`). |
| `-v` / `--verbose` | Debug logging (global option). |

### Configuration

Robe Ward reads an optional TOML file. Its default location:

| OS | Config file |
|---|---|
| Linux | `~/.config/robeward/config.toml` (or `$XDG_CONFIG_HOME/robeward/config.toml`) |
| Windows | `%LOCALAPPDATA%\robeward\config.toml` |
| macOS | `~/Library/Application Support/robeward/config.toml` |

The environment variable `ROBEWARD_CONFIG` or the `--config` option point to another file.
All keys are optional; unknown keys are an error. Defaults:

```toml
host = "127.0.0.1"         # "0.0.0.0" = reachable from other devices on the network
port = 8765
data_dir = ""              # empty = platform default (see "Data directory" below)
open_browser = true        # open the UI on `robeward serve`
trash_retention_days = 0   # purge trashed patterns older than this at startup; 0 = never
language = "auto"          # "auto" = from the browser's Accept-Language; or e.g. "en"
currency = "EUR"           # default currency for new patterns (ISO 4217)
projector_dir = ""         # Pattern Projector build; empty = robeward/static/projector
max_upload_mb = 500        # largest accepted PDF upload
allowed_hosts = []         # extra host names accepted in requests (see LAN access)
pseudo_locale = false      # offer the en_XA pseudo-locale (for testing translations)
```

The environment variable `ROBEWARD_DATA_DIR` overrides `data_dir`.

### LAN access (tablets, phones)

To use Robe Ward from other devices, bind to all interfaces:

```toml
host = "0.0.0.0"
```

and open `http://<your computer's IP or name>:8765/` on the tablet. Requests addressed to
localhost, IP addresses and this computer's host name are accepted; if you reach it under
another name (e.g. a `.local` or router DNS name), add that name to `allowed_hosts`.

> **Warning: there is no authentication.** Anyone who can reach the port can view, change and
> delete your library. Only enable LAN access on a network you trust (your home network), never on
> public Wi-Fi, and don't forward the port to the internet.

On **Windows**, the first `serve` with `host = "0.0.0.0"` triggers a Windows Defender Firewall
prompt; allow access on *private* networks only. If you dismissed it, allow Python in
*Windows Security → Firewall & network protection → Allow an app through firewall*.

Pattern Projector keeps its calibration in the browser's storage for the exact address
(host + port), so keep using the same address on each device.

## Data directory and backups

Default location: `~/.local/share/robeward` on Linux, `%LOCALAPPDATA%\robeward` on Windows,
`~/Library/Application Support/robeward` on macOS. Its layout:

```
robeward.sqlite3            # the database (WAL mode: also -wal/-shm files while running)
library/<pattern id>/files/ # your PDFs, copied in on import (originals are never touched)
library/<pattern id>/cover/ # uploaded cover image, if any
staging/                    # uploads not yet saved; cleaned up after 24 h
cache/thumbs/               # page thumbnails; safe to delete (`robeward thumbs --rebuild`)
logs/                       # rotating log files
```

Backups aren't built in. Either:

- **stop the server** and copy the whole data directory (that's a complete backup), or
- while it runs, back up the database with SQLite's online backup and copy `library/`:

  ```sh
  sqlite3 ~/.local/share/robeward/robeward.sqlite3 ".backup '/path/to/backup/robeward.sqlite3'"
  cp -a ~/.local/share/robeward/library /path/to/backup/
  ```

  (Don't copy `robeward.sqlite3` alone while the server runs: with WAL, recent changes live in the
  `-wal` file.)

To restore, put the files back into the data directory while the server is stopped.

## Command-line reference

All commands accept the global options `--config FILE` and `-v`.

| Command | What it does |
|---|---|
| `robeward serve [--host H] [--port P] [--no-browser]` | Run the web app. |
| `robeward import PATH... [--dry-run] [--designer X] [--garment-type X] [--audience X] [--tag X]` | Import PDFs and folders as patterns: files directly in a given folder become one pattern each, files below a subfolder become one pattern named after it. Files are copied; duplicates are skipped. The tag options are repeatable and create unknown entries. |
| `robeward check [--fix]` | Integrity check: database rows whose files are missing, files or folders in `library/` without a database row, size-chart rows for sizes a pattern no longer has, uploaded covers missing on disk, stale thumbnail folders. `--fix` repairs them (removes orphaned files/rows, only inside the data directory) and prints what it did. Run `--fix` with the server stopped. |
| `robeward thumbs [--rebuild]` | Show the size of the thumbnail cache; `--rebuild` clears it and renders all page thumbnails and covers again. |
| `robeward reindex` | Rebuild the full-text search index. |
| `robeward i18n extract\|init\|update\|check [--locale L]` | Translation catalog workflow (see below). |

## Pattern Projector (experimental)

"Project" opens a local copy of Pattern Projector so projection works without internet access.
The build isn't part of the repository; create it once with:

```sh
.venv/bin/python scripts/build_projector.py
```

It needs **git**, **Node.js 18 or newer** and internet access (GitHub, the npm registry, and Google
Fonts for the font, which is then served locally). It clones a pinned upstream tag, patches it into
a static export served under `/projector/`, removes analytics and external embeds, audits the
output for external URLs, and copies the result to `robeward/static/projector/`. Options:
`--tag`, `--output DIR` (then set `projector_dir`), `--keep-temp`, `--repo URL`, `--allow-host`.

> **Experimental:** this script has not yet been run against the real upstream release; the source
> patches may need adjusting. Until a build exists, "Project" shows how to create it, and Download /
> Copy path still work.

Pattern Projector can't receive a file from another page, so after it opens you load the pattern
with its own file picker (the dialog in Robe Ward offers Download and Copy path).

## Adding a translation

Translations are gettext catalogs in `robeward/locales/<locale>/LC_MESSAGES/messages.po`. A new
language needs only a catalog — no code changes.

```sh
.venv/bin/pip install -e ".[dev]"
.venv/bin/robeward i18n update             # refresh messages.pot (and existing catalogs)
.venv/bin/robeward i18n init --locale cs   # create robeward/locales/cs/LC_MESSAGES/messages.po
# translate the .po file with any PO editor (Poedit, Lokalize, a text editor…)
.venv/bin/robeward i18n check              # report missing or broken translations
```

Catalogs are read directly at startup (no compile step); restart the server to see changes. The
built-in vocabulary (garment types, audiences, size systems, measurement types, file roles) is
translated through the same catalog. Once there is more than one language, a switcher appears in
the footer; with `language = "auto"` each browser gets its preferred language.

## Development

```sh
.venv/bin/pip install -e ".[dev]"
ROBEWARD_DATA_DIR=$PWD/dev-data .venv/bin/robeward serve --no-browser
.venv/bin/pytest -q                        # tests
.venv/bin/ruff check robeward tests        # lint (must be clean)
```

- After changing user-visible strings run `.venv/bin/robeward i18n update` and commit the updated
  catalogs (a test fails otherwise).
- Set `pseudo_locale = true` in a dev config to get an `en_XA` language ("[Ŕòƀè Ŵàŕđ !!]") in the
  footer switcher: untranslated strings stand out and longer texts reveal layout problems. The test
  suite also renders the main pages in this locale, lints templates for literal text, and checks
  that pages reference no external resources.
- Conventions (zero egress, CSP-compatible Alpine components, routes, migrations) are in
  [CLAUDE.md](CLAUDE.md); the design is in [SPEC.md](SPEC.md).

## License and third-party software

Robe Ward is released under the MIT License. It bundles:

| Component | Version | License | Location |
|---|---|---|---|
| [htmx](https://htmx.org) | 2.0.11 | BSD Zero Clause License | `robeward/static/vendor/htmx.min.js` |
| [Alpine.js](https://alpinejs.dev) (CSP build) | 3.17.4 | MIT License | `robeward/static/vendor/alpine-csp.min.js` |
| [PDF.js](https://mozilla.github.io/pdf.js/) (Mozilla Foundation) | 6.4.299 | Apache License 2.0 | `robeward/static/vendor/pdfjs/` (with `LICENSE`) |
| [Pattern Projector](https://github.com/Pattern-Projector/pattern-projector) (Courtney Pattison and contributors) | built locally, see above | MIT License | `robeward/static/projector/` (with upstream `LICENSE`) |

Server-side dependencies (FastAPI, Uvicorn, Jinja, Babel, pypdfium2/PDFium, Pillow, platformdirs,
markdown-it-py) are installed by pip under their own open-source licenses. The About page in the app
lists the bundled components as well.
