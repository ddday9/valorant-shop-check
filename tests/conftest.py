import pytest
from fastapi.testclient import TestClient

import main
from tests.helpers import TOKEN


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE", tmp_path / "test.db")
    monkeypatch.setattr(main, "TOKEN", TOKEN)
    monkeypatch.setattr(main, "DOMAIN", "example.com")
    monkeypatch.setattr(main, "links", None)
    with TestClient(main.app) as c:
        yield c
