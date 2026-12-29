"""HTTP API для Mini App и раздача самой страницы."""

import logging
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Annotated, Literal

from aiogram.utils.web_app import safe_parse_webapp_init_data
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import Settings, get_settings
from .riot.errors import RiotError
from .service import StoreService

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"

CSP = (
    "default-src 'none'; script-src 'self' https://telegram.org; style-src 'self'; font-src 'self'; "
    "img-src 'self' data: https://media.valorant-api.com; connect-src 'self'; base-uri 'none'; "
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

    @app.exception_handler(RiotError)
    async def _riot_error(_: Request, exc: RiotError):
        log.warning("%s: %s", exc.code, exc)
        return JSONResponse({"error": exc.code, "message": exc.message}, exc.status)

    @app.exception_handler(HTTPException)
    async def _http_error(_: Request, exc: HTTPException):
        return JSONResponse({"error": f"http_{exc.status_code}", "message": exc.detail}, exc.status_code)

    @app.middleware("http")
    async def _headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api") else "no-cache"
        return response

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/api/me")
    async def me(user_id: UserId, service: Service):
        return await service.profile(user_id)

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
