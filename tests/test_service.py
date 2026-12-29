import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.catalog import pretty
from app.db import User
from app.riot.auth import parse_redirect
from app.riot.client import parse_storefront
from app.riot.errors import (
    LoginFailed,
    RegionUnknown,
    RiotUnavailable,
    SessionExpired,
    ShopNotFound,
)
from app.service import NotLinked, UnknownSkin, next_notification
from scripts.fake_riot import skin_id

ME = 1001


async def link(service, riot, tg_id=ME, tz="Asia/Novosibirsk"):
    return await service.link_finish(tg_id, riot.login(await service.link_start(tg_id)), tz)


async def expire_session(service, tg_id=ME):
    """Состаривает access-токен и кэш магазина, как это происходит на следующий день."""
    async with service.sessions.begin() as db:
        user = await db.get(User, tg_id)
        data = service._box.open(user.session_enc)
        data["expires_at"] = 0
        user.session_enc = service._box.seal(data)
        if user.store:
            user.store = {**user.store, "skins_expire_at": 0}


@pytest.mark.parametrize("dpop", [True, False])
async def test_login_and_store(make_service, riot, dpop):
    service = make_service(dpop=dpop)
    profile = await link(service, riot)
    assert profile["name"] == "Снегирь#RU1" and profile["region"] == "eu" and profile["active"]
    store = await service.store(ME)
    assert [s["price"] for s in store["skins"]] == [1775, 2475, 1775, 2175]
    assert store["skins"][0]["name"] == "Vandal «Жнец»"
    assert store["skins"][0]["tier"] == {"key": "premium", "name": "Премиальное издание"}
    assert store["skins"][0]["variants"] == ["Базовый", "Красный", "Черный", "Белый"]
    assert store["skins"][1]["variants"] == ["Базовый"]
    assert store["night_market"]["items"][0]["price"] == 2236
    assert store["bundles"][0]["price"] == 7100
    assert store["wallet"]["vp"] == 2350


async def test_dpop_scheme_is_used_when_bearer_is_rejected(service, riot):
    riot.require_dpop_scheme = True
    await link(service, riot)
    assert len((await service.store(ME))["skins"]) == 4


async def test_store_is_cached_until_reset(service, riot):
    await link(service, riot)
    await service.store(ME)
    before = len(riot.calls)
    await service.store(ME)
    assert len(riot.calls) == before
    await service.store(ME, force=True)
    assert len(riot.calls) > before


async def test_force_respects_cooldown(make_service, riot):
    service = make_service(cooldown_s=60)
    await link(service, riot)
    await service.store(ME)
    before = len(riot.calls)
    await service.store(ME, force=True)
    assert len(riot.calls) == before


async def test_next_day_refreshes_without_login(service, riot):
    await link(service, riot)
    for _ in range(5):
        await service.store(ME)
        riot.expire_access()
        await expire_session(service)
    assert len((await service.store(ME))["skins"]) == 4
    assert riot.calls.count("POST auth.riotgames.com/token") == 6


async def test_early_revoked_access_token_is_refreshed(service, riot):
    await link(service, riot)
    riot.expire_access()
    assert len((await service.store(ME))["skins"]) == 4


async def test_parallel_requests_use_refresh_token_once(service, riot):
    await link(service, riot)
    await service.store(ME)
    await expire_session(service)
    results = await asyncio.gather(*(service.store(ME) for _ in range(10)))
    assert len(results) == 10
    assert riot.calls.count("POST auth.riotgames.com/token") == 2


async def test_revoked_session_asks_to_login_again(service, riot):
    await link(service, riot)
    await expire_session(service)
    riot.blocked = True
    with pytest.raises(SessionExpired):
        await service.store(ME)
    assert (await service.profile(ME))["active"] is False
    riot.blocked = False
    await link(service, riot)
    assert len((await service.store(ME))["skins"]) == 4


async def test_outage_keeps_session(service, riot):
    await link(service, riot)
    await expire_session(service)
    riot.down = True
    with pytest.raises(RiotUnavailable):
        await service.store(ME)
    riot.down = False
    assert len((await service.store(ME))["skins"]) == 4


async def test_implicit_mode_needs_login_after_expiry(make_service, riot):
    service = make_service(mode="implicit")
    await link(service, riot)
    assert len((await service.store(ME))["skins"]) == 4
    await expire_session(service)
    with pytest.raises(SessionExpired):
        await service.store(ME)


async def test_manual_region(service, riot):
    riot.region = None
    assert (await link(service, riot))["region"] is None
    with pytest.raises(RegionUnknown):
        await service.store(ME)
    await service.set_region(ME, "ap")
    with pytest.raises(ShopNotFound):
        await service.store(ME)
    await service.set_region(ME, "eu")
    assert len((await service.store(ME))["skins"]) == 4


async def test_link_belongs_to_the_user_who_started_it(service, riot):
    url = riot.login(await service.link_start(ME))
    with pytest.raises(LoginFailed):
        await service.link_finish(2002, url)
    await service.link_finish(ME, url)
    with pytest.raises(LoginFailed):
        await service.link_finish(ME, url)


async def test_favorites(service, riot):
    await link(service, riot)
    vandal, knife = skin_id(0), skin_id(4)
    assert await service.set_favorite(ME, vandal, True) == [vandal]
    assert await service.set_favorite(ME, vandal, True) == [vandal]
    assert set(await service.set_favorite(ME, knife, True)) == {vandal, knife}
    store = await service.store(ME)
    assert [s["favorite"] for s in store["skins"]] == [True, False, False, False]
    assert store["night_market"]["items"][0]["favorite"] is True
    assert await service.set_favorite(ME, vandal, False) == [knife]
    assert await service.favorites(2002) == []
    with pytest.raises(UnknownSkin):
        await service.set_favorite(ME, "00000000-0000-0000-0000-000000000000", True)


@pytest.mark.parametrize(
    ("raw", "nice"),
    [
        ('Vandal "Жнец"', "Vandal «Жнец»"),
        ("Ares ''Небесная свинка''", "Ares «Небесная свинка»"),
        ('Vandal "K/TAC"', "Vandal «K/TAC»"),
        ("Yoru's Stylish Comb", "Yoru's Stylish Comb"),
    ],
)
def test_names(raw, nice):
    assert pretty(raw) == nice


async def test_unlink_removes_everything(service, riot):
    await link(service, riot)
    await service.set_favorite(ME, skin_id(0), True)
    await service.unlink(ME)
    assert await service.favorites(ME) == []
    assert await service.profile(ME) == {"linked": False}
    with pytest.raises(NotLinked):
        await service.store(ME)


async def test_tokens_are_not_stored_in_plain_text(service, riot, tmp_path):
    await link(service, riot)
    await service.store(ME)
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("t.db*"))
    secrets = [*riot.access_tokens, *riot.refresh_tokens]
    assert secrets and not any(s.encode() in raw for s in secrets)


@pytest.mark.parametrize(
    "text",
    [
        "https://evil.example/redirect?code=1",
        "http://localhost.evil.example/redirect?code=1",
        "http://localhost/redirect",
        "http://localhost/redirect?error=access_denied",
        "привет",
        "http://[bad",
    ],
)
def test_bad_links_are_rejected(text):
    with pytest.raises(LoginFailed):
        parse_redirect(text)


@pytest.mark.parametrize("prefix", ["http://localhost/redirect", "localhost/redirect", " <http://localhost/redirect"])
def test_link_formats(prefix):
    assert parse_redirect(prefix + "?code=abc&state=s ")["code"] == "abc"


def test_parses_real_captured_response():
    """Настоящий ответ Riot из документации techchrism/valorant-api-docs (лицензия MIT).

    Идентификаторы в образце обезличены, структура сохранена.
    """
    raw = json.loads((Path(__file__).parent / "fixtures/storefront_real.json").read_text())
    store = parse_storefront(raw, now=0)
    assert len(store["skins"]) == 4
    assert all(s["price"] and s["price"] > 0 for s in store["skins"])
    assert 0 < store["skins_expire_at"] <= 86400
    assert store["night_market"] is None
    assert store["bundles"] and all(b["price"] for b in store["bundles"])


def test_next_notification_uses_local_time():
    now = datetime(2026, 12, 29, 2, 59, tzinfo=UTC)  # 09:59 в Новосибирске
    assert next_notification(10, "Asia/Novosibirsk", now) == datetime(2026, 12, 29, 3, tzinfo=UTC).timestamp()
    now = datetime(2026, 12, 29, 3, 0, tzinfo=UTC)
    assert next_notification(10, "Asia/Novosibirsk", now) == datetime(2026, 12, 30, 3, tzinfo=UTC).timestamp()


async def test_due_users(service, riot):
    await link(service, riot)
    await service.set_notify(ME, True, 10, "Asia/Novosibirsk")
    assert await service.due_users(time.time()) == []
    assert [u.tg_id for u in await service.due_users(time.time() + 86400)] == [ME]
