"""Telegram webhook and Mini App backed by the same Riot daily store."""

import hmac
import os
import re
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

import linking
import riot
import shop
import telegram_api
from catalog import INDEX

DATABASE = Path(os.getenv("DATABASE", "data/shop.db"))
TOKEN = os.getenv("BOT_TOKEN", "")
DOMAIN = os.getenv("DOMAIN", "")


@contextmanager
def db():
    conn = sqlite3.connect(DATABASE, timeout=5)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def setup_links():
    cfg = riot.Config.load(DOMAIN)
    return linking.Links(cfg, db) if cfg else None


links = setup_links()


@asynccontextmanager
async def lifespan(app):
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript(
            """
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS favorites (
            uid INTEGER NOT NULL, skin TEXT NOT NULL, PRIMARY KEY (uid, skin)
        );
        """
            + shop.DDL
            + linking.DDL
        )
        conn.execute("DELETE FROM pending WHERE expires<=unixepoch()")
        conn.execute("DELETE FROM daily WHERE expires<=unixepoch()")
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=INDEX.parent))


@app.get("/")
def index():
    return FileResponse(
        INDEX.parent / "index.html", headers={"Cache-Control": "no-cache"}
    )


@app.get("/health")
def health():
    return {"ok": True, "riot_configured": links is not None}


def daily_store(uid):
    """Both /shop and the Mini App fetch on demand, once per rotation."""
    with db() as conn:
        linked = bool(
            conn.execute("SELECT 1 FROM linked WHERE uid=?", (uid,)).fetchone()
        )
        if not links:
            return None, linked, "disabled"
        if not linked:
            return None, False, None
        daily = shop.current(conn, uid)
        if daily:
            return daily, True, None
    error = links.refresh_if_due(uid)
    with db() as conn:
        row = conn.execute(
            "SELECT problem,lease FROM linked WHERE uid=?", (uid,)
        ).fetchone()
        daily = shop.current(conn, uid)
    if row:
        error = "loading" if row[1] else row[0]
    return daily, bool(row), error


@app.post("/telegram")
def webhook(update: dict, x_telegram_bot_api_secret_token: str = Header("")):
    if (
        not TOKEN
        or not DOMAIN
        or not hmac.compare_digest(
            x_telegram_bot_api_secret_token.encode(),
            telegram_api.webhook_secret(TOKEN).encode(),
        )
    ):
        raise HTTPException(403)
    msg = update.get("message") or {}
    chat = msg.get("chat", {})
    uid = chat.get("id")
    if chat.get("type") != "private" or type(uid) is not int or uid <= 0:
        return {}
    url = f"https://{DOMAIN}/"
    if msg.get("forward_origin") or msg.get("from", {}).get("id", uid) != uid:
        return {}
    command = (msg.get("text") or "").split("@")[0].split(" ")[0]
    if command not in ("/start", "/shop", "/help"):
        return {}
    if command == "/shop":
        daily, _, error = daily_store(uid)
        if daily:
            return telegram_api.reply(uid, url, telegram_api.summary(daily))
        if error:
            return telegram_api.reply(uid, url, telegram_api.ERROR_TEXT[error])
    return telegram_api.reply(uid, url, telegram_api.welcome(bool(links)))


def session(authorization: str = Header("")):
    if authorization.startswith("tma "):
        try:
            return telegram_api.verify(authorization[4:], TOKEN)
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
    raise HTTPException(401)


def player(identity: Annotated[tuple[int, str], Depends(session)]):
    return identity[0]


@app.post("/api/riot/begin")
def begin(response: Response, shard: str, uid: int = Depends(player)):
    if not links:
        raise HTTPException(503, "disabled")
    if shard not in riot.SHARDS:
        raise HTTPException(422, "region")
    response.headers["Cache-Control"] = "no-store"
    return {"url": links.begin(uid, shard)}


@app.get("/riot/callback")
def callback(state: str = "", code: str = "", error: str = ""):
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    if not links:
        raise HTTPException(404)
    try:
        url = links.callback(state, "" if error else code)
    except riot.Unavailable:
        url = None
    if not url:
        return PlainTextResponse(
            "Вход отменён или ссылка устарела. Вернись в Telegram и начни заново.",
            status_code=400,
            headers=headers,
        )
    return RedirectResponse(url, status_code=303, headers=headers)


@app.post("/api/riot/finish")
def finish(identity: Annotated[tuple[int, str], Depends(session)]):
    if not links:
        raise HTTPException(503, "disabled")
    uid, param = identity
    if not re.fullmatch(r"rso_[A-Za-z0-9_-]{43}", param):
        raise HTTPException(400, "expired")
    try:
        links.finish(uid, param[4:])
    except riot.Unavailable as exc:
        raise HTTPException(409, exc.reason) from None
    return {"ok": True}


@app.get("/api/me")
def me(response: Response, uid: int = Depends(player)):
    response.headers["Cache-Control"] = "no-store"
    daily, linked, error = daily_store(uid)
    with db() as conn:
        favorites = [
            row[0]
            for row in conn.execute(
                "SELECT skin FROM favorites WHERE uid=? ORDER BY rowid DESC", (uid,)
            )
        ]
    return {
        "favorites": favorites,
        "shop": daily,
        "source": "riot" if daily else None,
        "riot": {"enabled": bool(links), "linked": linked, "error": error},
        "now": int(time.time()),
    }


@app.put("/api/favorites/{skin}")
def add(skin: UUID, uid: int = Depends(player)):
    if str(skin) not in shop.SKINS:
        raise HTTPException(404)
    with db() as conn:
        conn.execute("INSERT OR IGNORE INTO favorites VALUES (?,?)", (uid, str(skin)))
    return {"ok": True}


@app.delete("/api/favorites/{skin}")
def remove(skin: UUID, uid: int = Depends(player)):
    with db() as conn:
        conn.execute("DELETE FROM favorites WHERE uid=? AND skin=?", (uid, str(skin)))
    return {"ok": True}


def unlink(uid, *, forget_all=False):
    with db() as conn:
        conn.execute("DELETE FROM pending WHERE uid=?", (uid,))
        old = conn.execute(
            "DELETE FROM linked WHERE uid=? RETURNING grant", (uid,)
        ).fetchone()
        conn.execute("DELETE FROM daily WHERE uid=?", (uid,))
        if forget_all:
            conn.execute("DELETE FROM favorites WHERE uid=?", (uid,))
            # Allow erasure of data from installations predating direct-only mode.
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='feeds'"
            ).fetchone():
                conn.execute("DELETE FROM feeds WHERE uid=?", (uid,))
    if old and links:
        links.revoke(uid, old[0])
    return {"ok": True}


@app.delete("/api/riot")
def unlink_riot(uid: int = Depends(player)):
    return unlink(uid)


@app.delete("/api/me")
def forget(uid: int = Depends(player)):
    return unlink(uid, forget_all=True)
