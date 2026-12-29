import time
from collections import deque

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.methods import DeleteMessage, DeleteWebhook, SendMessage
from aiogram.types import Chat, Message, Update, User

from app.bot import build_dispatcher, setup_bot
from app.riot.auth import RiotAuth
from scripts.check_riot import browser_login, check_shop, mobile_login
from tests.test_service import ME, link

URL = "https://app.example"
dispatcher = build_dispatcher(None, URL)


class RecordingSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent = deque()

    async def make_request(self, bot, method, timeout=None):  # noqa: ASYNC109
        self.sent.append(method)
        return True

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        yield b""


@pytest.fixture
def say(service):
    session = RecordingSession()
    bot = Bot("1:T", session=session, default=DefaultBotProperties(parse_mode="HTML"))

    async def _say(text, chat_type="private"):
        session.sent.clear()
        message = Message(
            message_id=1,
            date=int(time.time()),
            chat=Chat(id=ME, type=chat_type),
            from_user=User(id=ME, is_bot=False, first_name="T"),
            text=text,
        )
        await dispatcher.feed_update(bot, Update(update_id=1, message=message), service=service)
        return list(session.sent)

    return _say


async def test_start_opens_the_app(say):
    (reply,) = await say("/start")
    assert reply.reply_markup.inline_keyboard[0][0].web_app.url == URL


async def test_store_requires_account_then_shows_items(say, service, riot):
    (reply,) = await say("/store")
    assert "подключите аккаунт" in reply.text
    await link(service, riot)
    (reply,) = await say("/store")
    assert "Vandal «Жнец»: 1\u00a0775 VP" in reply.text


async def test_login_link_in_chat_is_deleted(say, service, riot):
    pasted = riot.login(await service.link_start(ME))
    deleted, reply = await say(pasted)
    assert isinstance(deleted, DeleteMessage) and isinstance(reply, SendMessage)
    assert "Снегирь#RU1 подключён" in reply.text
    assert (await service.profile(ME))["linked"]
    await say("/logout")
    assert not (await service.profile(ME))["linked"]


async def test_setup_removes_old_webhook():
    session = RecordingSession()
    await setup_bot(Bot("1:T", session=session), URL)
    assert isinstance(session.sent[0], DeleteWebhook)


async def test_groups_are_ignored(say):
    assert await say("/store", chat_type="group") == []


@pytest.mark.parametrize(("mode", "dpop"), [("code", True), ("code", False), ("implicit", False)])
async def test_check_script_browser(riot, mode, dpop):
    out, http = [], riot.client()
    auth = RiotAuth(http, mode=mode, dpop=dpop)
    session = await browser_login(auth, ask=lambda _: riot.login(out[0].split("\n\n")[1]), say=out.append)
    await check_shop(http, auth, session, None, say=out.append)
    text = "\n".join(out)
    assert "Vandal «Жнец»" in text and ("refresh-токену работает" in text) == (mode == "code")
    assert not any(t in text for t in [*riot.access_tokens, *riot.refresh_tokens])


async def test_check_script_mobile(riot):
    out, http = [], riot.client()
    auth = RiotAuth(http)

    def say(text):
        out.append(text)
        if "qrlogin" in text:
            riot.approve(text.split("\n\n")[1].strip())

    session = await mobile_login(auth, say=say, poll_s=0.01)
    await check_shop(http, auth, session, None, say=say)
    text = "\n".join(out)
    assert "без участия человека работает" in text and "Vandal «Жнец»" in text
    assert not riot.ssids  # проверочная сессия закрыта
