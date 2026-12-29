import hashlib
import hmac
import json
import os
import re
import time
from urllib.parse import parse_qsl

import httpx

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


ERROR_TEXT = {
    "client": "Сервер не смог подтвердить регистрацию приложения в Riot.",
    "identity": "Riot не подтвердил идентификатор игрока.",
    "entitlements": "Вход выполнен, но Riot не выдал разрешение на игровые данные.",
    "reauth": "Сессия истекла. Открой Dropcheck и снова войди через Riot.",
    "denied": "Riot не предоставил этому приложению доступ к магазину.",
    "limited": "Riot ограничил запросы. Попробуй позже.",
    "unavailable": "Сервис Riot временно недоступен.",
    "format": "Не удалось распознать предложения Riot.",
    "loading": "Магазин обновляется. Открой Dropcheck, чтобы увидеть результат.",
    "disabled": "Вход через Riot на этом сервере не настроен. Получить предложения пока нельзя.",
}


def reply(uid, url, text):
    return {
        "method": "sendMessage",
        "chat_id": uid,
        "text": text,
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "Открыть Dropcheck", "web_app": {"url": url}}]
            ]
        },
    }


def summary(daily):
    items = [
        f"• {SKINS[item['id']]['name']} — {item['vp']} VP" for item in daily["offers"]
    ]
    minutes = max(0, (daily["expires_at"] - int(time.time())) // 60)
    remaining = f"{minutes // 60} ч {minutes % 60} мин" if minutes else "меньше минуты"
    return (
        "Магазин VALORANT\n\n" + "\n".join(items) + f"\n\nДо обновления — {remaining}."
    )


def welcome(live):
    instruction = (
        "Открой Dropcheck, выбери регион и войди на сайте Riot. Доступ к магазину зависит от разрешений Riot."
        if live
        else ERROR_TEXT["disabled"]
    )
    return f"Dropcheck · VALORANT\n\n{instruction}\n\n/shop — проверить магазин. Никогда не присылай пароли, коды и ссылки входа."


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
