import hashlib
import hmac
import json
import os
import re
import time
from urllib.parse import parse_qsl

import httpx


def verify(raw: str, token: str) -> int:
    """Verify Telegram Mini Apps initData and return the signed Telegram ID."""
    pairs = parse_qsl(
        raw, strict_parsing=True, keep_blank_values=True, max_num_fields=32
    )
    fields = dict(pairs)
    if len(fields) != len(pairs) or not token:
        raise ValueError
    signature = fields.pop("hash")
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.digest(b"WebAppData", token.encode(), "sha256")
    expected = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise ValueError
    if not -30 <= time.time() - int(fields["auth_date"]) <= 3600:
        raise ValueError
    uid = json.loads(fields["user"])["id"]
    if type(uid) is not int or not 0 < uid < 2**63:
        raise ValueError
    return uid


def webhook_secret(token: str) -> str:
    return hmac.digest(token.encode(), b"telegram-webhook-v1", "sha256").hex()


def reply(update: dict, url: str) -> dict:
    msg = update.get("message") or {}
    chat = msg.get("chat", {})
    command = (msg.get("text") or "").split("@")[0].split(" ")[0]
    if chat.get("type") != "private" or command not in ("/start", "/shop", "/help"):
        return {}
    return {
        "method": "sendMessage",
        "chat_id": chat["id"],
        "text": (
            "Dropcheck · VALORANT\n\n"
            "Открой каталог и сохрани любимые скины. Для личного магазина нужен "
            "внешний источник предложений. Без него доступен только пример.\n\n"
            "Не отправляй боту данные входа в Riot."
        ),
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "Открыть Dropcheck", "web_app": {"url": url}}]
            ]
        },
    }


def setup():
    token = os.environ["BOT_TOKEN"]
    domain = os.environ["DOMAIN"]
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", domain) or not token:
        raise SystemExit("Check DOMAIN and BOT_TOKEN")
    url = f"https://{domain}/"
    actions = {
        "setChatMenuButton": {
            "menu_button": {
                "type": "web_app",
                "text": "Магазин",
                "web_app": {"url": url},
            },
        },
        "setMyCommands": {
            "commands": [
                {"command": "shop", "description": "Открыть магазин"},
                {"command": "help", "description": "Как это работает"},
            ]
        },
        "setWebhook": {
            "url": url + "telegram",
            "secret_token": webhook_secret(token),
            "allowed_updates": ["message"],
        },
    }
    for method, payload in actions.items():
        try:
            result = httpx.post(
                f"https://api.telegram.org/bot{token}/{method}",
                json=payload,
                timeout=20,
            )
            if result.is_success and result.json()["ok"]:
                print(method, "OK")
                continue
        except (httpx.HTTPError, ValueError, KeyError):
            pass
        raise SystemExit(f"{method} failed. Check the token, DNS and HTTPS.")


if __name__ == "__main__":
    setup()
