import asyncio
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import httpx
import pytest
from aiogram.exceptions import TelegramForbiddenError

from app.config import Settings, get_settings
from app.images import Images
from app.scheduler import Notifier
from app.web import create_app
from scripts.fake_riot import BROKEN_ICON, PLACEHOLDER, PNG, SKINS, skin_id
from tests.test_service import ME, expire_session, link

TOKEN = "123456:TEST"
TOMORROW = 86400


@pytest.fixture
async def notifier(service, riot):
    await link(service, riot)
    await service.set_notify(ME, True, 10, "Asia/Novosibirsk")
    return Notifier(AsyncMock(), service, "https://app.example")


async def test_daily_message(notifier, service):
    await notifier.tick(time.time() + TOMORROW)
    notifier._bot.send_message.assert_awaited_once()
    text = notifier._bot.send_message.await_args.args[1]
    assert "Vandal «Жнец»" in text and "1\u00a0775 VP" in text and "Ночной рынок" in text
    assert await service.due_users(time.time()) == []


async def test_favorite_in_store_is_highlighted(notifier, service):
    await service.set_favorite(ME, skin_id(1), True)
    await notifier.tick(time.time() + TOMORROW)
    text = notifier._bot.send_message.await_args.args[1]
    assert "скин из избранного" in text and "❤️ Operator «Древнее пламя»" in text


async def test_expired_session_is_reported_once(notifier, service, riot):
    await expire_session(service)
    riot.blocked = True
    await notifier.tick(time.time() + TOMORROW)
    await notifier.tick(time.time() + 2 * TOMORROW)
    notifier._bot.send_message.assert_awaited_once()
    assert "Войдите" in notifier._bot.send_message.await_args.args[1]


async def test_outage_is_retried_silently(notifier, service, riot):
    await expire_session(service)
    riot.down = True
    await notifier.tick(time.time() + TOMORROW)
    notifier._bot.send_message.assert_not_awaited()
    riot.down = False
    await notifier.tick(time.time() + 16 * 60)
    notifier._bot.send_message.assert_awaited_once()


async def test_stopped_bot_disables_messages(notifier, service):
    notifier._bot.send_message.side_effect = TelegramForbiddenError(None, "blocked")
    await notifier.tick(time.time() + TOMORROW)
    assert (await service.profile(ME))["notify"]["enabled"] is False


def init_data(user_id=ME, token=TOKEN, age=0):
    fields = {"auth_date": str(int(time.time()) - age), "user": json.dumps({"id": user_id, "first_name": "T"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return {"Authorization": "tma " + urlencode(fields)}


@pytest.fixture
async def web(service, riot, tmp_path):
    app = create_app()
    app.state.service = service
    app.state.catalog = service._catalog
    app.state.images = Images(riot.client(), service._catalog, tmp_path / "images")
    app.dependency_overrides[get_settings] = lambda: Settings(
        bot_token=TOKEN, data_key="x", public_url="https://app.example", _env_file=None
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t") as client:
        yield client


async def test_full_path_through_http(web, riot):
    auth = init_data()
    assert (await web.get("/api/me", headers=auth)).json() == {"linked": False}
    assert (await web.get("/api/store", headers=auth)).json()["error"] == "not_linked"
    url = (await web.post("/api/link/start", headers=auth)).json()["url"]
    body = {"url": riot.login(url), "tz": "Asia/Novosibirsk"}
    me = (await web.post("/api/link/finish", headers=auth, json=body)).json()
    assert me["linked"] and me["notify"]["tz"] == "Asia/Novosibirsk"
    assert len((await web.get("/api/store", headers=auth)).json()["skins"]) == 4
    assert (await web.get("/api/me", headers=init_data(7))).json() == {"linked": False}
    assert (await web.delete("/api/account", headers=auth)).json() == {"linked": False}


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "tma x"}, init_data(token="1:OTHER"), init_data(age=90_000)]
)
async def test_unsigned_requests_are_rejected(web, headers):
    assert (await web.get("/api/me", headers=headers)).status_code == 401


async def test_login_attempts_are_limited(web):
    codes = [
        (await web.post("/api/link/finish", headers=init_data(), json={"url": "x"})).status_code
        for _ in range(12)
    ]
    assert codes[:10] == [400] * 10 and codes[10:] == [429] * 2


async def test_catalog_and_favorites(web):
    skins = (await web.get("/api/catalog", headers=init_data())).json()
    assert len(skins) == 10 and skins[0]["name"] == "Vandal «Жнец»"
    path = f"/api/favorites/{skins[0]['id'].upper()}"
    assert (await web.put(path, headers=init_data())).json() == [skins[0]["id"]]
    assert (await web.get("/api/favorites", headers=init_data())).json() == [skins[0]["id"]]
    assert (await web.delete(path, headers=init_data())).json() == []
    assert (await web.get("/api/catalog")).status_code == 401


async def test_images_are_downloaded_once(web, riot):
    url = f"/img/skin/{skin_id(0)}/2.png"
    replies = await asyncio.gather(*(web.get(url) for _ in range(5)))
    assert all(r.status_code == 200 and r.content == PNG for r in replies)
    assert "max-age" in replies[0].headers["cache-control"]
    source = "GET media.valorant-api.com/weaponskinchromas/db4461e5-40dd-1173-3b64-e5836f92f4dd/fullrender.png"
    assert riot.calls.count(source) == 1


async def test_only_catalog_images_are_served(web, riot):
    unknown = "00000000-0000-0000-0000-000000000000"
    for path in (f"skin/{unknown}/0", f"skin/{skin_id(0)}/9", f"bundle/{skin_id(0)}/0"):
        assert (await web.get(f"/img/{path}.png")).status_code == 404
    assert (await web.get("/img/skin/..%2F..%2Fapp/0.png")).status_code in (404, 422)
    riot.down = True
    assert (await web.get(f"/img/skin/{skin_id(1)}/0.png")).status_code == 404
    riot.down = False
    assert (await web.get(f"/img/skin/{skin_id(1)}/0.png")).status_code == 200


async def test_placeholder_is_replaced_with_real_image(web):
    broken = next(i for i, skin in enumerate(SKINS) if skin[1] == BROKEN_ICON)
    assert (await web.get(f"/img/skin/{skin_id(broken)}/0.png")).content == PNG


async def test_square_image_is_used_when_nothing_else(service, riot, tmp_path):
    images = Images(riot.client(), service._catalog, tmp_path / "x")
    assert await images._download([f"https://media.valorant-api.com/weaponskins/{BROKEN_ICON}/a.png"], tmp_path / "a.png")
    assert (tmp_path / "a.png").read_bytes() == PLACEHOLDER
