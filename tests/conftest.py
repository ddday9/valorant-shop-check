import httpx
import pytest
from cryptography.fernet import Fernet

from app.catalog import Catalog
from app.config import Settings, get_settings
from app.crypto import SecretBox
from app.db import open_db
from app.images import Images
from app.mobile_login import MobileLogins
from app.riot.auth import RiotAuth
from app.riot.client import RiotClient
from app.service import StoreService
from app.web import create_app
from scripts.fake_riot import FakeRiot

TOKEN = "123456:TEST"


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
        service.mobile = MobileLogins(service._auth, service, poll_s=0.01, wait_s=0.4)
        return service

    yield make
    await http.aclose()
    await engine.dispose()


@pytest.fixture
def service(make_service):
    return make_service()


@pytest.fixture
async def web(service, riot, tmp_path):
    app = create_app()
    app.state.service = service
    app.state.catalog = service._catalog
    app.state.mobile = service.mobile
    app.state.images = Images(riot.client(), service._catalog, tmp_path / "images")
    app.dependency_overrides[get_settings] = lambda: Settings(
        bot_token=TOKEN, data_key="x", public_url="https://app.example", _env_file=None
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t") as client:
        yield client
