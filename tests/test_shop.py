import time

import main
import telegram_api
from shop import VP, convert
from tests.helpers import ID, TOKEN, headers


def test_access(client):
    signed = headers(5)["Authorization"]
    for raw in [
        "",
        signed + "x",
        signed + "&user=5",
        signed.replace("xx", "yy"),
        "tma broken",
    ]:
        assert client.get("/api/me", headers={"Authorization": raw}).status_code == 401
    for age in [3700, -120]:
        assert client.get("/api/me", headers=headers(5, age)).status_code == 401
    assert client.get("/api/me", headers=headers(5)).json()["shop"] is None
    assert client.get("/").status_code == 200


def test_favorites(client):
    a, b = headers(1), headers(2)
    path = "/api/favorites/" + ID
    for _ in range(2):
        assert client.put(path, headers=a).is_success
    assert client.get("/api/me", headers=b).json()["favorites"] == []
    assert client.get("/api/me", headers=a).json()["favorites"] == [ID]
    client.delete(path, headers=a)
    assert client.get("/api/me", headers=a).json()["favorites"] == []


def test_no_manual_sources(client):
    user = headers(11)
    assert client.post("/api/feed", headers=user).status_code == 404
    assert client.put("/api/offers", headers=user, json={}).status_code == 404
    assert not client.get("/api/me", headers=user).json()["shop"]
    origin = {"type": "user", "date": int(time.time()), "sender_user": {"is_bot": True}}
    data = {
        "message": {
            "chat": {"type": "private", "id": 11},
            "from": {"id": 11},
            "text": "/shop",
            "forward_origin": origin,
        }
    }
    auth = {"X-Telegram-Bot-Api-Secret-Token": telegram_api.webhook_secret(TOKEN)}
    assert client.post("/telegram", json=data, headers=auth).json() == {}
    assert not client.get("/api/me", headers=user).json()["shop"]


def test_forget(client):
    a = headers(11)
    client.put("/api/favorites/" + ID, headers=a)
    with main.db() as conn:
        conn.execute("CREATE TABLE feeds(uid INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO feeds VALUES (11)")
    assert client.delete("/api/me", headers=a).is_success
    state = client.get("/api/me", headers=a).json()
    assert not state["favorites"] and not state["riot"]["linked"]
    with main.db() as conn:
        assert not conn.execute("SELECT uid FROM feeds").fetchone()


def test_webhook(client):
    data = {"message": {"chat": {"type": "private", "id": 9}, "text": "/start"}}
    assert client.post("/telegram", json=data).status_code == 403
    h = {"X-Telegram-Bot-Api-Secret-Token": telegram_api.webhook_secret(TOKEN)}
    result = client.post("/telegram", json=data, headers=h).json()
    assert result["chat_id"] == 9
    assert (
        result["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]
        == "https://example.com/"
    )
    data["message"]["chat"]["type"] = "group"
    assert client.post("/telegram", json=data, headers=h).json() == {}


def test_v3_daily_without_legacy_id_list():
    panel = {
        "SingleItemStoreOffers": [{"OfferID": ID.upper(), "Cost": {VP: 2375}}],
        "SingleItemOffersRemainingDurationInSeconds": 60,
    }
    assert convert({"SkinsPanelLayout": panel}, 100)["offers"] == [
        {"id": ID, "vp": 2375}
    ]
