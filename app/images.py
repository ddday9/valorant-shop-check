"""Изображения предметов: скачиваются один раз и дальше отдаются со своего сервера.

Телефону не нужен доступ к чужому сайту: там, где он закрыт или работает с перебоями,
скины всё равно видны.
"""

import asyncio
import logging
import struct
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .catalog import Catalog

log = logging.getLogger(__name__)

SOURCE_HOST = "media.valorant-api.com"
MAX_BYTES = 8 * 1024 * 1024
PNG = b"\x89PNG\r\n\x1a\n"


class Images:
    def __init__(self, http: httpx.AsyncClient, catalog: Catalog, folder: Path):
        self._http = http
        self._catalog = catalog
        self._folder = folder
        self._slots = asyncio.Semaphore(8)
        self._running: dict[Path, asyncio.Task] = {}

    async def get(self, kind: str, item_id: str, variant: int = 0) -> Path | None:
        """Путь к файлу или None, если такого предмета нет либо источник не ответил."""
        file = self._folder / f"{kind}-{item_id}-{variant}.png"
        if file.exists():
            return file
        urls = await self._catalog.image_urls(kind, item_id, variant)
        urls = [u for u in urls if urlsplit(u).hostname == SOURCE_HOST]
        if not urls:
            return None
        if file.exists():
            return file
        # Одно изображение, нужное сразу многим, скачивается один раз
        task = self._running.get(file)
        if task is None:
            task = self._running[file] = asyncio.create_task(self._download(urls, file))
            task.add_done_callback(lambda _: self._running.pop(file, None))
        return file if await asyncio.shield(task) else None

    async def _download(self, urls: list[str], file: Path) -> bool:
        spare = None
        async with self._slots:
            for url in urls:
                content = await self._fetch(url)
                if content and is_placeholder(content):
                    spare = spare or content
                elif content:
                    break
            else:
                content = spare
        if not content:
            return False
        self._folder.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(".tmp")
        tmp.write_bytes(content)
        tmp.replace(file)
        return True

    async def _fetch(self, url: str) -> bytes | None:
        try:
            resp = await self._http.get(url)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("Изображение не загрузилось: %r", exc)
            return None
        if not resp.content.startswith(PNG) or len(resp.content) > MAX_BYTES:
            log.warning("Вместо изображения пришло другое содержимое: %s", url)
            return None
        return resp.content


def is_placeholder(png: bytes) -> bool:
    """У части скинов в каталоге лежит заглушка с крестиком, 512×512.

    У настоящих изображений оружия другие пропорции. Если квадратное изображение
    окажется единственным, оно всё равно будет показано.
    """
    return png[16:24] == struct.pack(">II", 512, 512)
