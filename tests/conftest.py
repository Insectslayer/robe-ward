"""Shared fixtures: an isolated data directory, config, DB connection and test client."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from robeward import i18n
from robeward.config import Config
from robeward.db import init_db


@pytest.fixture
def config(tmp_path, monkeypatch) -> Config:
    monkeypatch.delenv("ROBEWARD_DATA_DIR", raising=False)
    cfg = Config(data_dir=str(tmp_path / "data"), open_browser=False,
                 allowed_hosts=["testserver"])
    cfg.ensure_dirs()
    return cfg


@pytest.fixture
def conn(config):
    c = init_db(config.db_path)
    yield c
    c.close()


@pytest.fixture
def app(config):
    from robeward.web.app import create_app

    return create_app(config)


@pytest.fixture
def client(app):
    with TestClient(app, base_url="http://testserver") as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_i18n():
    yield
    i18n.enable_pseudo_locale(False)
    i18n.reload_catalogs()
