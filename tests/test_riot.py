"""Simulate provider HTTP responses. These tests do not imply an approved Riot client."""

import base64
import hashlib
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet

import linking
import main
import riot
import telegram_api
from shop import VP
from tests.helpers import ID, TOKEN, headers

SUBJECT = "0bf7a18d-54c5-4579-a40e-00bb975eedb9"
IDS = [
    ID,
    "5ac106cd-45ef-a26f-2058-f382f20c64db",
    "9f6e4612-433b-aea9-1683-3db7aee90848",
    "2b555f97-46bb-5949-3531-979f5bc817f0",
]


class Provider:
    rejected = None
    subject = SUBJECT
    next_refresh = "initial-secret"
    price = 1700

    def __init__(self):
        self.calls = []
        self.revoked = []

    def __call__(self, r):
        self.calls.append(r.url.path)
        form = parse_qs(r.content.decode())
        if r.url.path == "/token":
            assert r.url.host == "auth.riotgames.com"
            assert r.headers["authorization"].startswith("Basic ")
            if form["grant_type"] == ["authorization_code"]:
                assert form["code"] == ["sample-code"]
                digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
                assert self.challenge == base64.urlsafe_b64encode(
                    digest
                ).decode().rstrip("=")
            else:
                assert form["refresh_token"] == [self.next_refresh]
                self.next_refresh += "-rotated"
            return httpx.Response(
                200,
                json={
                    "access_token": "sample-access",
                    "refresh_token": self.next_refresh,
                },
            )
        if r.url.path == "/revoke":
            self.revoked.append(form["token"][0])
            return httpx.Response(200)
        assert r.headers["authorization"] == "Bearer sample-access"
        if r.url.path == "/userinfo":
            return httpx.Response(200, json={"sub": self.subject})
        if str(r.url) == riot.ENTITLEMENTS:
            return httpx.Response(
                200, json={"entitlements_token": "sample-entitlement"}
            )
        assert str(r.url) == f"https://pd.eu.a.pvp.net/store/v3/storefront/{SUBJECT}"
        assert r.method == "POST"
        assert r.headers["x-riot-entitlements-jwt"] == "sample-entitlement"
        if self.rejected == "timeout":
            raise httpx.ReadTimeout("test")
        if self.rejected:
            return httpx.Response(
                self.rejected, json={}, headers={"Retry-After": "120"}
            )
        return httpx.Response(
            200,
            json={
                "SkinsPanelLayout": {
                    "SingleItemStoreOffers": [
                        {"OfferID": i, "Cost": {VP: self.price}} for i in reversed(IDS)
                    ],
                    "SingleItemOffers": IDS,
                    "SingleItemOffersRemainingDurationInSeconds": 600,
                }
            },
        )


@pytest.fixture
def provider(client, monkeypatch):
    cfg = riot.Config(
        "registered",
        "test-secret",
        "https://example.com/riot/callback",
        "test_bot",
        Fernet(Fernet.generate_key()),
    )
    p = Provider()
    monkeypatch.setattr(
        main, "links", linking.Links(cfg, main.db, httpx.MockTransport(p))
    )
    return p


def begin(client, provider):
    result = client.post("/api/riot/begin?shard=eu", headers=headers(10))
    url = urlsplit(result.json()["url"])
    assert url.netloc == "auth.riotgames.com"
    params = parse_qs(url.query)
    assert params["redirect_uri"] == ["https://example.com/riot/callback"]
    provider.challenge = params["code_challenge"][0]
    return {"state": params["state"][0], "code": "sample-code"}


def handoff(client, provider):
    params = begin(client, provider)
    result = client.get("/riot/callback", params=params, follow_redirects=False)
    assert result.status_code == 303
    link = result.headers["location"]
    assert link.startswith("https://t.me/test_bot?startapp=rso_")
    assert "sample-code" not in link
    assert (
        client.get("/riot/callback", params=params, follow_redirects=False).status_code
        == 400
    )
    return parse_qs(urlsplit(link).query)["startapp"][0]


def finish(client, provider):
    ticket = handoff(client, provider)
    return client.post("/api/riot/finish", headers=headers(10, param=ticket))


def me(client):
    return client.get("/api/me", headers=headers(10)).json()


def expire():
    with main.db() as conn:
        conn.execute("UPDATE daily SET expires=0")


def test_no_credentials(client):
    assert not me(client)["riot"]["enabled"]
    assert (
        client.post("/api/riot/begin?shard=eu", headers=headers(10)).status_code == 503
    )


def test_bound_ticket(client, provider):
    assert (
        client.post("/api/riot/begin?shard=bad", headers=headers(10)).status_code == 422
    )
    ticket = handoff(client, provider)
    assert (
        client.post("/api/riot/finish", headers=headers(20, param=ticket)).status_code
        == 409
    )
    assert client.post("/api/riot/finish", headers=headers(10)).status_code == 400
    assert not provider.calls
    signed = headers(10, param=ticket)
    assert client.post("/api/riot/finish", headers=signed).is_success
    assert client.post("/api/riot/finish", headers=signed).status_code == 409
    assert not client.get("/api/me", headers=headers(20)).json()["shop"]
    assert me(client)["source"] == "riot"
    with main.db() as conn:
        grant = conn.execute("SELECT grant FROM linked").fetchone()[0]
        assert b"initial-secret" not in grant and SUBJECT.encode() not in grant
        assert conn.execute("SELECT count(*) FROM pending").fetchone()[0] == 0


def test_expiry_and_consent(client, provider, monkeypatch):
    params = begin(client, provider)
    assert (
        client.get(
            "/riot/callback", params=params | {"error": "access_denied"}
        ).status_code
        == 400
    )
    assert client.get("/riot/callback", params=params).status_code == 400
    ticket = handoff(client, provider)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 121)
    assert (
        client.post("/api/riot/finish", headers=headers(10, param=ticket)).status_code
        == 409
    )
    assert not provider.calls


def test_rollover_cache_and_rotation(client, provider):
    assert finish(client, provider).is_success
    assert [o["id"] for o in me(client)["shop"]["offers"]] == IDS
    assert provider.calls.count("/token") == 1
    for new_price in [2375, 1775]:
        expire()
        provider.price = new_price
        assert me(client)["shop"]["offers"][0]["vp"] == new_price
    assert provider.calls.count("/token") == 3
    client.delete("/api/riot", headers=headers(10))
    assert provider.revoked == [provider.next_refresh]
    assert me(client)["shop"] is None


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (403, "denied"),
        (401, "reauth"),
        (429, "limited"),
        ("timeout", "unavailable"),
        (200, "format"),
    ],
)
def test_no_fake_data(client, provider, status, error):
    provider.rejected = status
    assert finish(client, provider).json() == {"detail": error}
    assert me(client)["shop"] is None
    assert not me(client)["riot"]["linked"]
    assert provider.revoked == [provider.next_refresh]


def test_retry_retains_rotated_refresh(client, provider, monkeypatch):
    finish(client, provider)
    expire()
    provider.rejected = 429
    assert me(client)["riot"]["error"] == "limited"
    assert not me(client)["shop"]
    assert provider.calls.count("/token") == 2
    provider.rejected = None
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 121)
    assert me(client)["shop"]
    assert provider.calls.count("/token") == 3


def test_wrong_owner_never_gets_new_store(client, provider):
    finish(client, provider)
    expire()
    provider.subject = "f073de91-f2f1-4f82-8087-983a45358758"
    result = me(client)
    assert not result["shop"] and result["riot"]["error"] == "reauth"
    assert not result["riot"]["linked"]


def test_delete_during_request(client, provider, monkeypatch):
    finish(client, provider)
    expire()
    original = riot.Client.daily

    def race(self, *args):
        assert me(client)["riot"]["error"] == "loading"
        main.unlink(10, forget_all=True)
        return original(self, *args)

    monkeypatch.setattr(riot.Client, "daily", race)
    assert me(client)["shop"] is None
    assert not me(client)["riot"]["linked"]


def test_denial_after_rollover_removes_expired_data(client, provider):
    assert finish(client, provider).is_success
    expire()
    provider.rejected = 403
    result = me(client)
    assert result["shop"] is None and result["source"] is None
    assert result["riot"]["error"] == "denied"
    assert not result["riot"]["linked"]
    assert provider.revoked == [provider.next_refresh]


def test_wrong_state_and_duplicate_begin(client, provider):
    first = begin(client, provider)
    second = begin(client, provider)
    for state in [first["state"], "invalid"]:
        reply = client.get(
            "/riot/callback",
            params={"state": state, "code": "code"},
            follow_redirects=False,
        )
        assert reply.status_code == 400
    assert not provider.calls
    assert (
        client.get("/riot/callback", params=second, follow_redirects=False).status_code
        == 303
    )


def chat(client, uid=10):
    data = {
        "message": {
            "chat": {"type": "private", "id": uid},
            "from": {"id": uid},
            "text": "/shop",
        }
    }
    auth = {"X-Telegram-Bot-Api-Secret-Token": telegram_api.webhook_secret(TOKEN)}
    return client.post("/telegram", json=data, headers=auth).json()


def test_chat_fetches_next_rotation_and_shares_cache(client, provider):
    assert finish(client, provider).is_success
    assert chat(client)["text"].count("1700 VP") == 4
    assert " VP" not in chat(client, uid=20)["text"]
    assert provider.calls.count("/token") == 1
    provider.price = 2175
    expire()
    result = chat(client)
    assert result["chat_id"] == 10
    assert result["text"].count("2175 VP") == 4
    assert "1700 VP" not in result["text"]
    assert [offer["vp"] for offer in me(client)["shop"]["offers"]] == [2175] * 4
    assert provider.calls.count("/token") == 2


def test_chat_never_serves_expired_prices(client, provider):
    finish(client, provider)
    expire()
    provider.rejected = 403
    assert chat(client)["text"] == telegram_api.ERROR_TEXT["denied"]
    assert not me(client)["shop"]


def test_ignore_legacy_import_even_for_linked_player(client, provider):
    finish(client, provider)
    with main.db() as conn:
        conn.execute("UPDATE daily SET source='api' WHERE uid=10")
    provider.price = 1775
    assert chat(client)["text"].count("1775 VP") == 4
    assert provider.calls.count("/token") == 2


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("/token", "client"),
        ("/userinfo", "identity"),
        ("/api/token/v1", "entitlements"),
    ],
)
def test_access_failure_stops_at_correct_stage(
    client, provider, path, reason, monkeypatch
):
    def intercept(req):
        if req.url.path == path:
            return httpx.Response(403, json={"error": "not_allowed"})
        return provider(req)

    monkeypatch.setattr(main.links, "transport", httpx.MockTransport(intercept))
    assert finish(client, provider).json() == {"detail": reason}
    assert not me(client)["shop"]
    assert not any("/store/" in call for call in provider.calls)


def test_missing_setup_returns_clear_disabled_state(client):
    assert chat(client)["text"] == telegram_api.ERROR_TEXT["disabled"]
    assert not client.get("/health").json()["riot_configured"]
    assert not me(client)["shop"]


def test_config_does_not_imply_access(client, provider):
    assert client.get("/health").json()["riot_configured"]
    assert not me(client)["riot"]["linked"]
    assert not me(client)["shop"]
    assert not provider.calls
