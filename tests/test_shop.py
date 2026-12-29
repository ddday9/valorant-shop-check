import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

import main
import telegram_api
from import_shop import VP, convert

TOKEN = "123456:test-only"
ID = "636c1f83-44f7-6bc4-0b24-88a1beb66c2d"


def headers(uid, age=0):
    data = {
        "auth_date": str(int(time.time()) - age),
        "query_id": "xx+yy",
        "user": json.dumps({"id": uid, "first_name": "Тест"}),
    }
    message = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    return {"Authorization": "tma " + urlencode(data)}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE", tmp_path / "test.db")
    monkeypatch.setattr(main, "TOKEN", TOKEN)
    monkeypatch.setattr(main, "DOMAIN", "example.com")
    with TestClient(main.app) as c:
        yield c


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


def test_link(client, monkeypatch):
    a, b = headers(11), headers(22)
    key = client.post("/api/feed", headers=a).json()["key"]
    write = {"Authorization": "Bearer " + key}
    assert client.get("/api/me", headers=write).status_code == 401
    captured = int(time.time())
    snapshot = convert(
        {
            "private": "ignore",
            "SkinsPanelLayout": {
                "SingleItemStoreOffers": [{"OfferID": ID, "Cost": {VP: 2375}}],
                "SingleItemOffers": [ID],
                "SingleItemOffersRemainingDurationInSeconds": 60,
            },
        },
        captured,
    )
    assert snapshot == {"offers": [{"id": ID, "vp": 2375}], "expires_at": captured + 60}

    def send(data):
        return client.put("/api/offers", headers=write, json=data).status_code

    assert send(snapshot) == 204
    assert client.get("/api/me", headers=a).json()["shop"] == snapshot
    assert client.get("/api/me", headers=b).json()["shop"] is None
    for bad in [
        {"expires_at": captured - 10},
        {"expires_at": captured + 90000},
        {"uid": 22},
        {"offers": []},
        {"offers": snapshot["offers"] * 2},
        {"offers": [{"id": ID, "vp": 0}]},
    ]:
        assert send(snapshot | bad) == 422
    monkeypatch.setattr(time, "time", lambda: captured + 65)
    assert client.get("/api/me", headers=a).json()["shop"] is None
    client.delete("/api/feed", headers=a)
    assert send(snapshot | {"expires_at": captured + 80}) == 401


def test_forget(client):
    a = headers(11)
    client.put("/api/favorites/" + ID, headers=a)
    client.post("/api/feed", headers=a)
    assert client.delete("/api/me", headers=a).is_success
    state = client.get("/api/me", headers=a).json()
    assert not state["favorites"] and not state["connected"]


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
