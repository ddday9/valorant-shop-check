"""Validate the daily panel and cache the last successful response from Riot."""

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
"""

VP = "85ad13f7-3d1b-5128-9eb2-7cd8ee0b5741"


def convert(storefront: dict, captured_at: int) -> dict:
    panel = storefront["SkinsPanelLayout"]
    duration = panel["SingleItemOffersRemainingDurationInSeconds"]
    if type(duration) is not int or not 1 <= duration <= 86400:
        raise ValueError("Invalid daily duration")
    prices = {}
    for row in panel["SingleItemStoreOffers"]:
        offer_id = row["OfferID"].lower()
        if offer_id in prices:
            raise ValueError("Duplicate daily offer")
        prices[offer_id] = row["Cost"][VP]
    order = panel.get("SingleItemOffers", list(prices))
    return {
        "expires_at": captured_at + duration,
        "offers": [{"id": uid.lower(), "vp": prices[uid.lower()]} for uid in order],
    }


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


def save(conn: sqlite3.Connection, uid: int, shop: Snapshot, captured: int):
    shop.check(int(time.time()))
    conn.execute(
        "INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?)",
        (
            uid,
            "riot",
            captured,
            shop.expires_at,
            json.dumps(shop.model_dump(mode="json")["offers"]),
        ),
    )


def current(conn: sqlite3.Connection, uid: int):
    # Older databases may contain imported rows. Never show those as Riot data.
    row = conn.execute(
        """SELECT d.expires,d.offers,d.captured FROM daily d JOIN linked USING (uid)
           WHERE d.uid=? AND d.source='riot' AND d.expires>?""",
        (uid, int(time.time())),
    ).fetchone()
    if not row:
        return None
    offers = json.loads(row[1])
    if not offers or any(item["id"] not in SKINS for item in offers):
        return None
    return {"expires_at": row[0], "offers": offers, "captured_at": row[2]}
