# Robe Ward

A personal, offline library for sewing patterns: PDFs, instructions and covers in one place,
browsable from the computer or a tablet on the home network. The user interface is in Czech.
The design spec is [`docs/SPEC.md`](docs/SPEC.md).

> **Status:** wireframe. The backend works; the UI is deliberately plain so that layout and
> workflows can be reviewed before the visual design. Pattern Projector integration is not built yet.

## Install and run

Requires Python 3.14 or newer (developed on 3.15).

```sh
python3.15 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/robeward serve            # opens http://localhost/
```

The default port is 80. On Linux, a normal user may not open ports below 1024: use
`serve --port 8765` (then open http://localhost:8765/) or set `port = 8765` in `config.toml`.

Data lives in the platform data directory (e.g. `~/.local/share/robeward`); override it with
`ROBEWARD_DATA_DIR` or `data_dir` in `config.toml` (see `docs/SPEC.md` §4.2).

### Trying it out with demo data

```sh
ROBEWARD_DATA_DIR=$PWD/dev-data .venv/bin/python scripts/demo_data.py --import-tree dev-data/import-demo
ROBEWARD_DATA_DIR=$PWD/dev-data .venv/bin/robeward serve --no-browser --port 8765
```

This creates 16 demo patterns (generated PDFs, covers, tags, sizes; one in the trash) and a
folder tree in `dev-data/import-demo/` for trying the bulk import. Use `--reset` to start over.

## Network access and safety

By default the server listens only on `127.0.0.1`. To use it from a tablet, set
`host = "0.0.0.0"` in `config.toml`. **There is no login: anyone on your network can then open,
change and delete your patterns.** Only do this on a home network you trust. On Windows, the
firewall will ask whether to allow access the first time.

The app never connects to the internet: all scripts, styles and fonts are bundled.

## Maintenance commands

```sh
robeward check [--fix]     # find (and fix) files and database rows that don't match
robeward thumbs [--rebuild]
robeward reindex           # rebuild the search index
robeward import <folder>   # bulk import from the command line (see --help)
```

Backup: stop the app and copy the data directory.

## Development

```sh
.venv/bin/pytest -q
.venv/bin/ruff check robeward tests scripts
```

Working notes for contributors are in [`CLAUDE.md`](CLAUDE.md). The rich-text editor bundle is
rebuilt with `python scripts/build_editor.py` (needs Node.js; the output is committed).
