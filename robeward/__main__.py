"""Command-line interface: `robeward <command>`."""

from __future__ import annotations

import argparse
import contextlib
import logging
import logging.handlers
import sys
import threading
import webbrowser
from pathlib import Path

from robeward.config import Config, default_config_path, load_config

log = logging.getLogger("robeward")

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCALES_DIR = Path(__file__).resolve().parent / "locales"
POT_FILE = LOCALES_DIR / "messages.pot"
EXTRACT_KEYWORDS = ["-k", "N_", "-k", "NP_:1c,2", "-k", "NN_:1,2"]


def setup_logging(config: Config, verbose: bool = False) -> None:
    config.logs_path.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    filehandler = logging.handlers.RotatingFileHandler(
        config.logs_path / "robeward.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    filehandler.setFormatter(fmt)
    root.handlers[:] = [stream, filehandler]


# --- serve -------------------------------------------------------------------------------

def cmd_serve(config: Config, args: argparse.Namespace) -> int:
    import uvicorn

    from robeward.web.app import create_app

    if args.host:
        config.host = args.host
    if args.port:
        config.port = args.port
    app = create_app(config)
    browse_host = "127.0.0.1" if config.host in ("0.0.0.0", "::") else config.host
    url = f"http://{browse_host}:{config.port}/"
    log.info("Robe Ward data directory: %s", config.data_path)
    log.info("Serving on %s (bound to %s)", url, config.host)
    if config.open_browser and not args.no_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    uvicorn.run(app, host=config.host, port=config.port, log_config=None)
    return 0


# --- i18n (developer workflow) -------------------------------------------------------------

def _pybabel(*argv: str) -> int:
    from babel.messages.frontend import CommandLineInterface

    try:
        CommandLineInterface().run(["pybabel", "-q", *argv])
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _extract(output: Path) -> int:
    # Run from the repo root with a relative input path so source locations in the
    # catalog are repo-relative (robeward/…).
    with contextlib.chdir(REPO_ROOT):
        return _pybabel("extract", "-F", "babel.cfg", *EXTRACT_KEYWORDS,
                        "--sort-by-file", "--no-wrap", "--project", "Robe Ward",
                        "-o", str(output.resolve()), "robeward")


def cmd_i18n(config: Config, args: argparse.Namespace) -> int:
    if args.action == "extract":
        return _extract(POT_FILE)
    if args.action == "init":
        if not args.locale:
            print("init requires --locale", file=sys.stderr)
            return 2
        return _pybabel("init", "-i", str(POT_FILE), "-d", str(LOCALES_DIR), "-l", args.locale,
                        "--no-wrap")
    if args.action == "update":
        rc = _extract(POT_FILE)
        return rc or _pybabel("update", "-i", str(POT_FILE), "-d", str(LOCALES_DIR),
                              "--no-wrap", "--ignore-obsolete")
    if args.action == "check":
        from robeward.i18n_check import check_catalogs

        problems = check_catalogs()
        for p in problems:
            print(p)
        return 1 if problems else 0
    return 2


# --- main ------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="robeward", description="Robe Ward pattern library")
    parser.add_argument("--config", type=Path, help=f"config file (default: "
                                                    f"{default_config_path()})")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="run the web app")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--no-browser", action="store_true", help="don't open a browser")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("i18n", help="translation catalog workflow (developers)")
    p.add_argument("action", choices=["extract", "init", "update", "check"])
    p.add_argument("--locale")
    p.set_defaults(func=cmd_i18n)

    from robeward import cli_extra

    cli_extra.register(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = load_config(args.config)
    setup_logging(config, args.verbose)
    return args.func(config, args) or 0


if __name__ == "__main__":
    sys.exit(main())
