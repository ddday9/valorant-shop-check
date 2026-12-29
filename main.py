"""Telegram webhook, Mini App and a write-only offers feed."""

import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

import forwarded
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
        CREATE TABLE IF NOT EXISTS feeds (
            uid INTEGER PRIMARY KEY, digest TEXT NOT NULL UNIQUE,
            expires INTEGER, offers TEXT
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
    return {"ok": True}


def is_linked(conn, uid):
    return bool(conn.execute("SELECT 1 FROM linked WHERE uid=?", (uid,)).fetchone())


def accept_forward(uid, msg):
    now = int(time.time())
    captured, daily = forwarded.parse(msg, now)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if is_linked(conn, uid):
            raise forwarded.BadForward(
                "Подключён Riot. Сначала отключи его в настройках, чтобы не смешать аккаунты."
            )
        if conn.execute(
            "SELECT 1 FROM daily WHERE uid=? AND captured>=? AND expires>?",
            (uid, captured, now),
        ).fetchone():
            raise forwarded.BadForward(
                "Уже есть этот или более свежий снимок. Посмотреть его можно через /shop."
            )
        shop.save(conn, uid, "vinfo", daily, captured)
    return telegram_api.summary(daily.model_dump(mode="json"), "vinfo")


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
    if msg.get("forward_origin"):
        if msg.get("from", {}).get("id") != uid:
            return {}
        try:
            return telegram_api.reply(uid, url, accept_forward(uid, msg))
        except forwarded.BadForward as exc:
            return telegram_api.reply(uid, url, str(exc), show_store=True)
    command = (msg.get("text") or "").split("@")[0].split(" ")[0]
    if command not in ("/start", "/shop", "/help"):
        return {}
    if command == "/shop":
        with db() as conn:
            daily, source = shop.current(conn, uid)
            connected = is_linked(conn, uid)
        if daily:
            return telegram_api.reply(uid, url, telegram_api.summary(daily, source))
        if connected and links:
            return telegram_api.reply(
                uid, url, "Открой Dropcheck, чтобы запросить свежие предложения у Riot."
            )
    return telegram_api.reply(
        uid, url, telegram_api.welcome(bool(links)), show_store=True
    )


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
    with db() as conn:
        linked = is_linked(conn, uid)
        daily, source = shop.current(conn, uid)
    error = links.refresh_if_due(uid) if links and linked and not daily else None
    with db() as conn:
        favorites = [
            row[0]
            for row in conn.execute(
                "SELECT skin FROM favorites WHERE uid=? ORDER BY rowid DESC", (uid,)
            )
        ]
        connected = bool(
            conn.execute("SELECT 1 FROM feeds WHERE uid=?", (uid,)).fetchone()
        )
        link = conn.execute(
            "SELECT problem,lease FROM linked WHERE uid=?", (uid,)
        ).fetchone()
        daily, source = shop.current(conn, uid)
    if link:
        error = "disabled" if not links else ("loading" if link[1] else link[0])
    return {
        "favorites": favorites,
        "connected": connected,
        "shop": daily,
        "source": source,
        "riot": {"enabled": bool(links), "linked": bool(link), "error": error},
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


@app.post("/api/feed")
def rotate(response: Response, uid: int = Depends(player)):
    key = secrets.token_urlsafe(32)
    with db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO feeds(uid, digest) VALUES (?,?)",
            (uid, linking.digest(key)),
        )
        conn.execute("DELETE FROM daily WHERE uid=? AND source='api'", (uid,))
    response.headers["Cache-Control"] = "no-store"
    return {"key": key}


@app.delete("/api/feed")
def disconnect(uid: int = Depends(player)):
    with db() as conn:
        conn.execute("DELETE FROM feeds WHERE uid=?", (uid,))
        conn.execute("DELETE FROM daily WHERE uid=? AND source='api'", (uid,))
    return {"ok": True}


def unlink(uid, *, forget_all=False):
    with db() as conn:
        conn.execute("DELETE FROM pending WHERE uid=?", (uid,))
        old = conn.execute(
            "DELETE FROM linked WHERE uid=? RETURNING grant", (uid,)
        ).fetchone()
        if forget_all:
            conn.execute("DELETE FROM feeds WHERE uid=?", (uid,))
            conn.execute("DELETE FROM favorites WHERE uid=?", (uid,))
            conn.execute("DELETE FROM daily WHERE uid=?", (uid,))
        else:
            conn.execute("DELETE FROM daily WHERE uid=? AND source='riot'", (uid,))
    if old and links:
        links.revoke(uid, old[0])
    return {"ok": True}


@app.delete("/api/riot")
def unlink_riot(uid: int = Depends(player)):
    return unlink(uid)


@app.delete("/api/me")
def forget(uid: int = Depends(player)):
    return unlink(uid, forget_all=True)


@app.put("/api/offers", status_code=204)
def receive(snapshot: shop.Snapshot, authorization: str = Header("")):
    if not authorization.startswith("Bearer "):
        raise HTTPException(401)
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT uid FROM feeds WHERE digest=?", (linking.digest(authorization[7:]),)
        ).fetchone()
        if not row:
            raise HTTPException(401)
        if is_linked(conn, row[0]):
            raise HTTPException(409, "Riot connected")
        try:
            shop.save(conn, row[0], "api", snapshot, int(time.time()))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    return Response(status_code=204)
