"""Показывает Mini App в обычном браузере на выдуманных данных — без Telegram и Riot.

Запуск: python -m scripts.demo, затем открыть http://localhost:8080
"""

import asyncio
import sys
import tempfile
from pathlib import Path

import uvicorn
from cryptography.fernet import Fernet
from fastapi import Response

from app.catalog import Catalog
from app.crypto import SecretBox
from app.db import open_db
from app.riot.auth import RiotAuth
from app.riot.client import RiotClient
from app.service import StoreService
from app.web import create_app, current_user
from scripts.fake_riot import FakeRiot

USER = 1
INK, SHADE, LIGHT = "#2a333a", "#46525b", "#c9d2d6"

# Простые силуэты вместо настоящих картинок
LONG = f'<path fill="{INK}" d="M4 44h70l10-10h150l14 8h96v10h40v6h-40v8H250l-14 10h-34l-10 40h-34l8-40h-28l-14 26h-30l8-34H84L58 92H8z"/><path fill="{SHADE}" d="M92 42h136l8 6v8H92zM256 50h84v8h-84z"/><path fill="{LIGHT}" d="M104 46h60l-6 6h-54z"/>'
SHORT = f'<path fill="{INK}" d="M120 30h200v34H196l-12 14h-20l-20 52H98l20-66z"/><path fill="{SHADE}" d="M132 36h180v10H132z"/><path fill="{LIGHT}" d="M140 39h50v4h-50z"/>'


def weapon(i: int) -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 140">{SHORT if i in (2, 4, 6) else LONG}</svg>'


BUNDLE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1648 804"><path fill="#33505c" d="M0 0h1648v804H0z"/>'
    '<path fill="#4f7684" d="M0 804 700 0h500L500 804z"/><path fill="#e47ba7" d="M900 804 1500 0h148v180L1180 804z"/>'
    f'<g transform="translate(330 210) scale(2.5)">{LONG}</g></svg>'
)


async def build(linked: bool = True, active: bool = True, region: str | None = "eu", night: bool = True):
    riot = FakeRiot(night=night, region=region)
    riot.image_base = "/demo"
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
    app.dependency_overrides[current_user] = lambda: USER

    @app.get("/demo/{name}.svg")
    async def image(name: str):
        body = BUNDLE if name == "bundle" else weapon(int(name.removeprefix("weapon")))
        return Response(body, media_type="image/svg+xml")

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
