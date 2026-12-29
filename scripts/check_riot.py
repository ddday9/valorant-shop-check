"""Проверяет на живом аккаунте, что вход и магазин действительно работают.

Запуск: python -m scripts.check_riot
Токены на экран не выводятся и никуда не сохраняются.
"""

import argparse
import asyncio
import io
import sys
import tempfile
import time
from pathlib import Path

import segno

from app.catalog import Catalog
from app.http import build_http
from app.riot.auth import RiotAuth, RiotSession, parse_redirect
from app.riot.client import SHARDS, RiotClient
from app.riot.errors import LoginExpired, RegionUnknown, RiotError


async def mobile_login(auth: RiotAuth, say=print, poll_s: float = 3, wait_s: float = 300) -> RiotSession:
    login = await auth.mobile_begin()
    picture = io.StringIO()
    segno.make(login.url, error="l").terminal(picture, compact=True)
    say("Откройте Riot Mobile, нажмите кнопку сканера справа вверху и наведите на код:\n\n" + picture.getvalue())
    say("Или откройте эту ссылку на телефоне:\n\n" + login.url + "\n")
    say("Жду подтверждения, до пяти минут...")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        await asyncio.sleep(poll_s)
        if token := await auth.mobile_poll(login):
            session = await auth.mobile_finish(token)
            say("[ok] Вход подтверждён, Riot выдал сессию")
            return session
    raise LoginExpired("timeout")


async def browser_login(auth: RiotAuth, ask=input, say=print) -> RiotSession:
    url, pending = auth.begin()
    say("\n1. Откройте ссылку и войдите в аккаунт Riot:\n\n" + url + "\n")
    say("2. Браузер покажет, что страница не открывается. Это нормально.")
    say("   Если вместо этого сам Riot показал ошибку, просто нажмите Enter.")
    pasted = ask("3. Скопируйте адрес из адресной строки, вставьте сюда и нажмите Enter:\n> ")
    session = await auth.finish(parse_redirect(pasted), pending)
    say("[ok] Riot выдал токен")
    return session


async def check_shop(http, auth: RiotAuth, session: RiotSession, region: str | None, ask=input, say=print) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        catalog = Catalog(http, Path(tmp) / "catalog.json")
        riot = RiotClient(http, catalog.client_version)
        puuid, name = await riot.account(session)
        say(f"[ok] Аккаунт: {name}")
        if not region:
            try:
                region = await riot.region(session)
            except RegionUnknown:
                region = ask(f"Регион не определился. Введите один из {', '.join(SHARDS)}: ").strip()
        say(f"[ok] Регион: {region}")
        store = await catalog.describe(await riot.storefront(session, puuid, region))
        say("[ok] Магазин:")
        for item in store["skins"]:
            say(f"       {item['name']}: {item['price']} VP")
        if session.refresh_token:
            session = await auth.refresh(session)
            await riot.storefront(session, puuid, region)
            say("[ok] Обновление по refresh-токену работает")
        if session.cookies:
            session.refresh_token = None
            session = await auth.refresh(session)
            await riot.storefront(session, puuid, region)
            say("[ok] Повторный вход без участия человека работает")
            await auth.logout(session)


# От лучшего варианта к запасному: название, режим, DPoP, вход через Riot Mobile
VARIANTS = [
    ("вход через Riot Mobile", "code", True, True),
    ("вход в браузере с автообновлением и защитой DPoP", "code", True, False),
    ("вход в браузере с автообновлением без DPoP", "code", False, False),
    ("вход в браузере без автообновления", "implicit", False, False),
]


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", choices=sorted(SHARDS), help="задать регион вручную")
    region = parser.parse_args().region
    async with build_http() as http:
        for title, mode, dpop, mobile in VARIANTS:
            print(f"\n=== Проверяю: {title} ===\n")
            auth = RiotAuth(http, mode=mode, dpop=dpop)
            try:
                session = await (mobile_login(auth) if mobile else browser_login(auth))
                await check_shop(http, auth, session, region)
            except RiotError as exc:
                print(f"[--] Не сработало: {type(exc).__name__}: {exc}")
                if input("Попробовать следующий вариант? [Enter — да, n — нет] ").strip().lower() == "n":
                    return 1
                continue
            print("\nСпособ работает. Запишите в файл .env:\n")
            print(f"RIOT_AUTH_MODE={mode}\nRIOT_DPOP={'true' if dpop else 'false'}")
            return 0
    print("\nНи один вариант не сработал. Пришлите строки [--] — по ним видно, на каком шаге отказ.")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
