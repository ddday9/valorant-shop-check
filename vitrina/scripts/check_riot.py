"""Проверяет на живом аккаунте, что магазин действительно можно получить.

Запуск: python -m scripts.check_riot
Токены на экран не выводятся и никуда не сохраняются.
"""

import argparse
import asyncio
import sys
import tempfile
import webbrowser
from pathlib import Path

from app.catalog import Catalog
from app.main import build_http
from app.riot.auth import RiotAuth, parse_redirect
from app.riot.client import SHARDS, RiotClient
from app.riot.errors import RegionUnknown, RiotError

# От лучшего варианта к запасному
VARIANTS = [
    ("code", True, "вход с автообновлением и защитой DPoP"),
    ("code", False, "вход с автообновлением без DPoP"),
    ("implicit", False, "короткий вход без автообновления"),
]


async def try_variant(http, mode: str, dpop: bool, region: str | None, ask=input, say=print) -> None:
    auth = RiotAuth(http, mode=mode, dpop=dpop)
    url, pending = auth.begin()
    say("\n1. Откройте ссылку и войдите в аккаунт Riot:\n\n" + url + "\n")
    webbrowser.open(url)
    say("2. Браузер покажет, что страница не открывается. Это нормально.")
    say("   Если вместо этого сам Riot показал ошибку, просто нажмите Enter.")
    pasted = ask("3. Скопируйте адрес из адресной строки, вставьте сюда и нажмите Enter:\n> ")
    session = await auth.finish(parse_redirect(pasted), pending)
    say("[ok] Riot выдал токен")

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
        if mode == "code":
            session = await auth.refresh(session)
            await riot.storefront(session, puuid, region)
            say("[ok] Автообновление работает: новый токен получен без повторного входа")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", choices=sorted(SHARDS), help="задать регион вручную")
    region = parser.parse_args().region
    async with build_http() as http:
        for mode, dpop, title in VARIANTS:
            print(f"\n=== Проверяю: {title} ===")
            try:
                await try_variant(http, mode, dpop, region)
            except RiotError as exc:
                print(f"[--] Не сработало: {exc}")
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
