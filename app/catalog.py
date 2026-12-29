"""Названия, изображения и редкость скинов из открытого каталога valorant-api.com.

Каталог не получает никаких данных пользователей. Копия лежит на диске, поэтому
бот продолжает работать, если сайт временно недоступен.
"""

import asyncio
import json
import logging
import re
import time
from pathlib import Path

import httpx

from .riot.errors import RiotUnavailable

log = logging.getLogger(__name__)

BASE_URL = "https://valorant-api.com/v1"
MAX_AGE_S = 6 * 3600
RETRY_AFTER_S = 600
CACHE_FORMAT = 2

# В каталоге встречаются оба вида кавычек: Vandal "Жнец" и Ares ''Небесная свинка''
QUOTED = re.compile(r"""(?P<q>"|'')(?P<name>.+?)(?P=q)""")


def pretty(name: str) -> str:
    """Vandal "Жнец" -> Vandal «Жнец»."""
    return QUOTED.sub(r"«\g<name>»", " ".join(name.split()))


def variant_name(chroma: dict, number: int) -> str:
    """Из «Vandal "Жнец" уровень 4 (расцветка 1 "Красный")» достаёт «Красный»."""
    if number == 0:
        return "Базовый"
    found = QUOTED.search((chroma.get("displayName") or "").rpartition("(")[2])
    return found["name"] if found else f"Вариант {number}"


class Catalog:
    def __init__(self, http: httpx.AsyncClient, cache_file: Path, language: str = "ru-RU"):
        self._http = http
        self._file = cache_file
        self._language = language
        self._data: dict = {}
        self._tried_at = 0.0
        self._lock = asyncio.Lock()

    async def client_version(self) -> str:
        await self._ensure()
        version = self._data.get("version")
        if not version:
            raise RiotUnavailable("client version unknown: valorant-api.com is unreachable")
        return version

    async def describe(self, store: dict) -> dict:
        """Добавляет к магазину названия, картинки и редкость."""
        ids = [i["id"] for i in store["skins"]]
        ids += [i["id"] for i in (store["night_market"] or {}).get("items", [])]
        await self._ensure(ids, [b["id"] for b in store["bundles"]])
        night = store["night_market"]
        return {
            "skins": [self._skin(i) for i in store["skins"]],
            "skins_expire_at": store["skins_expire_at"],
            "night_market": night and {**night, "items": [self._skin(i) for i in night["items"]]},
            "bundles": [self._bundle(b) for b in store["bundles"]],
        }

    async def listing(self) -> list[dict]:
        """Все скины, которые бывают в магазине, по одному разу."""
        await self._ensure()
        skins = self._data.get("skins", {})
        return [self._skin({"id": i}) for i, info in skins.items() if info["first"] and info["tier"]]

    async def has_skin(self, skin_id: str) -> bool:
        await self._ensure()
        return skin_id in self._data.get("skins", {})

    async def image_urls(self, kind: str, item_id: str, variant: int = 0) -> list[str]:
        """Адреса исходных изображений от лучшего к запасному. Только для предметов из каталога."""
        await self._ensure()
        if kind == "bundle":
            image = self._data.get("bundles", {}).get(item_id, {}).get("image")
            return [image] if image else []
        variants = self._data.get("skins", {}).get(item_id, {}).get("variants", [])
        return variants[variant]["images"] if variant < len(variants) else []

    def _skin(self, item: dict) -> dict:
        info = self._data.get("skins", {}).get(item["id"].lower(), {})
        return {
            **item,
            "id": item["id"].lower(),
            "name": info.get("name") or "Новый скин",
            "tier": self._data.get("tiers", {}).get(info.get("tier") or ""),
            "variants": [v["name"] for v in info.get("variants", [])],
        }

    def _bundle(self, item: dict) -> dict:
        info = self._data.get("bundles", {}).get(item["id"].lower(), {})
        return {**item, "id": item["id"].lower(), "name": info.get("name") or "Новый набор"}

    async def _ensure(self, skins: list[str] = (), bundles: list[str] = ()) -> None:
        if self._is_enough(skins, bundles):
            return
        async with self._lock:
            if not self._data and self._file.exists():
                self._data = self._read_cache()
            if self._is_enough(skins, bundles) or time.time() - self._tried_at < RETRY_AFTER_S:
                return
            self._tried_at = time.time()
            try:
                self._data = await self._download()
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                log.warning("Каталог valorant-api.com не обновился: %r", exc)
                return
            self._file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False), "utf-8")
            tmp.replace(self._file)

    def _read_cache(self) -> dict:
        try:
            data = json.loads(self._file.read_text("utf-8"))
        except ValueError:
            return {}
        return data if data.get("format") == CACHE_FORMAT else {}

    def _is_enough(self, skins: list[str], bundles: list[str]) -> bool:
        if not self._data or time.time() - self._data.get("loaded_at", 0) > MAX_AGE_S:
            return False
        return all(i.lower() in self._data["skins"] for i in skins) and all(
            i.lower() in self._data["bundles"] for i in bundles
        )

    async def _download(self) -> dict:
        version, skins, tiers, bundles = await asyncio.gather(
            self._get("/version"), self._get("/weapons/skins"), self._get("/contenttiers"), self._get("/bundles")
        )
        by_level = {}
        for skin in skins:
            levels = skin.get("levels") or []
            variants = []
            for n, chroma in enumerate(skin.get("chromas") or [{}]):
                images = [chroma.get("fullRender"), chroma.get("displayIcon")]
                if n == 0:
                    images += [*(x.get("displayIcon") for x in levels[:1]), skin.get("displayIcon")]
                variants.append({"name": variant_name(chroma, n), "images": [i for i in images if i]})
            for n, level in enumerate(levels):
                by_level[level["uuid"].lower()] = {
                    "name": pretty(skin["displayName"]),
                    "tier": skin.get("contentTierUuid"),
                    "variants": [v for v in variants if v["images"]],
                    "first": n == 0,
                }
        return {
            "format": CACHE_FORMAT,
            "loaded_at": time.time(),
            "version": version["riotClientVersion"],
            "skins": by_level,
            "tiers": {
                t["uuid"]: {
                    "key": t["devName"].lower(),
                    "name": t["displayName"],
                }
                for t in tiers
            },
            "bundles": {
                b["uuid"].lower(): {"name": pretty(b["displayName"]), "image": b.get("displayIcon")} for b in bundles
            },
        }

    async def _get(self, path: str):
        resp = await self._http.get(BASE_URL + path, params={"language": self._language})
        resp.raise_for_status()
        return resp.json()["data"]
