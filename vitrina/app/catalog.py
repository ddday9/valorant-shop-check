"""Названия, картинки и редкость скинов из открытого каталога valorant-api.com.

Каталог не получает никаких данных пользователей. Копия лежит на диске, поэтому
бот продолжает работать, если сайт временно недоступен.
"""

import asyncio
import json
import logging
import time
from pathlib import Path

import httpx

from .riot.errors import RiotUnavailable

log = logging.getLogger(__name__)

BASE_URL = "https://valorant-api.com/v1"
MAX_AGE_S = 6 * 3600
RETRY_AFTER_S = 600

TIER_NAMES = {
    "Select": "Избранное",
    "Deluxe": "Делюкс",
    "Premium": "Премиум",
    "Ultra": "Ультра",
    "Exclusive": "Эксклюзив",
}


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

    def _skin(self, item: dict) -> dict:
        info = self._data.get("skins", {}).get(item["id"].lower(), {})
        tier = self._data.get("tiers", {}).get(info.get("tier") or "")
        return {**item, "name": info.get("name") or "Новый скин", "icon": info.get("icon"), "tier": tier}

    def _bundle(self, item: dict) -> dict:
        info = self._data.get("bundles", {}).get(item["id"].lower(), {})
        return {**item, "name": info.get("name") or "Новый набор", "image": info.get("image")}

    async def _ensure(self, skins: list[str] = (), bundles: list[str] = ()) -> None:
        if self._is_enough(skins, bundles):
            return
        async with self._lock:
            if not self._data and self._file.exists():
                self._data = json.loads(self._file.read_text("utf-8"))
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
            chroma = (skin.get("chromas") or [{}])[0]
            icon = chroma.get("fullRender") or skin.get("displayIcon")
            for level in skin.get("levels") or []:
                by_level[level["uuid"].lower()] = {
                    "name": skin["displayName"],
                    "icon": icon or level.get("displayIcon"),
                    "tier": skin.get("contentTierUuid"),
                }
        return {
            "loaded_at": time.time(),
            "version": version["riotClientVersion"],
            "skins": by_level,
            "tiers": {
                t["uuid"]: {
                    "key": t["devName"].lower(),
                    "name": TIER_NAMES.get(t["devName"], t["displayName"]),
                    "rank": t.get("rank", 0),
                }
                for t in tiers
            },
            "bundles": {
                b["uuid"].lower(): {"name": b["displayName"], "image": b.get("displayIcon")} for b in bundles
            },
        }

    async def _get(self, path: str):
        resp = await self._http.get(BASE_URL + path, params={"language": self._language})
        resp.raise_for_status()
        return resp.json()["data"]
