"""Configuration loading (config.toml) and derived paths."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

import platformdirs

APP_NAME = "robeward"


def default_config_path() -> Path:
    env = os.environ.get("ROBEWARD_CONFIG")
    if env:
        return Path(env)
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False)) / "config.toml"


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8765
    data_dir: str = ""
    open_browser: bool = True
    trash_retention_days: int = 0
    language: str = "auto"
    currency: str = "EUR"
    projector_port: int = 0
    # Directory of the Pattern Projector build (empty = robeward/static/projector,
    # where scripts/build_projector.py puts it).
    projector_dir: str = ""
    max_upload_mb: int = 500
    # Extra hostnames accepted in the Host header (besides localhost, IP literals
    # and this machine's hostname).
    allowed_hosts: list[str] = field(default_factory=list)
    # Enables the en_XA pseudo-locale (for testing translations and layout).
    pseudo_locale: bool = False

    @property
    def data_path(self) -> Path:
        env = os.environ.get("ROBEWARD_DATA_DIR")
        if env:
            return Path(env)
        if self.data_dir:
            return Path(self.data_dir).expanduser()
        return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))

    @property
    def db_path(self) -> Path:
        return self.data_path / "robeward.sqlite3"

    @property
    def library_path(self) -> Path:
        return self.data_path / "library"

    @property
    def staging_path(self) -> Path:
        return self.data_path / "staging"

    @property
    def cache_path(self) -> Path:
        return self.data_path / "cache"

    @property
    def logs_path(self) -> Path:
        return self.data_path / "logs"

    def ensure_dirs(self) -> None:
        for p in (self.data_path, self.library_path, self.staging_path, self.cache_path,
                  self.logs_path):
            p.mkdir(parents=True, exist_ok=True)


def load_config(path: Path | None = None) -> Config:
    path = path or default_config_path()
    if not path.exists():
        return Config()
    with path.open("rb") as f:
        raw = tomllib.load(f)
    known = {f.name for f in fields(Config)}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"Unknown config keys in {path}: {', '.join(sorted(unknown))}")
    return Config(**raw)
