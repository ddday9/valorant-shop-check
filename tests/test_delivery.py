import json
import sqlite3
import time

import pytest

import shop
import telegram_api
from tests.helpers import CAPTION, ID, RUSSIAN, TOKEN, forward, headers


@pytest.mark.parametrize("caption", [CAPTION, RUSSIAN])
def test_forward(client, caption, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 86400 * 21000 + 3600)
    result = forward(client, 13, caption)
    assert "Аристократ" in result["text"] and "player#tag" not in result["text"]
    assert client.get("/api/me", headers=headers(14)).json()["shop"] is None
    own = client.get("/api/me", headers=headers(13)).json()
    assert own["source"] == "vinfo"
    assert [o["vp"] for o in own["shop"]["offers"]] == [1275, 2550, 2175, 1275]
    assert own["shop"]["expires_at"] % 86400 == 0
    assert "Уже есть" in forward(client, 13, age=0)["text"]
    auth = {"X-Telegram-Bot-Api-Secret-Token": telegram_api.webhook_secret(TOKEN)}
    msg = client.post(
        "/telegram",
        headers=auth,
        json={"message": {"chat": {"type": "private", "id": 13}, "text": "/shop"}},
    )
    assert msg.json()["text"] == result["text"]
    assert client.delete("/api/me", headers=headers(13)).is_success
    assert client.get("/api/me", headers=headers(13)).json()["shop"] is None


def test_reject_bad_messages(client, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 86400 * 21000 + 3600)
    for kwargs in [
        {"age": 86400},
        {"author": "other_bot"},
        {"caption": CAPTION + "\nFifth - 1000"},
        {"caption": CAPTION.replace("Aristocrat Stinger", "Unknown")},
        {"caption": CAPTION.replace("Aristocrat Stinger", "Nunca Olvidados Bulldog")},
        {"caption": RUSSIAN + "\nОсталось: 00:01:00", "age": 100},
    ]:
        forward(client, 7, **kwargs)
        assert not client.get("/api/me", headers=headers(7)).json()["shop"]


def test_upgrade_keeps_shop_and_does_not_restore_after_delete():
    with sqlite3.connect(":memory:") as db:
        db.execute(
            "CREATE TABLE feeds(uid INTEGER PRIMARY KEY,digest TEXT,expires INTEGER,offers TEXT)"
        )
        offers = [{"id": ID, "vp": 2375}]
        db.execute(
            "INSERT INTO feeds VALUES (1,'key',?,?)",
            (int(time.time()) + 600, json.dumps(offers)),
        )
        db.executescript(shop.DDL)
        assert shop.current(db, 1)[0]["offers"] == offers
        db.execute("DELETE FROM daily")
        db.executescript(shop.DDL)
        assert shop.current(db, 1) == (None, None)
        assert db.execute("SELECT digest FROM feeds").fetchone() == ("key",)
