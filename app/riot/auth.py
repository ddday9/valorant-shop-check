"""Вход в Riot: OAuth 2.0 Authorization Code + PKCE, при необходимости с DPoP (RFC 9449).

Основной путь — подтверждение в приложении Riot Mobile: Riot выдаёт серверу сессию,
и дальше человек ничего не делает. Запасной путь — вход в браузере: оттуда приходит
адрес http://localhost/redirect?code=... с одноразовым кодом, бесполезным без
code_verifier, который хранится на сервере. Пароль сюда не попадает ни в одном случае.
"""

import base64
import contextlib
import hashlib
import json
import secrets
import time
from dataclasses import asdict, dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from .errors import LoginExpired, LoginFailed, RiotError, RiotUnavailable, SessionExpired

AUTHORIZE_URL = "https://auth.riotgames.com/authorize"
TOKEN_URL = "https://auth.riotgames.com/token"  # noqa: S105
DISCOVERY_URL = "https://auth.riotgames.com/.well-known/openid-configuration"
LOGIN_TOKEN_URL = "https://auth.riotgames.com/api/v1/login-token"  # noqa: S105
LOGOUT_URL = "https://auth.riotgames.com/logout"
MOBILE_LOGIN_URL = "https://authenticate.riotgames.com/api/v1/login"
MOBILE_APP_URL = "https://qrlogin.riotgames.com/riotmobile"
CLIENT_ID = "riot-client"
# Вход по QR-коду Riot рассчитан на свой клиент, поэтому запросы к нему идут от того же имени, что и client_id
MOBILE_USER_AGENT = "RiotGamesApi/24.9.1.4445 rso-authenticator (Windows;10;;Professional, x64) riot_client/0"
REDIRECT_URI = "http://localhost/redirect"
SCOPE = "openid link ban lol_region account"

EXPIRY_MARGIN_S = 90


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwt_payload(token: str) -> dict:
    """Читает содержимое JWT без проверки подписи — только для данных, полученных прямо от Riot."""
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


class DPoPKey:
    """Ключ, к которому Riot привязывает токены: украденный токен без него не работает."""

    def __init__(self, private_key: ec.EllipticCurvePrivateKey | None = None):
        self._key = private_key or ec.generate_private_key(ec.SECP256R1())
        numbers = self._key.public_key().public_numbers()
        self.jwk = {
            "crv": "P-256",
            "kty": "EC",
            "x": b64url(numbers.x.to_bytes(32, "big")),
            "y": b64url(numbers.y.to_bytes(32, "big")),
        }

    @property
    def thumbprint(self) -> str:
        canonical = json.dumps(self.jwk, separators=(",", ":"), sort_keys=True)
        return b64url(hashlib.sha256(canonical.encode()).digest())

    def proof(self, method: str, url: str, *, access_token: str | None = None, nonce: str | None = None) -> str:
        header = {"typ": "dpop+jwt", "alg": "ES256", "jwk": self.jwk}
        claims = {
            "jti": secrets.token_urlsafe(16),
            "htm": method.upper(),
            "htu": url.split("?")[0].split("#")[0],
            "iat": int(time.time()),
        }
        if access_token:
            claims["ath"] = b64url(hashlib.sha256(access_token.encode()).digest())
        if nonce:
            claims["nonce"] = nonce
        signing_input = ".".join(b64url(json.dumps(p, separators=(",", ":")).encode()) for p in (header, claims))
        r, s = decode_dss_signature(self._key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256())))
        return f"{signing_input}.{b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"

    def dump(self) -> str:
        return self._key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()

    @classmethod
    def load(cls, pem: str) -> "DPoPKey":
        return cls(serialization.load_pem_private_key(pem.encode(), password=None))


@dataclass
class PendingLogin:
    """Всё, что нужно запомнить между открытием страницы Riot и вставкой ссылки."""

    state: str
    nonce: str
    verifier: str
    mode: str
    dpop_pem: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class MobileLogin:
    """Вход, который ждёт подтверждения в Riot Mobile."""

    url: str
    sdk_sid: str
    cookies: dict[str, str]


@dataclass
class RiotSession:
    access_token: str
    expires_at: float
    id_token: str | None = None
    refresh_token: str | None = None
    dpop_pem: str | None = None
    scheme: str = "Bearer"
    # Сессия Riot после входа через Riot Mobile: позволяет войти заново без участия человека
    cookies: dict[str, str] | None = None

    @property
    def is_fresh(self) -> bool:
        return time.time() < self.expires_at - EXPIRY_MARGIN_S

    @property
    def dpop(self) -> DPoPKey | None:
        return DPoPKey.load(self.dpop_pem) if self.dpop_pem else None

    def to_dict(self) -> dict:
        return asdict(self)


def parse_redirect(text: str) -> dict[str, str]:
    """Достаёт параметры из ссылки, которую вставил пользователь."""
    text = text.strip().strip("<>\"'")
    if "://" not in text:
        text = "http://" + text
    try:
        url = urlsplit(text)
    except ValueError as exc:
        raise LoginFailed("bad url") from exc
    if url.hostname != "localhost" or url.path.rstrip("/") != "/redirect":
        raise LoginFailed(
            "not a redirect url",
            "Это другая ссылка. Нужен адрес, который начинается с http://localhost/redirect",
        )
    params = dict(parse_qsl(url.query)) | dict(parse_qsl(url.fragment))
    if "error" in params:
        raise LoginFailed(f"riot error: {params['error']}")
    if "code" not in params and "access_token" not in params:
        raise LoginFailed(
            "no code in url",
            "В ссылке нет кода входа. Скопируйте адрес целиком, до последнего символа.",
        )
    return params


class RiotAuth:
    def __init__(self, http: httpx.AsyncClient, *, mode: str = "code", dpop: bool = True):
        self._http = http
        self._mode = mode
        self._dpop = dpop
        self._nonce: str | None = None

    # --- вход через Riot Mobile --------------------------------------------

    async def mobile_begin(self) -> MobileLogin:
        """Просит у Riot вход по QR-коду. Ссылка из кода открывает Riot Mobile прямо на телефоне."""
        login = MobileLogin(url="", sdk_sid=secrets.token_hex(16), cookies={})
        body = {
            "client_id": CLIENT_ID,
            "language": "en_US",
            "platform": "windows",
            "remember": False,
            "type": "auth",
            "qrcode": {},
        }
        await self._mobile_call("GET", DISCOVERY_URL, login)  # выдаёт начальные cookies
        data = await self._mobile_call("POST", MOBILE_LOGIN_URL, login, body)
        if not all(data.get(k) for k in ("cluster", "suuid", "timestamp")):
            raise RiotUnavailable(f"mobile login: no session, type={data.get('type')!r}")
        query = {
            "cluster": data["cluster"],
            "suuid": data["suuid"],
            "timestamp": data["timestamp"],
            "utm_source": "riotclient",
            "utm_medium": "client",
            "utm_campaign": "qrlogin-riotmobile",
        }
        login.url = f"{MOBILE_APP_URL}?{urlencode(query)}"
        return login

    async def mobile_poll(self, login: MobileLogin) -> str | None:
        """Токен входа, если человек уже подтвердил, иначе None."""
        data = await self._mobile_call("GET", MOBILE_LOGIN_URL, login)
        if data.get("type") == "success":
            token = (data.get("success") or {}).get("login_token")
            if not token:
                raise LoginFailed("mobile login: success without login_token")
            return token
        if data.get("type") == "error":
            raise LoginExpired("mobile login: rejected or expired")
        return None

    async def mobile_finish(self, login_token: str) -> RiotSession:
        login = MobileLogin(url="", sdk_sid=secrets.token_hex(16), cookies={})
        body = {"authentication_type": None, "code_verifier": "", "login_token": login_token, "persist_login": True}
        await self._mobile_call("POST", LOGIN_TOKEN_URL, login, body)
        if "ssid" not in login.cookies:
            raise LoginFailed("login-token: no session cookie")
        return await self.login_with_cookies(login.cookies)

    async def _mobile_call(self, method: str, url: str, login: MobileLogin, body: dict | None = None) -> dict:
        headers = {
            "Accept": "application/json",
            "User-Agent": MOBILE_USER_AGENT,
            "baggage": f"sdksid={login.sdk_sid}",
        } | cookie_header(login.cookies)
        try:
            resp = await self._http.request(method, url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise RiotUnavailable(f"mobile login: {type(exc).__name__}") from exc
        keep_cookies(login.cookies, resp)
        if resp.status_code in (404, 410):
            raise LoginExpired(f"mobile login: HTTP {resp.status_code}")
        if resp.status_code not in (200, 204):
            raise RiotUnavailable(f"{url.split('/')[2]}: HTTP {resp.status_code}")
        return _json(resp)

    async def login_with_cookies(self, cookies: dict[str, str]) -> RiotSession:
        """Получает токены по живой сессии Riot, без участия человека.

        Riot меняет cookies при каждом таком входе, поэтому словарь обновляется на месте:
        новые значения не потеряются, даже если вход прервётся на полпути.
        """
        error: RiotError | None = None
        for mode in dict.fromkeys((self._mode, "implicit")):
            try:
                return await self._authorize(cookies, mode)
            except RiotError as exc:
                error = exc
        raise error

    async def _authorize(self, cookies: dict[str, str], mode: str) -> RiotSession:
        url, pending = self.begin(mode)
        try:
            resp = await self._http.get(url, headers=cookie_header(cookies))
        except httpx.HTTPError as exc:
            raise RiotUnavailable(f"authorize: {type(exc).__name__}") from exc
        keep_cookies(cookies, resp)
        location = resp.headers.get("Location", "")
        if urlsplit(location).hostname == "authenticate.riotgames.com":
            raise SessionExpired(f"authorize {mode}: login required")
        if not location.startswith(REDIRECT_URI):
            raise RiotUnavailable(f"authorize {mode}: HTTP {resp.status_code} without redirect")
        # Ответ пришёл прямо от Riot, а не от человека, поэтому state здесь ничего не защищает
        params = {"state": pending.state} | parse_redirect(location)
        session = await self.finish(params, pending)
        session.cookies = cookies
        return session

    async def logout(self, session: RiotSession) -> None:
        """Закрывает сессию на стороне Riot. Неудача не мешает удалить данные у себя."""
        if session.cookies:
            with contextlib.suppress(httpx.HTTPError):
                await self._http.get(LOGOUT_URL, headers=cookie_header(session.cookies))

    # --- вход в браузере и токены ------------------------------------------

    def begin(self, mode: str | None = None) -> tuple[str, PendingLogin]:
        mode = mode or self._mode
        key = DPoPKey() if self._dpop and mode == "code" else None
        pending = PendingLogin(
            state=secrets.token_urlsafe(24),
            nonce=secrets.token_urlsafe(16),
            verifier=secrets.token_urlsafe(48),
            mode=mode,
            dpop_pem=key.dump() if key else None,
        )
        params = {
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "state": pending.state,
            "nonce": pending.nonce,
        }
        if mode == "code":
            challenge = b64url(hashlib.sha256(pending.verifier.encode()).digest())
            params |= {
                "response_type": "code",
                "scope": f"{SCOPE} offline_access",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
            if key:
                params["dpop_jkt"] = key.thumbprint
        else:
            params |= {"response_type": "token id_token", "scope": SCOPE}
        return f"{AUTHORIZE_URL}?{urlencode(params)}", pending

    async def finish(self, params: dict[str, str], pending: PendingLogin) -> RiotSession:
        if not secrets.compare_digest(params.get("state", ""), pending.state):
            raise LoginFailed("state mismatch")
        if pending.mode == "implicit":
            if "access_token" not in params:
                raise LoginFailed("no access token in redirect")
            return RiotSession(
                access_token=params["access_token"],
                id_token=params.get("id_token"),
                expires_at=time.time() + _seconds(params.get("expires_in")),
            )
        if "code" not in params:
            raise LoginFailed("no code in redirect")
        data = await self._token_request(
            {
                "grant_type": "authorization_code",
                "client_id": CLIENT_ID,
                "code": params["code"],
                "redirect_uri": REDIRECT_URI,
                "code_verifier": pending.verifier,
            },
            pending.dpop_pem,
            on_reject=LoginFailed,
        )
        return self._session(data, pending.dpop_pem)

    async def refresh(self, session: RiotSession) -> RiotSession:
        """Новые токены взамен истёкших. Старый refresh-токен после этого недействителен."""
        if session.refresh_token:
            try:
                return await self._refresh_token(session)
            except SessionExpired:
                if not session.cookies:
                    raise
        if session.cookies:
            return await self.login_with_cookies(session.cookies)
        raise SessionExpired("nothing to refresh with")

    async def _refresh_token(self, session: RiotSession) -> RiotSession:
        data = await self._token_request(
            {
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "refresh_token": session.refresh_token,
            },
            session.dpop_pem,
            on_reject=SessionExpired,
        )
        fresh = self._session(data, session.dpop_pem)
        fresh.refresh_token = fresh.refresh_token or session.refresh_token
        fresh.id_token = fresh.id_token or session.id_token
        fresh.scheme = session.scheme
        fresh.cookies = session.cookies
        return fresh

    @staticmethod
    def _session(data: dict, dpop_pem: str | None) -> RiotSession:
        if "access_token" not in data:
            raise LoginFailed("token response without access_token")
        return RiotSession(
            access_token=data["access_token"],
            id_token=data.get("id_token"),
            refresh_token=data.get("refresh_token"),
            expires_at=time.time() + _seconds(data.get("expires_in")),
            dpop_pem=dpop_pem,
        )

    async def _token_request(self, form: dict, dpop_pem: str | None, *, on_reject: type) -> dict:
        key = DPoPKey.load(dpop_pem) if dpop_pem else None
        for attempt in range(2):
            headers = {"Accept": "application/json"}
            if key:
                headers["DPoP"] = key.proof("POST", TOKEN_URL, nonce=self._nonce)
            try:
                resp = await self._http.post(TOKEN_URL, data=form, headers=headers)
            except httpx.HTTPError as exc:
                raise RiotUnavailable(f"token endpoint: {type(exc).__name__}") from exc
            self._nonce = resp.headers.get("DPoP-Nonce", self._nonce)
            body = _json(resp)
            if resp.status_code == 200:
                return body
            error = str(body.get("error", ""))
            if error == "use_dpop_nonce" and key and attempt == 0:
                continue
            # Отказ по существу — только явная OAuth-ошибка. Всё прочее (заглушка,
            # перегрузка) не повод заставлять человека входить заново.
            if resp.status_code in (400, 401) and error:
                raise on_reject(f"token endpoint: {resp.status_code} {error}")
            raise RiotUnavailable(f"token endpoint: HTTP {resp.status_code}")
        raise RiotUnavailable("token endpoint: DPoP nonce rejected")


def cookie_header(cookies: dict[str, str]) -> dict[str, str]:
    return {"Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())} if cookies else {}


def keep_cookies(cookies: dict[str, str], resp: httpx.Response) -> None:
    for line in resp.headers.get_list("set-cookie"):
        name, _, value = line.split(";")[0].partition("=")
        if value.strip():
            cookies[name.strip()] = value.strip()
        else:
            cookies.pop(name.strip(), None)


def _seconds(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 3600


def _json(resp: httpx.Response) -> dict:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
