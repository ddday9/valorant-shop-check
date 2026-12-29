"""Показывает Mini App в обычном браузере — без Telegram и входа в Riot.

Набор магазина выдуман, скины и их изображения настоящие, поэтому нужен интернет.

Запуск: python -m scripts.demo, затем открыть http://localhost:8080
"""

import asyncio
import sys
import tempfile
from pathlib import Path

import httpx
import uvicorn
from cryptography.fernet import Fernet

from app.catalog import Catalog
from app.crypto import SecretBox
from app.db import open_db
from app.images import Images
from app.mobile_login import MobileLogins
from app.riot.auth import RiotAuth
from app.riot.client import RiotClient
from app.service import StoreService
from app.web import create_app, current_user
from scripts.fake_riot import FakeRiot

USER = 1


async def build(linked: bool = True, active: bool = True, region: str | None = "eu", night: bool = True):
    riot = FakeRiot(night=night, region=region, bundles=False)
    http = riot.client()
    data = Path(tempfile.mkdtemp())
    _, sessions = await open_db(f"sqlite+aiosqlite:///{data}/demo.db")
    catalog = Catalog(http, data / "catalog.json")
    service = StoreService(
        sessions, SecretBox(Fernet.generate_key().decode()), RiotAuth(http), RiotClient(http, catalog.client_version), catalog, 0
    )
    if linked:
        await service.link_finish(USER, riot.login(await service.link_start(USER)), "Europe/Moscow")
        if region:
            await service.store(USER)
        if not active:
            user = await service._load(USER)
            await service._save(user, session_enc=None)

    app = create_app()
    app.state.riot = riot
    app.state.service = service
    app.state.mobile = MobileLogins(service._auth, service)
    app.state.catalog = catalog
    app.state.images = Images(httpx.AsyncClient(timeout=20), catalog, data / "images")
    app.dependency_overrides[current_user] = lambda: USER
    return app


if __name__ == "__main__":
    flags = set(sys.argv[1:])
    demo = asyncio.run(
        build(
            linked="--login" not in flags,
            active="--expired" not in flags,
            region=None if "--region" in flags else "eu",
            night="--no-night" not in flags,
        )
    )
    uvicorn.run(demo, host="127.0.0.1", port=8080, log_level="warning")
