import hashlib
import hmac
import json
import os
import re
import time
from urllib.parse import parse_qsl

import httpx

from forwarded import STORE_URL
from shop import SKINS


def verify(raw: str, token: str) -> tuple[int, str]:
    """Verify Telegram Mini Apps initData and return the signed ID and Mini App start parameter."""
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
    return uid, fields.get("start_param", "")


def webhook_secret(token: str) -> str:
    return hmac.digest(token.encode(), b"telegram-webhook-v1", "sha256").hex()


def reply(uid, url, text, *, show_store=False):
    buttons = [[{"text": "Открыть Dropcheck", "web_app": {"url": url}}]]
    if show_store:
        buttons.append([{"text": "Магазин в VINFO ↗", "url": STORE_URL}])
    return {
        "method": "sendMessage",
        "chat_id": uid,
        "text": text,
        "reply_markup": {"inline_keyboard": buttons},
    }


def summary(daily, source):
    label = {"riot": "Riot", "api": "Внешний источник", "vinfo": "Пересылка VINFO"}[
        source
    ]
    items = [
        f"• {SKINS[item['id']]['name']} — {item['vp']} VP" for item in daily["offers"]
    ]
    return f"Магазин · {label}\n\n" + "\n".join(items)


def welcome(live):
    return (
        "Dropcheck · VALORANT\n\n"
        + (
            "Для проверки открой Mini App и выбери «Войти через Riot». Доступ зависит от разрешений Riot.\n\n"
            if live
            else "Прямой доступ Riot на этом сервере не настроен.\n\n"
        )
        + "Можно перенести предложения из VINFO Tracker. В его ежедневном магазине выбери «Отправить в Telegram» и перешли сюда оригинал с подписью. Это нужно повторять каждый день. Входом управляет VINFO.\n\n"
        "/shop — показать сохранённые предложения. Никогда не присылай пароли, коды и ссылки входа."
    )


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
