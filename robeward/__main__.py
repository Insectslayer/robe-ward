"""Command-line interface: ``robeward serve | import | check | thumbs | reindex``."""

import argparse
import logging
import logging.handlers
import sys
import threading
import webbrowser

from robeward import __version__
from robeward.config import Config, ConfigError, load_config

# Subcommands provided by other modules register themselves here:
# name -> (help, add_arguments(parser), run(config, args) -> exit code)
COMMANDS: dict[str, tuple[str, object, object]] = {}


def command(name: str, help: str):  # noqa: A002
    """Decorator registering ``run(config, args)``; ``run.add_arguments(parser)`` is optional."""

    def wrap(run):
        COMMANDS[name] = (help, getattr(run, "add_arguments", None), run)
        return run

    return wrap


def setup_logging(config: Config, verbose: bool = False) -> None:
    config.logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    rotating = logging.handlers.RotatingFileHandler(
        config.logs_dir / "robeward.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    rotating.setFormatter(fmt)
    root.handlers[:] = [stream, rotating]


def serve(config: Config, args: argparse.Namespace) -> int:
    import uvicorn

    from robeward.web.app import create_app

    if args.host:
        config.host = args.host
    if args.port:
        config.port = args.port
    setup_logging(config, args.verbose)
    app = create_app(config)
    url_host = "localhost" if config.host in ("127.0.0.1", "0.0.0.0", "::") else config.host
    url_port = "" if config.port == 80 else f":{config.port}"
    url = f"http://{url_host}{url_port}/"
    logging.getLogger(__name__).info("Robe Ward %s at %s (data: %s)", __version__, url,
                                     config.data_path)
    if config.open_browser and not args.no_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    uvicorn.run(app, host=config.host, port=config.port, log_config=None)
    return 0


def _load_plugins() -> None:
    # Importing these modules registers their commands (if they exist yet).
    import importlib

    for module in ("robeward.cli_import", "robeward.cli_maintenance"):
        try:
            importlib.import_module(module)
        except ModuleNotFoundError as exc:
            if exc.name != module:
                raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="robeward", description="Knihovna střihů Robe Ward.")
    parser.add_argument("--version", action="version", version=f"robeward {__version__}")
    parser.add_argument("--config", help="cesta ke config.toml")
    parser.add_argument("-v", "--verbose", action="store_true", help="podrobnější výpis")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="spustit webové rozhraní")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--no-browser", action="store_true", help="neotevírat prohlížeč")
    p.set_defaults(run=serve)

    for name, (help_text, add_arguments, run) in COMMANDS.items():
        p = sub.add_parser(name, help=help_text)
        if add_arguments:
            add_arguments(p)
        p.set_defaults(run=run)
    return parser


def main(argv: list[str] | None = None) -> int:
    _load_plugins()
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Chyba konfigurace: {exc}", file=sys.stderr)
        return 2
    return int(args.run(config, args) or 0)


if __name__ == "__main__":
    sys.exit(main())
