import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import telegram_api

TOKEN = "123456:test-only"
ID = "636c1f83-44f7-6bc4-0b24-88a1beb66c2d"


def headers(uid, age=0, param=None):
    data = {
        "auth_date": str(int(time.time()) - age),
        "query_id": "xx+yy",
        "user": json.dumps({"id": uid, "first_name": "Тест"}),
    }
    if param:
        data["start_param"] = param
    message = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    return {"Authorization": "tma " + urlencode(data)}


# Transcribed from the public example, https://t.me/valorant_info/26233.
CAPTION = """Ваши предложения в магазине (player#tag):
Aristocrat Stinger - 1275 ◉
MK.VII Liberty Combat Knife - 2550 ◉
RGX 11z Pro Operator - 2175 ◉
Nunca Olvidados Bulldog - 1275 ◉
Осталось: 13 ч."""
RUSSIAN = """Stinger «Аристократ» — 1 275 VP
Боевой нож "MK.VII Либерти" — 2550
Operator "RGX 11z Pro" — 2175
Bulldog «Праздник мёртвых» — 1 275 VP"""


def forward(client, uid, caption=CAPTION, author="vinfotracker_bot", age=0):
    auth = {"X-Telegram-Bot-Api-Secret-Token": telegram_api.webhook_secret(TOKEN)}
    return client.post(
        "/telegram",
        headers=auth,
        json={
            "message": {
                "chat": {"type": "private", "id": uid},
                "from": {"id": uid},
                "forward_origin": {
                    "type": "user",
                    "date": int(time.time()) - age,
                    "sender_user": {"username": author, "is_bot": True},
                },
                "caption": caption,
            }
        },
    ).json()
