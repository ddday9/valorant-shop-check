"""HTTP-клиент для всех внешних запросов."""

from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx


def build_http(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """Клиент один на всех пользователей, поэтому сам он cookies не запоминает.

    Иначе сессия Riot одного человека уходила бы в запросах другого. Нужные cookies
    хранятся в сессии пользователя и передаются явно.
    """
    return httpx.AsyncClient(
        timeout=httpx.Timeout(20, connect=10),
        headers={"User-Agent": "vitrina-store-bot/1.0"},
        follow_redirects=False,
        cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
        transport=transport,
    )
