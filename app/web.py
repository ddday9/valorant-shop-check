"""HTTP API для Mini App и раздача самой страницы."""

import logging
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from aiogram.utils.web_app import safe_parse_webapp_init_data
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi import Path as PathParam
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .catalog import Catalog
from .config import Settings, get_settings
from .images import Images
from .mobile_login import MobileLogins
from .riot.errors import RiotError
from .service import StoreService

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"

CSP = (
    "default-src 'none'; script-src 'self' https://telegram.org; style-src 'self'; font-src 'self'; "
    "img-src 'self'; connect-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors https://web.telegram.org https://*.telegram.org"
)


def current_user(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str, Header()] = "",
) -> int:
    """Проверяет подпись Telegram: по ней сервер узнаёт, кто открыл приложение."""
    denied = HTTPException(401, "Откройте приложение заново из чата с ботом.")
    scheme, _, init_data = authorization.partition(" ")
    if scheme != "tma" or not init_data:
        raise denied
    try:
        data = safe_parse_webapp_init_data(settings.bot_token.get_secret_value(), init_data)
    except ValueError:
        raise denied from None
    if data.user is None or time.time() - data.auth_date.timestamp() > settings.init_data_max_age_s:
        raise denied
    return data.user.id


def get_service(request: Request) -> StoreService:
    return request.app.state.service


def get_catalog(request: Request) -> Catalog:
    return request.app.state.catalog


def get_images(request: Request) -> Images:
    return request.app.state.images


def get_mobile(request: Request) -> MobileLogins:
    return request.app.state.mobile


UserId = Annotated[int, Depends(current_user)]
Service = Annotated[StoreService, Depends(get_service)]


class RateLimit:
    """Не больше `count` попыток за `period_s` секунд на пользователя."""

    def __init__(self, count: int, period_s: int):
        self._count = count
        self._period_s = period_s
        self._hits: defaultdict[int, deque] = defaultdict(deque)

    def __call__(self, user_id: UserId) -> None:
        now = time.monotonic()
        hits = self._hits[user_id]
        while hits and now - hits[0] > self._period_s:
            hits.popleft()
        if len(hits) >= self._count:
            raise HTTPException(429, "Слишком много попыток. Подождите несколько минут.")
        hits.append(now)


class SecurityHeaders:
    """Заголовки безопасности и кэширования для всех ответов."""

    def __init__(self, app: ASGIApp):
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self._app(scope, receive, send)
        cache = "no-store" if scope["path"].startswith("/api") else "no-cache"

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = CSP
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers.setdefault("Cache-Control", cache)
            await send(message)

        await self._app(scope, receive, send_with_headers)


class MobileIn(BaseModel):
    tz: str = Field(default="", max_length=64)


class LinkIn(BaseModel):
    url: str = Field(max_length=16_000)
    tz: str = Field(default="", max_length=64)


class RegionIn(BaseModel):
    region: Literal["eu", "na", "ap", "kr", "latam", "br"]


class NotifyIn(BaseModel):
    enabled: bool
    hour: int = Field(ge=0, le=23)
    tz: str = Field(max_length=64)


def create_app(lifespan=None) -> FastAPI:
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(GZipMiddleware, minimum_size=2000)
    app.add_middleware(SecurityHeaders)

    @app.exception_handler(RiotError)
    async def _riot_error(_: Request, exc: RiotError):
        log.warning("%s: %s", exc.code, exc)
        return JSONResponse({"error": exc.code, "message": exc.message}, exc.status)

    @app.exception_handler(HTTPException)
    async def _http_error(_: Request, exc: HTTPException):
        return JSONResponse({"error": f"http_{exc.status_code}", "message": exc.detail}, exc.status_code)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/api/me")
    async def me(user_id: UserId, service: Service):
        return await service.profile(user_id)

    @app.post("/api/link/mobile", dependencies=[Depends(RateLimit(20, 600))])
    async def mobile_start(body: MobileIn, user_id: UserId, mobile: Annotated[MobileLogins, Depends(get_mobile)]):
        return await mobile.start(user_id, body.tz)

    @app.get("/api/link/mobile")
    async def mobile_status(user_id: UserId, mobile: Annotated[MobileLogins, Depends(get_mobile)]):
        return mobile.status(user_id)

    @app.post("/api/link/start", dependencies=[Depends(RateLimit(15, 600))])
    async def link_start(user_id: UserId, service: Service):
        return {"url": await service.link_start(user_id)}

    @app.post("/api/link/finish", dependencies=[Depends(RateLimit(10, 600))])
    async def link_finish(body: LinkIn, user_id: UserId, service: Service):
        return await service.link_finish(user_id, body.url, body.tz)

    @app.put("/api/region")
    async def region(body: RegionIn, user_id: UserId, service: Service):
        return await service.set_region(user_id, body.region)

    @app.get("/api/store")
    async def store(user_id: UserId, service: Service, force: bool = False):
        return await service.store(user_id, force=force)

    @app.get("/api/catalog", dependencies=[Depends(current_user)])
    async def catalog(catalog: Annotated[Catalog, Depends(get_catalog)]):
        return await catalog.listing()

    @app.get("/api/favorites")
    async def favorites(user_id: UserId, service: Service):
        return await service.favorites(user_id)

    @app.put("/api/favorites/{skin}")
    async def add_favorite(skin: UUID, user_id: UserId, service: Service):
        return await service.set_favorite(user_id, str(skin), True)

    @app.delete("/api/favorites/{skin}")
    async def remove_favorite(skin: UUID, user_id: UserId, service: Service):
        return await service.set_favorite(user_id, str(skin), False)

    # Без подписи Telegram: тег <img> не умеет её передавать, а изображения не секретны
    @app.get("/img/{kind}/{item}/{variant}.png")
    async def image(
        kind: Literal["skin", "bundle"],
        item: UUID,
        variant: Annotated[int, PathParam(ge=0, le=20)],
        images: Annotated[Images, Depends(get_images)],
    ):
        file = await images.get(kind, str(item), variant)
        if not file:
            raise HTTPException(404, "Изображение недоступно.")
        return FileResponse(file, media_type="image/png", headers={"Cache-Control": "public, max-age=2592000"})

    @app.put("/api/notify")
    async def notify(body: NotifyIn, user_id: UserId, service: Service):
        return await service.set_notify(user_id, body.enabled, body.hour, body.tz)

    @app.delete("/api/account")
    async def unlink(user_id: UserId, service: Service):
        await service.unlink(user_id)
        return {"linked": False}

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
