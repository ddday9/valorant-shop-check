"""Точка входа: веб-сервер, бот и рассылка живут в одном процессе."""

import asyncio
import logging
import signal
from contextlib import asynccontextmanager

import httpx
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from fastapi import FastAPI

from .bot import build_dispatcher, setup_bot
from .catalog import Catalog
from .config import Settings, get_settings
from .crypto import SecretBox
from .db import open_db
from .images import Images
from .riot.auth import RiotAuth
from .riot.client import RiotClient
from .scheduler import Notifier
from .service import StoreService
from .web import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)


def build_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(20, connect=10),
        headers={"User-Agent": "vitrina-store-bot/1.0"},
        follow_redirects=False,
    )


def build_service(settings: Settings, http: httpx.AsyncClient, sessions, catalog: Catalog) -> StoreService:
    return StoreService(
        db=sessions,
        box=SecretBox(settings.data_key.get_secret_value()),
        auth=RiotAuth(http, mode=settings.riot_auth_mode, dpop=settings.riot_dpop),
        riot=RiotClient(http, catalog.client_version),
        catalog=catalog,
        cooldown_s=settings.refresh_cooldown_s,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine, sessions = await open_db(settings.database_url)
    http = build_http()
    catalog = app.state.catalog = Catalog(http, settings.data_dir / "catalog.json", settings.catalog_language)
    app.state.images = Images(http, catalog, settings.data_dir / "images")
    service = app.state.service = build_service(settings, http, sessions, catalog)
    bot = Bot(settings.bot_token.get_secret_value(), default=DefaultBotProperties(parse_mode="HTML"))
    dispatcher = build_dispatcher(service, settings.public_url)
    await setup_bot(bot, settings.public_url)
    tasks = [
        asyncio.create_task(dispatcher.start_polling(bot, handle_signals=False), name="bot"),
        asyncio.create_task(Notifier(bot, service, settings.public_url).run(), name="notifier"),
    ]
    for task in tasks:
        task.add_done_callback(_report)
    log.info("Бот запущен, приложение: %s", settings.public_url)
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await bot.session.close()
        await http.aclose()
        await engine.dispose()


def _report(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception():
        log.critical("Задача %s остановилась, перезапускаюсь", task.get_name(), exc_info=task.exception())
        signal.raise_signal(signal.SIGTERM)  # без бота веб-часть бесполезна, Docker поднимет процесс заново


app = create_app(lifespan)
