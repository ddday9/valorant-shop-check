from datetime import UTC, datetime

from sqlalchemy import JSON, BigInteger, Float, Index, String, Text, event
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    """Пользователь Telegram и привязанный к нему аккаунт Riot (один)."""

    __tablename__ = "users"

    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    created_at: Mapped[float] = mapped_column(Float, default=lambda: datetime.now(UTC).timestamp())

    # Riot. Токены лежат только в session_enc, в зашифрованном виде.
    puuid: Mapped[str | None] = mapped_column(String(64))
    riot_name: Mapped[str | None] = mapped_column(String(64))
    region: Mapped[str | None] = mapped_column(String(8))
    session_enc: Mapped[str | None] = mapped_column(Text)

    # Последний полученный магазин
    store: Mapped[dict | None] = mapped_column(JSON)
    wallet: Mapped[dict | None] = mapped_column(JSON)
    store_fetched_at: Mapped[float | None] = mapped_column(Float)

    # Ежедневное сообщение
    notify_enabled: Mapped[bool] = mapped_column(default=False)
    notify_hour: Mapped[int] = mapped_column(default=10)
    tz: Mapped[str] = mapped_column(String(64), default="Europe/Moscow")
    next_notify_at: Mapped[float | None] = mapped_column(Float)
    notify_attempts: Mapped[int] = mapped_column(default=0)

    __table_args__ = (Index("ix_users_notify", "notify_enabled", "next_notify_at"),)


class PendingLoginRow(Base):
    __tablename__ = "pending_logins"

    state: Mapped[str] = mapped_column(String(64), primary_key=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, index=True)
    data_enc: Mapped[str] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(Float)


class Favorite(Base):
    __tablename__ = "favorites"

    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    skin_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[float] = mapped_column(Float, default=lambda: datetime.now(UTC).timestamp())


async def open_db(url: str) -> tuple[AsyncEngine, async_sessionmaker]:
    engine = create_async_engine(url)
    if url.startswith("sqlite"):

        @event.listens_for(engine.sync_engine, "connect")
        def _pragmas(conn, _):
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)
