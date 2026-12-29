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
from app.scheduler import Notifier
from app.web import create_app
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
    assert "Вандал «Полярная сова»" in text and "1\u00a0775 VP" in text and "Ночной рынок" in text
    assert await service.due_users(time.time()) == []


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
async def web(service):
    app = create_app()
    app.state.service = service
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
