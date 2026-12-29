"""Ежедневное сообщение с магазином в час, который выбрал пользователь."""

import asyncio
import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError

from .bot import NO_PREVIEW, app_button, format_store
from .db import User
from .riot.errors import RiotError, RiotUnavailable, SessionExpired
from .service import StoreService

log = logging.getLogger(__name__)

TICK_S = 30
PARALLEL = 4
RETRY_DELAY_S = 15 * 60
MAX_ATTEMPTS = 8  # два часа попыток, потом ждём следующего дня


class Notifier:
    def __init__(self, bot: Bot, service: StoreService, app_url: str):
        self._bot = bot
        self._service = service
        self._app_url = app_url
        self._slots = asyncio.Semaphore(PARALLEL)

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("Сбой рассылки, следующая попытка через %s с", TICK_S)
            await asyncio.sleep(TICK_S)

    async def tick(self, now: float | None = None) -> None:
        users = await self._service.due_users(now or time.time())
        results = await asyncio.gather(*(self._deliver(u) for u in users), return_exceptions=True)
        for user, result in zip(users, results, strict=True):
            if isinstance(result, Exception):
                log.error("Уведомление не отправлено: %r", result)
                await self._service.schedule_next(user.tg_id)

    async def _deliver(self, user: User) -> None:
        async with self._slots:
            text, button = "", "Открыть магазин"
            try:
                text = format_store(await self._service.store(user.tg_id))
            except SessionExpired:
                text = "Riot завершил сессию, поэтому магазин больше не обновляется. Войдите в аккаунт ещё раз."
                button = "Войти в аккаунт"
            except RiotUnavailable as exc:
                attempts = user.notify_attempts + 1
                log.warning("Магазин не получен, попытка %s: %s", attempts, exc)
                if attempts < MAX_ATTEMPTS:
                    await self._service.schedule_next(
                        user.tg_id, at=time.time() + RETRY_DELAY_S, attempts=attempts
                    )
                    return
                text = exc.message
            except RiotError as exc:
                text = exc.message
            try:
                await self._bot.send_message(
                    user.tg_id,
                    text,
                    reply_markup=app_button(self._app_url, button),
                    link_preview_options=NO_PREVIEW,
                )
            except TelegramForbiddenError:
                await self._service.disable_notify(user.tg_id)  # пользователь остановил бота
                return
            except TelegramAPIError as exc:
                log.warning("Telegram не принял сообщение: %s", exc)
            await self._service.schedule_next(user.tg_id)
