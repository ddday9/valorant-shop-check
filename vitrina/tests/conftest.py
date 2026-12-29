import pytest
from cryptography.fernet import Fernet

from app.catalog import Catalog
from app.crypto import SecretBox
from app.db import open_db
from app.riot.auth import RiotAuth
from app.riot.client import RiotClient
from app.service import StoreService
from scripts.fake_riot import FakeRiot


@pytest.fixture
def riot():
    return FakeRiot()


@pytest.fixture
async def make_service(tmp_path, riot):
    engine, sessions = await open_db(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    http = riot.client()

    def make(mode="code", dpop=True, cooldown_s=0):
        catalog = Catalog(http, tmp_path / "catalog.json")
        service = StoreService(
            sessions,
            SecretBox(Fernet.generate_key().decode()),
            RiotAuth(http, mode=mode, dpop=dpop),
            RiotClient(http, catalog.client_version),
            catalog,
            cooldown_s,
        )
        service.sessions = sessions
        return service

    yield make
    await http.aclose()
    await engine.dispose()


@pytest.fixture
def service(make_service):
    return make_service()
