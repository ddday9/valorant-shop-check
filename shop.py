"""A single current, source-labelled snapshot per Telegram user."""

import json
import sqlite3
import time
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from catalog import INDEX

SKINS = json.loads(INDEX.read_text(encoding="utf-8"))

DDL = """
CREATE TABLE IF NOT EXISTS daily (
    uid INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    captured INTEGER NOT NULL,
    expires INTEGER NOT NULL,
    offers TEXT NOT NULL
);
-- Keep existing API keys and move any pre-upgrade snapshots exactly once.
INSERT OR IGNORE INTO daily
    SELECT uid, 'api', 0, expires, offers FROM feeds
    WHERE expires IS NOT NULL AND offers IS NOT NULL;
UPDATE feeds SET expires=NULL, offers=NULL WHERE expires IS NOT NULL;
"""


class Offer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    vp: int = Field(strict=True, gt=0, le=100000)


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expires_at: int = Field(strict=True)
    offers: list[Offer] = Field(min_length=1, max_length=4)

    def check(self, now: int):
        if not now < self.expires_at <= now + 86400:
            raise ValueError("Expiry must be within 24 hours")
        ids = {str(offer.id) for offer in self.offers}
        if not ids <= SKINS.keys() or len(ids) != len(self.offers):
            raise ValueError("Unknown or duplicate skin level ID")


def save(
    conn: sqlite3.Connection, uid: int, source: str, shop: Snapshot, captured: int
):
    shop.check(int(time.time()))
    conn.execute(
        "INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?)",
        (
            uid,
            source,
            captured,
            shop.expires_at,
            json.dumps(shop.model_dump(mode="json")["offers"]),
        ),
    )


def current(conn: sqlite3.Connection, uid: int):
    row = conn.execute(
        "SELECT expires,offers,source FROM daily WHERE uid=? AND expires>?",
        (uid, int(time.time())),
    ).fetchone()
    if not row:
        return None, None
    offers = json.loads(row[1])
    if any(item["id"] not in SKINS for item in offers):
        return None, None
    return {"expires_at": row[0], "offers": offers}, row[2]
