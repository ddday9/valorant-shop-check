"""Вход через Riot Mobile: ждёт подтверждения на сервере, пока человек в другом приложении.

Mini App в это время свёрнута и может быть выгружена, поэтому ждать в ней нельзя.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field

import segno

from .riot.auth import MobileLogin, RiotAuth
from .riot.errors import LoginExpired, RiotError, RiotUnavailable
from .service import StoreService

log = logging.getLogger(__name__)

POLL_S = 3
WAIT_S = 5 * 60


@dataclass
class Attempt:
    login: MobileLogin
    status: str = "waiting"  # waiting -> done | expired | failed
    message: str = ""
    started_at: float = field(default_factory=time.monotonic)
    task: asyncio.Task | None = None


class MobileLogins:
    def __init__(self, auth: RiotAuth, service: StoreService, poll_s: float = POLL_S, wait_s: float = WAIT_S):
        self._auth = auth
        self._service = service
        self._poll_s = poll_s
        self._wait_s = wait_s
        self._attempts: dict[int, Attempt] = {}

    async def start(self, tg_id: int, tz: str) -> dict:
        self._drop_old()
        login = await self._auth.mobile_begin()
        previous = self._attempts.get(tg_id)
        if previous and previous.task:
            previous.task.cancel()
        attempt = self._attempts[tg_id] = Attempt(login)
        attempt.task = asyncio.create_task(self._wait(tg_id, attempt, tz))
        rows = ["".join("1" if dark else "0" for dark in row) for row in segno.make(login.url, error="m").matrix]
        return {"url": login.url, "qr": rows}

    def status(self, tg_id: int) -> dict:
        attempt = self._attempts.get(tg_id)
        if not attempt:
            return {"status": "expired", "message": LoginExpired.message}
        return {"status": attempt.status, "message": attempt.message}

    async def close(self) -> None:
        tasks = [a.task for a in self._attempts.values() if a.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _wait(self, tg_id: int, attempt: Attempt, tz: str) -> None:
        try:
            token = await self._approved(attempt)
            await self._service.link_session(tg_id, await self._auth.mobile_finish(token), tz)
            attempt.status = "done"
        except LoginExpired as exc:
            attempt.status, attempt.message = "expired", exc.message
        except RiotError as exc:
            log.warning("Вход через Riot Mobile не завершён: %s", exc)
            attempt.status, attempt.message = "failed", exc.message
        except Exception:
            log.exception("Сбой входа через Riot Mobile")
            attempt.status, attempt.message = "failed", RiotError.message

    async def _approved(self, attempt: Attempt) -> str:
        while time.monotonic() - attempt.started_at < self._wait_s:
            await asyncio.sleep(self._poll_s)
            try:
                token = await self._auth.mobile_poll(attempt.login)
            except RiotUnavailable as exc:  # разовый сбой связи не повод начинать вход заново
                log.info("Riot Mobile: %s", exc)
                continue
            if token:
                return token
        raise LoginExpired("mobile login: timeout")

    def _drop_old(self) -> None:
        now = time.monotonic()
        for tg_id, attempt in list(self._attempts.items()):
            if attempt.status != "waiting" and now - attempt.started_at > 2 * self._wait_s:
                del self._attempts[tg_id]
