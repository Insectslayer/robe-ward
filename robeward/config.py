"""Loading ``config.toml`` and deriving the data paths."""

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

import platformdirs

APP_NAME = "robeward"


class ConfigError(Exception):
    pass


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8765
    data_dir: str = ""
    open_browser: bool = True
    trash_retention_days: int = 0
    projector_dir: str = ""
    max_upload_mb: int = 500
    allowed_hosts: list[str] = field(default_factory=list)

    # --- derived paths -------------------------------------------------------------------------

    @property
    def data_path(self) -> Path:
        if self.data_dir:
            return Path(self.data_dir).expanduser()
        return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))

    @property
    def db_path(self) -> Path:
        return self.data_path / "robeward.sqlite3"

    @property
    def library_dir(self) -> Path:
        return self.data_path / "library"

    @property
    def staging_dir(self) -> Path:
        return self.data_path / "staging"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_path / "cache" / "thumbs"

    @property
    def logs_dir(self) -> Path:
        return self.data_path / "logs"

    @property
    def projector_path(self) -> Path:
        if self.projector_dir:
            return Path(self.projector_dir).expanduser()
        return Path(__file__).parent / "static" / "projector"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def ensure_dirs(self) -> None:
        for path in (self.library_dir, self.staging_dir, self.thumbs_dir, self.logs_dir):
            path.mkdir(parents=True, exist_ok=True)


def default_config_path() -> Path:
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False)) / "config.toml"


def load_config(path: str | Path | None = None) -> Config:
    """Load the config from ``path``, ``$ROBEWARD_CONFIG`` or the platform default."""
    if path is None:
        env = os.environ.get("ROBEWARD_CONFIG")
        path = Path(env) if env else default_config_path()
    path = Path(path)
    values: dict = {}
    if path.exists():
        try:
            values = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path}: {exc}") from exc
    known = {f.name: f for f in fields(Config)}
    unknown = sorted(set(values) - set(known))
    if unknown:
        raise ConfigError(f"{path}: unknown config keys: {', '.join(unknown)}")
    config = Config(**values)
    _validate(config, path)
    data_env = os.environ.get("ROBEWARD_DATA_DIR")
    if data_env:
        config.data_dir = data_env
    return config


def _validate(config: Config, path: Path) -> None:
    checks = {
        "host": isinstance(config.host, str),
        "port": isinstance(config.port, int) and 0 < config.port < 65536,
        "data_dir": isinstance(config.data_dir, str),
        "open_browser": isinstance(config.open_browser, bool),
        "trash_retention_days": isinstance(config.trash_retention_days, int)
        and config.trash_retention_days >= 0,
        "projector_dir": isinstance(config.projector_dir, str),
        "max_upload_mb": isinstance(config.max_upload_mb, int) and config.max_upload_mb > 0,
        "allowed_hosts": isinstance(config.allowed_hosts, list)
        and all(isinstance(h, str) for h in config.allowed_hosts),
    }
    bad = [key for key, ok in checks.items() if not ok]
    if bad:
        raise ConfigError(f"{path}: invalid value for {', '.join(bad)}")
