"""One Linux service for the Telegram webhook, Mini App and a write-only offers feed."""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import telegram_api
from catalog import INDEX

SKINS = json.loads(INDEX.read_text(encoding="utf-8"))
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


@asynccontextmanager
async def lifespan(app):
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS favorites (
            uid INTEGER NOT NULL, skin TEXT NOT NULL, PRIMARY KEY (uid, skin)
        );
        CREATE TABLE IF NOT EXISTS feeds (
            uid INTEGER PRIMARY KEY, digest TEXT NOT NULL UNIQUE,
            expires INTEGER, offers TEXT
        );
        """)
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
    return telegram_api.reply(update, f"https://{DOMAIN}/")


def player(authorization: str = Header("")) -> int:
    if authorization.startswith("tma "):
        try:
            return telegram_api.verify(authorization[4:], TOKEN)
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
    raise HTTPException(401)


@app.get("/api/me")
def me(response: Response, uid: int = Depends(player)):
    response.headers["Cache-Control"] = "no-store"
    with db() as conn:
        favorites = [
            row[0]
            for row in conn.execute(
                "SELECT skin FROM favorites WHERE uid=? ORDER BY rowid DESC", (uid,)
            )
        ]
        row = conn.execute(
            "SELECT expires, offers FROM feeds WHERE uid=?", (uid,)
        ).fetchone()
    shop = None
    if row and row[0] and row[0] > time.time():
        shop = {"expires_at": row[0], "offers": json.loads(row[1])}
    return {
        "favorites": favorites,
        "connected": bool(row),
        "shop": shop,
        "now": int(time.time()),
    }


@app.put("/api/favorites/{skin}")
def add(skin: UUID, uid: int = Depends(player)):
    if str(skin) not in SKINS:
        raise HTTPException(404)
    with db() as conn:
        conn.execute("INSERT OR IGNORE INTO favorites VALUES (?,?)", (uid, str(skin)))
    return {"ok": True}


@app.delete("/api/favorites/{skin}")
def remove(skin: UUID, uid: int = Depends(player)):
    with db() as conn:
        conn.execute("DELETE FROM favorites WHERE uid=? AND skin=?", (uid, str(skin)))
    return {"ok": True}


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


@app.post("/api/feed")
def rotate(response: Response, uid: int = Depends(player)):
    key = secrets.token_urlsafe(32)
    with db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO feeds(uid, digest) VALUES (?,?)", (uid, digest(key))
        )
    response.headers["Cache-Control"] = "no-store"
    return {"key": key}


@app.delete("/api/feed")
def disconnect(uid: int = Depends(player)):
    with db() as conn:
        conn.execute("DELETE FROM feeds WHERE uid=?", (uid,))
    return {"ok": True}


@app.delete("/api/me")
def forget(uid: int = Depends(player)):
    with db() as conn:
        conn.execute("DELETE FROM feeds WHERE uid=?", (uid,))
        conn.execute("DELETE FROM favorites WHERE uid=?", (uid,))
    return {"ok": True}


class Offer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    vp: int = Field(strict=True, gt=0, le=100000)


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expires_at: int = Field(strict=True)
    offers: list[Offer] = Field(min_length=1, max_length=4)


@app.put("/api/offers", status_code=204)
def receive(snapshot: Snapshot, authorization: str = Header("")):
    if not authorization.startswith("Bearer "):
        raise HTTPException(401)
    now = time.time()
    if not now < snapshot.expires_at <= now + 86400:
        raise HTTPException(422, "Expiry must be within 24 hours")
    ids = {str(offer.id) for offer in snapshot.offers}
    if not ids <= SKINS.keys() or len(ids) != len(snapshot.offers):
        raise HTTPException(422, "Unknown or duplicate skin level ID")
    payload = json.dumps([offer.model_dump(mode="json") for offer in snapshot.offers])
    with db() as conn:
        changed = conn.execute(
            "UPDATE feeds SET expires=?, offers=? WHERE digest=?",
            (snapshot.expires_at, payload, digest(authorization[7:])),
        ).rowcount
        if not changed:
            raise HTTPException(401)
    return Response(status_code=204)
