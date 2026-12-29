"""Вход в Riot: OAuth 2.0 Authorization Code + PKCE, при необходимости с DPoP (RFC 9449).

Пароль вводится только на странице Riot. Сюда попадает адрес, на который Riot
перенаправил браузер (http://localhost/redirect?code=...). Код одноразовый и без
code_verifier, который хранится на сервере, бесполезен.
"""

import base64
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

from .errors import LoginFailed, RiotUnavailable, SessionExpired

AUTHORIZE_URL = "https://auth.riotgames.com/authorize"
TOKEN_URL = "https://auth.riotgames.com/token"  # noqa: S105
CLIENT_ID = "riot-client"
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
class RiotSession:
    access_token: str
    expires_at: float
    id_token: str | None = None
    refresh_token: str | None = None
    dpop_pem: str | None = None
    scheme: str = "Bearer"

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

    def begin(self) -> tuple[str, PendingLogin]:
        key = DPoPKey() if self._dpop and self._mode == "code" else None
        pending = PendingLogin(
            state=secrets.token_urlsafe(24),
            nonce=secrets.token_urlsafe(16),
            verifier=secrets.token_urlsafe(48),
            mode=self._mode,
            dpop_pem=key.dump() if key else None,
        )
        params = {
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "state": pending.state,
            "nonce": pending.nonce,
        }
        if self._mode == "code":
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
        """Меняет refresh-токен на новую пару. Старый после этого недействителен."""
        if not session.refresh_token:
            raise SessionExpired("no refresh token")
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
