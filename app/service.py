"""Основная логика: привязка аккаунта, получение магазина, настройки уведомлений."""

import asyncio
import contextlib
import logging
import time
import weakref
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from .catalog import Catalog
from .crypto import SecretBox, SecretBoxError
from .db import Favorite, PendingLoginRow, User
from .riot.auth import PendingLogin, RiotAuth, RiotSession, parse_redirect
from .riot.client import SHARDS, RiotClient
from .riot.errors import LoginFailed, RegionUnknown, RiotError, RiotUnavailable, SessionExpired

log = logging.getLogger(__name__)

PENDING_TTL_S = 20 * 60


class NotLinked(RiotError):
    code = "not_linked"
    message = "Сначала подключите аккаунт Riot."
    status = 409


class UnknownSkin(RiotError):
    code = "unknown_skin"
    message = "Такого скина нет в каталоге."
    status = 404


class StoreService:
    def __init__(
        self,
        db: async_sessionmaker,
        box: SecretBox,
        auth: RiotAuth,
        riot: RiotClient,
        catalog: Catalog,
        cooldown_s: int = 60,
    ):
        self._db = db
        self._box = box
        self._auth = auth
        self._riot = riot
        self._catalog = catalog
        self._cooldown_s = cooldown_s
        # Refresh-токен одноразовый: два одновременных обновления разлогинят человека.
        self._locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()

    def _lock(self, tg_id: int) -> asyncio.Lock:
        lock = self._locks.get(tg_id)
        if lock is None:
            lock = self._locks[tg_id] = asyncio.Lock()
        return lock

    # --- аккаунт -----------------------------------------------------------

    async def profile(self, tg_id: int) -> dict:
        user = await self._load(tg_id)
        if not user.puuid:
            return {"linked": False}
        return {
            "linked": True,
            "active": user.session_enc is not None,
            "name": user.riot_name,
            "region": user.region,
            "notify": {"enabled": user.notify_enabled, "hour": user.notify_hour, "tz": user.tz},
        }

    async def link_start(self, tg_id: int) -> str:
        url, pending = self._auth.begin()
        now = time.time()
        async with self._db.begin() as db:
            await db.execute(delete(PendingLoginRow).where(PendingLoginRow.created_at < now - PENDING_TTL_S))
            db.add(
                PendingLoginRow(
                    state=pending.state, tg_id=tg_id, data_enc=self._box.seal(pending.to_dict()), created_at=now
                )
            )
        return url

    async def link_finish(self, tg_id: int, pasted: str, tz: str | None = None) -> dict:
        params = parse_redirect(pasted)
        async with self._lock(tg_id):
            pending = await self._take_pending(tg_id, params.get("state", ""))
            session = await self._auth.finish(params, pending)
            await self._save_link(tg_id, session, tz)
        return await self.profile(tg_id)

    async def link_session(self, tg_id: int, session: RiotSession, tz: str | None = None) -> None:
        """Привязывает аккаунт, вход в который подтвердили в Riot Mobile."""
        async with self._lock(tg_id):
            await self._save_link(tg_id, session, tz)

    async def _save_link(self, tg_id: int, session: RiotSession, tz: str | None) -> None:
        puuid, name = await self._riot.account(session)
        try:
            region = await self._riot.region(session)
        except RegionUnknown as exc:
            log.warning("Регион не определён: %s", exc)
            region = None
        async with self._db.begin() as db:
            user = await db.get(User, tg_id) or User(tg_id=tg_id, notify_hour=10, tz="Europe/Moscow")
            db.add(user)
            first_time = user.puuid is None
            if user.puuid != puuid:
                user.region = None
            user.puuid, user.riot_name = puuid, name
            user.region = region or user.region
            user.session_enc = self._box.seal(session.to_dict())
            user.store = user.wallet = user.store_fetched_at = None
            if tz and valid_tz(tz) and first_time:
                user.tz = tz
            user.notify_attempts = 0
            if user.notify_enabled:
                user.next_notify_at = next_notification(user.notify_hour, user.tz)

    async def set_region(self, tg_id: int, region: str) -> dict:
        if region not in SHARDS:
            raise RegionUnknown(f"bad region {region!r}")
        async with self._lock(tg_id), self._db.begin() as db:
            user = await db.get(User, tg_id)
            if not user or not user.puuid:
                raise NotLinked()
            user.region = region
            user.store = user.wallet = user.store_fetched_at = None
        return await self.profile(tg_id)

    async def unlink(self, tg_id: int) -> None:
        """Удаляет о пользователе всё, включая настройки и избранное."""
        async with self._lock(tg_id):
            user = await self._load(tg_id)
            if user.session_enc:
                with contextlib.suppress(SecretBoxError):
                    await self._auth.logout(RiotSession(**self._box.open(user.session_enc)))
            await self._forget(tg_id)

    async def _forget(self, tg_id: int) -> None:
        async with self._db.begin() as db:
            await db.execute(delete(PendingLoginRow).where(PendingLoginRow.tg_id == tg_id))
            await db.execute(delete(Favorite).where(Favorite.tg_id == tg_id))
            await db.execute(delete(User).where(User.tg_id == tg_id))

    async def _take_pending(self, tg_id: int, state: str) -> PendingLogin:
        async with self._db.begin() as db:
            row = await db.get(PendingLoginRow, state)
            if not row or row.tg_id != tg_id or row.created_at < time.time() - PENDING_TTL_S:
                raise LoginFailed(
                    "unknown state", "Эта ссылка устарела. Нажмите «Войти через Riot» и пройдите вход заново."
                )
            pending = PendingLogin(**self._box.open(row.data_enc))
            await db.delete(row)
        return pending

    # --- магазин -----------------------------------------------------------

    async def store(self, tg_id: int, *, force: bool = False) -> dict:
        async with self._lock(tg_id):
            user = await self._load(tg_id)
            if not user.puuid:
                raise NotLinked()
            now = time.time()
            expired = not user.store or now >= user.store["skins_expire_at"]
            cooled = now - (user.store_fetched_at or 0) >= self._cooldown_s
            if expired or (force and cooled):
                await self._fetch(user)
        store = await self._catalog.describe(user.store)
        favorites = set(await self.favorites(tg_id))
        for item in store["skins"] + (store["night_market"] or {}).get("items", []):
            item["favorite"] = item["id"] in favorites
        return {**store, "wallet": user.wallet, "fetched_at": user.store_fetched_at}

    async def _fetch(self, user: User) -> None:
        if not user.session_enc:
            raise SessionExpired("session was closed earlier")
        if not user.region:
            raise RegionUnknown("region is not set")
        try:
            session = RiotSession(**self._box.open(user.session_enc))
        except SecretBoxError as exc:
            log.error("%s", exc)
            raise SessionExpired(str(exc)) from exc
        try:
            refreshed = not session.is_fresh
            if refreshed:
                session = await self._refresh(user, session)
            try:
                store = await self._riot.storefront(session, user.puuid, user.region)
            except SessionExpired:
                if refreshed:
                    raise
                session = await self._refresh(user, session)
                store = await self._riot.storefront(session, user.puuid, user.region)
        except SessionExpired as exc:
            log.info("Сессия Riot завершена: %s", exc)
            await self._save(user, session_enc=None)
            raise
        try:
            wallet = await self._riot.wallet(session, user.puuid, user.region)
        except RiotError as exc:  # баланс — приятное дополнение, магазин важнее
            log.warning("Баланс не получен: %s", exc)
            wallet = user.wallet
        await self._save(
            user,
            store=store,
            wallet=wallet,
            store_fetched_at=time.time(),
            session_enc=self._box.seal(session.to_dict()),
        )

    async def _refresh(self, user: User, session: RiotSession) -> RiotSession:
        try:
            fresh = await self._auth.refresh(session)
        except RiotUnavailable:
            # Cookies могли обновиться до сбоя, старые Riot уже не примет
            await self._save(user, session_enc=self._box.seal(session.to_dict()))
            raise
        # Сохраняем сразу: старый refresh-токен уже не действует.
        await self._save(user, session_enc=self._box.seal(fresh.to_dict()))
        return fresh

    # --- избранное ---------------------------------------------------------

    async def favorites(self, tg_id: int) -> list[str]:
        async with self._db() as db:
            query = select(Favorite.skin_id).where(Favorite.tg_id == tg_id).order_by(Favorite.created_at.desc())
            return list(await db.scalars(query))

    async def set_favorite(self, tg_id: int, skin_id: str, on: bool) -> list[str]:
        if on and not await self._catalog.has_skin(skin_id):
            raise UnknownSkin()
        async with self._db.begin() as db:
            row = await db.get(Favorite, (tg_id, skin_id))
            if on and not row:
                db.add(Favorite(tg_id=tg_id, skin_id=skin_id))
            elif row and not on:
                await db.delete(row)
        return await self.favorites(tg_id)

    # --- уведомления -------------------------------------------------------

    async def set_notify(self, tg_id: int, enabled: bool, hour: int, tz: str) -> dict:
        if not valid_tz(tz):
            tz = "Europe/Moscow"
        async with self._lock(tg_id):
            user = await self._load(tg_id)
            if not user.puuid:
                raise NotLinked()
            await self._save(
                user,
                notify_enabled=enabled,
                notify_hour=hour,
                tz=tz,
                notify_attempts=0,
                next_notify_at=next_notification(hour, tz) if enabled else None,
            )
        return await self.profile(tg_id)

    async def due_users(self, now: float, limit: int = 200) -> list[User]:
        async with self._db() as db:
            query = (
                select(User)
                .where(User.notify_enabled, User.session_enc.is_not(None), User.next_notify_at <= now)
                .order_by(User.next_notify_at)
                .limit(limit)
            )
            return list(await db.scalars(query))

    async def schedule_next(self, tg_id: int, *, at: float | None = None, attempts: int = 0) -> None:
        async with self._db.begin() as db:
            user = await db.get(User, tg_id)
            if user and user.notify_enabled:
                user.next_notify_at = at or next_notification(user.notify_hour, user.tz)
                user.notify_attempts = attempts

    async def disable_notify(self, tg_id: int) -> None:
        async with self._db.begin() as db:
            user = await db.get(User, tg_id)
            if user:
                user.notify_enabled, user.next_notify_at = False, None

    # --- база --------------------------------------------------------------

    async def _load(self, tg_id: int) -> User:
        async with self._db() as db:
            return await db.get(User, tg_id) or User(tg_id=tg_id)

    async def _save(self, user: User, **values) -> None:
        async with self._db.begin() as db:
            row = await db.get(User, user.tg_id)
            for target in (row, user):
                if target is not None:
                    for key, value in values.items():
                        setattr(target, key, value)


def valid_tz(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return False
    return True


def next_notification(hour: int, tz: str, now: datetime | None = None) -> float:
    """Ближайший момент, когда у пользователя наступит указанный час."""
    zone = ZoneInfo(tz)
    local = (now or datetime.now(UTC)).astimezone(zone)
    target = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= local:
        target = (target + timedelta(days=1)).replace(hour=hour)
    return target.timestamp()
