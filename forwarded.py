"""Read the caption of a Telegram forward. No photo download, login or bot-to-bot calls."""

import json
import re
import unicodedata

from catalog import ENGLISH
from shop import SKINS, Snapshot

STORE_URL = "https://t.me/vinfotracker_bot/store"
ORIGINS = {"vinfotracker_bot", "vinfo_app"}


def normalize(name):
    name = unicodedata.normalize("NFKC", name).casefold().replace("ё", "е")
    return "".join(c for c in name if c.isalnum())


def aliases():
    names = {}
    english = json.loads(ENGLISH.read_text(encoding="utf-8"))
    for uid, skin in SKINS.items():
        weapon, _, collection = skin["name"].partition('"')
        for label in (skin["name"], collection + weapon, english.get(uid, "")):
            key = normalize(label)
            if key:
                names.setdefault(key, set()).add(uid)
    return {key: next(iter(ids)) for key, ids in names.items() if len(ids) == 1}


NAMES = aliases()
PRICE = re.compile(
    r"(.+?)\s*[-–—:·|•−]\s*[^\w]*?([0-9]{1,2}\s?[0-9]{3}|[0-9]{3})\s*(?:vp|вп|Ⓥ)?[^\w]*",
    re.IGNORECASE,
)
COUNTDOWN = re.compile(
    r"(?:осталось|remaining|time left)\s*:?\s*(\d{1,2}):([0-5]\d):([0-5]\d)",
    re.IGNORECASE,
)


class BadForward(ValueError):
    pass


def parse(msg, now):
    origin = msg["forward_origin"]
    author = origin.get("sender_user", {})
    if (
        origin.get("type") != "user"
        or not author.get("is_bot")
        or author.get("username", "").lower() not in ORIGINS
    ):
        raise BadForward(
            "Нужна пересылка из VINFO Tracker с видимым автором. Открой ежедневный магазин и выбери «Отправить в Telegram»."
        )
    captured = origin.get("date")
    if type(captured) is not int or not 0 < captured <= now + 30:
        raise BadForward("Не удалось проверить дату оригинала.")
    # Do not extend lifetime by forwarding yesterday's photo again.
    expires = (captured // 86400 + 1) * 86400
    caption = msg.get("caption") or msg.get("text") or ""
    if timer := COUNTDOWN.search(caption):
        h, m, s = map(int, timer.groups())
        expires = min(expires, captured + h * 3600 + m * 60 + s)
    if expires <= now or expires > now + 86400:
        raise BadForward("Срок этих предложений истёк. Пришли сегодняшнее сообщение.")
    rows = []
    for line in caption.splitlines():
        if len(line) <= 160 and (match := PRICE.fullmatch(line.strip())):
            name, price = match.groups()
            uid = NAMES.get(normalize(name))
            rows.append({"id": uid, "vp": int("".join(price.split()))})
    if (
        len(rows) != 4
        or len({o["id"] for o in rows}) != 4
        or not all(o["id"] and o["vp"] for o in rows)
    ):
        raise BadForward(
            "Не удалось найти четыре разных скина и цены. Перешли сообщение ежедневного магазина целиком вместе с подписью."
        )
    return captured, Snapshot(expires_at=expires, offers=rows)
