import pytest
from fastapi.testclient import TestClient

from robeward import db
from robeward.config import Config
from robeward.web.app import create_app


@pytest.fixture
def config(tmp_path) -> Config:
    cfg = Config(data_dir=str(tmp_path / "data"), open_browser=False)
    cfg.ensure_dirs()
    return cfg


@pytest.fixture
def conn(config):
    connection = db.open_database(config.db_path)
    yield connection
    connection.close()


@pytest.fixture
def app(config):
    return create_app(config)


@pytest.fixture
def client(app):
    with TestClient(app, base_url="http://localhost") as test_client:
        yield test_client
