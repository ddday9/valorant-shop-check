"""Вход через Riot Mobile: подтвердил в приложении — магазин открывается, дальше всё само."""

import asyncio

import httpx
import pytest

from app.http import build_http
from app.riot.errors import RiotUnavailable, SessionExpired
from tests.test_service import ME, expire_session

TOKEN = "POST auth.riotgames.com/token"


async def login(service, riot, tg_id=ME):
    started = await service.mobile.start(tg_id, "Asia/Novosibirsk")
    riot.approve(started["url"])
    await service.mobile._attempts[tg_id].task
    return service.mobile.status(tg_id)


@pytest.mark.parametrize(("mode", "dpop", "code_flow"), [("code", True, True), ("code", True, False), ("implicit", False, True)])
async def test_approve_once_then_just_open(make_service, riot, mode, dpop, code_flow):
    """Работает и тогда, когда Riot не отдаёт refresh-токен: хватает сессии."""
    riot.code_flow = code_flow
    service = make_service(mode=mode, dpop=dpop)
    assert (await login(service, riot))["status"] == "done"
    profile = await service.profile(ME)
    assert profile["name"] == "Снегирь#RU1" and profile["region"] == "eu" and profile["notify"]["tz"] == "Asia/Novosibirsk"
    for _ in range(5):
        assert len((await service.store(ME))["skins"]) == 4
        riot.expire_access()
        await expire_session(service)
    assert len((await service.store(ME))["skins"]) == 4


async def test_revoked_refresh_token_is_replaced_silently(service, riot):
    await login(service, riot)
    await service.store(ME)
    for _ in range(2):
        await expire_session(service)
        riot.refresh_tokens.clear()
        assert len((await service.store(ME))["skins"]) == 4
    assert (await service.profile(ME))["active"]


async def test_login_is_needed_only_when_riot_closed_everything(service, riot):
    await login(service, riot)
    await expire_session(service)
    riot.refresh_tokens.clear()
    riot.ssids.clear()
    with pytest.raises(SessionExpired):
        await service.store(ME)
    assert not (await service.profile(ME))["active"]


async def test_new_cookies_survive_a_failure(service, riot):
    """Riot выдал новые cookies, а обмен кода сорвался: старые уже не действуют, новые должны сохраниться."""
    await login(service, riot)
    await expire_session(service)
    riot.refresh_tokens.clear()
    real = riot._token
    riot._token = lambda req: httpx.Response(503) if b"authorization_code" in req.content else real(req)
    real_login, seen = riot.login, []

    def broken_login(url):
        seen.append(url)
        return "https://example.com/" if "response_type=token" in url else real_login(url)

    riot.login = broken_login
    with pytest.raises(RiotUnavailable):
        await service.store(ME)
    assert len(seen) == 2
    riot._token, riot.login = real, real_login
    assert len((await service.store(ME))["skins"]) == 4


async def test_two_people_do_not_mix(service, riot):
    await asyncio.gather(login(service, riot, 1), login(service, riot, 2))
    for _ in range(3):
        await asyncio.gather(expire_session(service, 1), expire_session(service, 2))
        riot.refresh_tokens.clear()
        await asyncio.gather(service.store(1), service.store(2))
    assert len(riot.ssids) == 2


async def test_shared_client_never_stores_cookies(riot):
    http = build_http(httpx.MockTransport(lambda r: httpx.Response(200, headers={"Set-Cookie": "ssid=1; Path=/"})))
    await http.get("https://auth.riotgames.com/userinfo")
    assert not http.cookies.jar and "Cookie" not in http.build_request("GET", "https://auth.riotgames.com/x").headers


async def test_not_approved_in_time(service, riot):
    await service.mobile.start(ME, "")
    assert service.mobile.status(ME)["status"] == "waiting"
    await service.mobile._attempts[ME].task
    assert service.mobile.status(ME)["status"] == "expired"
    assert await service.profile(ME) == {"linked": False}


async def test_second_attempt_replaces_first(service, riot):
    first = await service.mobile.start(ME, "")
    second = await service.mobile.start(ME, "")
    assert first["url"] != second["url"]
    riot.approve(first["url"])
    await asyncio.sleep(0.05)
    assert service.mobile.status(ME)["status"] == "waiting"
    riot.approve(second["url"])
    await service.mobile._attempts[ME].task
    assert service.mobile.status(ME)["status"] == "done"


async def test_short_outage_while_waiting(service, riot):
    started = await service.mobile.start(ME, "")
    riot.down = True
    await asyncio.sleep(0.05)
    riot.down = False
    riot.approve(started["url"])
    await service.mobile._attempts[ME].task
    assert service.mobile.status(ME)["status"] == "done"


async def test_unlink_closes_riot_session(service, riot):
    await login(service, riot)
    assert riot.ssids
    await service.unlink(ME)
    assert not riot.ssids


async def test_http_endpoints(web, riot, service):
    from tests.test_notifier_and_web import init_data

    auth = init_data()
    assert (await web.get("/api/link/mobile", headers=auth)).json()["status"] == "expired"
    started = (await web.post("/api/link/mobile", headers=auth, json={"tz": "Asia/Novosibirsk"})).json()
    assert started["url"].startswith("https://qrlogin.riotgames.com/riotmobile?")
    assert len(started["qr"]) == len(started["qr"][0]) and set("".join(started["qr"])) == {"0", "1"}
    assert (await web.get("/api/link/mobile", headers=init_data(7))).json()["status"] == "expired"
    riot.approve(started["url"])
    await service.mobile._attempts[ME].task
    assert (await web.get("/api/link/mobile", headers=auth)).json()["status"] == "done"
    assert len((await web.get("/api/store", headers=auth)).json()["skins"]) == 4
