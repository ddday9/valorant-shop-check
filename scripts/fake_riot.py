"""Имитация Riot и valorant-api.com для тестов и демо.

Проверяет то же, что положено настоящему серверу по стандартам: PKCE, подпись DPoP,
одноразовость кода и refresh-токена. Вход через Riot Mobile повторяет известный протокол. Скины настоящие, набор магазина выдуман.
"""

import base64
import hashlib
import json
import secrets
import struct
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from app.http import build_http

COOKIE_PATHS = ("/.well-known/openid-configuration", "/api/v1/login-token", "/authorize", "/logout")
VP = "85ad13f7-3d1b-5128-9eb2-7cd8ee0b5741"
PUUID = "11111111-2222-3333-4444-555555555555"
MEDIA = "https://media.valorant-api.com"
TIERS = {
    "Select": ("12683d76-48d7-84a3-4e09-6985794f0445", "Стандартное издание"),
    "Deluxe": ("0cebb8be-46d7-c12a-d306-e9907bfc5a25", "Специальное издание"),
    "Premium": ("60bca009-4182-7998-dee7-b8a2558dc369", "Премиальное издание"),
    "Exclusive": ("e046854e-406c-37f4-6607-19a9ba8426fc", "Эксклюзивное издание"),
    "Ultra": ("411e4a55-4e59-7757-41f0-86a53f101bb5", "Ультра-издание"),
}

# (ID в магазине, ID скина, название, редкость, цена). Первые четыре — скины дня.
SKINS = [
    ("ba42fe63-457a-78ce-4499-47950a698129", "30388628-42f0-606c-82c0-73ad43de997f", 'Vandal "Жнец"', "Premium", 1775),
    ("5c273d0e-47fa-bb8c-d914-728de95da30e", "d722313d-43cb-b38d-7841-75880a3ed2cb", 'Operator "Древнее пламя"', "Ultra", 2475),
    ("2b555f97-46bb-5949-3531-979f5bc817f0", "83778c03-45a3-67a2-3c89-6b8598327d58", 'Sheriff "Ион"', "Premium", 1775),
    ("7e44fc1b-44fa-cdda-8491-f8a5bca1cfa3", "74789f33-4632-8052-96d7-258538721a32", 'Vandal "Глитч-поп"', "Exclusive", 2175),
    ("5ac106cd-45ef-a26f-2058-f382f20c64db", "b73d7b16-4652-bc5b-5c4c-068aabb19d0a", 'Керамбит "Жнец"', "Premium", 3550),
    ("b8bb264c-4578-2410-8dfa-6aacfeb318b0", "e86bf7e4-4dd3-fbee-533b-fa875344bbaf", 'Phantom "Ион"', "Premium", 1775),
    ("c7695ce7-4fc9-1c79-64b3-8c8f9e21571c", "d653f4a7-4e92-2559-0a97-2c9d46d009b3", 'Classic "Прайм"', "Premium", 1775),
    ("549b06bb-4704-25ce-19d5-c9b70b10de19", "97af88e4-4176-9fa3-4a26-57919443dab7", 'Odin "Глитч-поп"', "Exclusive", 2175),
    ("9336ab9d-445c-0872-a283-9f9b61a0098a", "2a049f35-4bcd-af25-21fd-ec942e2d5007", 'Guardian "Прайм"', "Premium", 1775),
    ("8af83962-4e2f-f58e-588e-ef85e4882b79", "eacea54e-4e53-2715-cd4a-5d860aa68449", 'Spectre "Ион"', "Premium", 1775),
]
# Расцветки скина Vandal "Жнец" в том виде, в каком их отдаёт каталог
REAVER = [
    ("2bd28382-48c6-8579-83e8-e9b64b783de3", 'Vandal "Жнец"'),
    ("b2a065c0-4632-ccaa-f496-7681dc2a6185", 'Vandal "Жнец" уровень\xa04\n(расцветка\xa01 "Красный")'),
    ("db4461e5-40dd-1173-3b64-e5836f92f4dd", 'Vandal "Жнец" уровень\xa04\n(расцветка\xa02 "Черный")'),
    ("b2619c1c-4974-4f06-f37b-c68b1d6d7bd1", 'Vandal "Жнец" уровень\xa04\n(расцветка\xa03 "Белый")'),
]
BUNDLE_ID = "cccccccc-0000-4000-8000-000000000001"


def png(width: int, height: int) -> bytes:
    """Заголовок PNG нужного размера: для проверки загрузки содержимое не важно."""
    return b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", width, height) + b"\0" * 32


PNG, PLACEHOLDER = png(512, 156), png(512, 512)
# Как в настоящем каталоге: у этого скина основное изображение — заглушка, хорошее лежит у уровня
BROKEN_ICON = "2a049f35-4bcd-af25-21fd-ec942e2d5007"


def skin_id(i: int) -> str:
    return SKINS[i][0]


def _dec(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _enc(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwt(payload: dict) -> str:
    return ".".join([_enc(b'{"alg":"none"}'), _enc(json.dumps(payload).encode()), "sig"])


class FakeRiot:
    def __init__(self, *, require_dpop_scheme: bool = False, region: str | None = "eu", night: bool = True, bundles: bool = True):
        self.require_dpop_scheme = require_dpop_scheme
        self.region = region
        self.night = night
        self.bundles = bundles
        self.down = False
        self.blocked = False
        self.seconds_left = 52_328
        self.logins: dict[str, dict] = {}
        self.refresh_tokens: dict[str, str | None] = {}
        self.access_tokens: dict[str, str | None] = {}
        self.calls: list[str] = []
        # Вход через Riot Mobile
        self.mobile: dict[str, dict] = {}
        self.login_tokens: set[str] = set()
        self.ssids: set[str] = set()
        self.code_flow = True

    # --- то, что происходит в браузере пользователя ---

    def login(self, authorize_url: str) -> str:
        q = {k: v[0] for k, v in parse_qs(urlsplit(authorize_url).query).items()}
        assert authorize_url.startswith("https://auth.riotgames.com/authorize?")
        assert q["client_id"] == "riot-client"
        if q["response_type"] == "code":
            assert q["code_challenge_method"] == "S256"
            code = secrets.token_hex(8)
            self.logins[code] = q
            return f"{q['redirect_uri']}?{urlencode({'code': code, 'state': q['state'], 'iss': 'x'})}"
        token = self._access(None)
        params = {"access_token": token, "id_token": _jwt({}), "expires_in": 3600, "state": q["state"]}
        return f"{q['redirect_uri']}#{urlencode(params)}"

    def expire_access(self) -> None:
        self.access_tokens.clear()

    def approve(self, mobile_url: str) -> None:
        """Человек нажал «Подтвердить» в Riot Mobile."""
        url = urlsplit(mobile_url)
        assert url.hostname == "qrlogin.riotgames.com" and url.path == "/riotmobile"
        suuid = parse_qs(url.query)["suuid"][0]
        token = secrets.token_hex(8)
        self.login_tokens.add(token)
        self.mobile[suuid]["token"] = token

    # --- сервер ---

    async def handle(self, req: httpx.Request) -> httpx.Response:
        resp = await self._handle(req)
        if req.url.host.endswith("riotgames.com"):
            # Настоящие серверы ставят cookies на каждый ответ
            resp.headers = httpx.Headers([*resp.headers.multi_items(), ("Set-Cookie", f"edge={secrets.token_hex(4)}; Path=/")])
        return resp

    async def _handle(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(f"{req.method} {req.url.host}{req.url.path}")
        if req.url.host == "valorant-api.com":
            return self._catalog(req.url.path)
        if req.url.host == "media.valorant-api.com":
            content = PLACEHOLDER if BROKEN_ICON in req.url.path else PNG
            return httpx.Response(503) if self.down else httpx.Response(200, content=content)
        if self.down:
            return httpx.Response(503, text="<html>maintenance</html>")
        cookies = dict(c.split("=", 1) for c in req.headers.get("Cookie", "").split("; ") if c)
        if req.url.host == "authenticate.riotgames.com" or req.url.path in COOKIE_PATHS:
            return self._cookie_login(req, cookies)
        # Во всех остальных запросах cookies быть не должно: иначе сессия одного уйдёт с запросом другого
        assert not cookies, f"cookies leaked to {req.url.host}{req.url.path}"
        if str(req.url) == "https://auth.riotgames.com/token":
            return self._token(req)
        if not self._authorized(req):
            return httpx.Response(401, json={"errorCode": "UNAUTHORIZED"})
        host, path = req.url.host, req.url.path
        if host == "entitlements.auth.riotgames.com" and req.method == "POST":
            return httpx.Response(200, json={"entitlements_token": "ent"})
        if host == "auth.riotgames.com" and path == "/userinfo":
            return httpx.Response(200, json={"sub": PUUID, "acct": {"game_name": "Снегирь", "tag_line": "RU1"}})
        if host == "riot-geo.pas.si.riotgames.com" and req.method == "PUT":
            assert "id_token" in json.loads(req.content)
            claims = {"affinities": {"live": self.region}} if self.region else {}
            return httpx.Response(200, json={"token": _jwt(claims)})
        if host.startswith("pd.") and req.headers.get("X-Riot-Entitlements-JWT") == "ent":
            assert req.headers["X-Riot-ClientVersion"] and req.headers["X-Riot-ClientPlatform"]
            if host == "pd.eu.a.pvp.net":
                if req.method == "POST" and path == f"/store/v3/storefront/{PUUID}":
                    return httpx.Response(200, json=self.storefront())
                if req.method == "GET" and path == f"/store/v1/wallet/{PUUID}":
                    return httpx.Response(200, json={"Balances": {VP: 2350}})
            return httpx.Response(404, json={"errorCode": "RESOURCE_NOT_FOUND"})
        return httpx.Response(404, json={})

    def client(self) -> httpx.AsyncClient:
        return build_http(httpx.MockTransport(self.handle))

    def _cookie_login(self, req: httpx.Request, cookies: dict) -> httpx.Response:
        path = req.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={})
        if path == "/api/v1/login" and req.method == "POST":
            body = json.loads(req.content)
            assert body["type"] == "auth" and body["qrcode"] == {} and "sdksid=" in req.headers["baggage"]
            suuid = secrets.token_hex(8)
            self.mobile[suuid] = {}
            data = {"type": "auth", "cluster": "ec1", "suuid": suuid, "timestamp": 1798536000}
            return httpx.Response(200, json=data, headers={"Set-Cookie": f"authenticator.sid={suuid}; HttpOnly"})
        if path == "/api/v1/login":
            login = self.mobile.get(cookies.get("authenticator.sid"))
            if login is None:
                return httpx.Response(404, json={})
            if "token" in login:
                return httpx.Response(200, json={"type": "success", "success": {"login_token": login["token"]}})
            return httpx.Response(200, json={"type": "auth"})
        if path == "/api/v1/login-token":
            body = json.loads(req.content)
            assert body["persist_login"] is True
            if body["login_token"] not in self.login_tokens:
                return httpx.Response(400, json={})
            self.login_tokens.remove(body["login_token"])
            return httpx.Response(204, headers={"Set-Cookie": f"ssid={self._ssid()}; HttpOnly"})
        if path == "/logout":
            self.ssids.discard(cookies.get("ssid"))
            return httpx.Response(200, json={})
        # /authorize
        if cookies.get("ssid") not in self.ssids:
            return httpx.Response(303, headers={"Location": "https://authenticate.riotgames.com/login?client_id=riot-client"})
        self.ssids.remove(cookies["ssid"])
        location = self.login(str(req.url))
        if "response_type=code" in str(req.url) and not self.code_flow:
            self.logins.clear()
        return httpx.Response(303, headers={"Location": location, "Set-Cookie": f"ssid={self._ssid()}; HttpOnly"})

    def _ssid(self) -> str:
        ssid = secrets.token_hex(12)
        self.ssids.add(ssid)
        return ssid

    def _access(self, jkt: str | None) -> str:
        token = secrets.token_hex(12)
        self.access_tokens[token] = jkt
        return token

    def _token(self, req: httpx.Request) -> httpx.Response:
        form = dict(parse_qsl(req.content.decode()))
        jkt = self._proof(req) if "DPoP" in req.headers else None
        if form["grant_type"] == "authorization_code":
            login = self.logins.pop(form["code"], None)
            challenge = _enc(hashlib.sha256(form["code_verifier"].encode()).digest())
            if not login or login["code_challenge"] != challenge or login.get("dpop_jkt") != jkt:
                return httpx.Response(400, json={"error": "invalid_grant"})
        else:
            old = form["refresh_token"]
            if self.blocked or old not in self.refresh_tokens or self.refresh_tokens.pop(old) != jkt:
                return httpx.Response(401, json={"error": "invalid_grant"})
        refresh = secrets.token_hex(12)
        self.refresh_tokens[refresh] = jkt
        return httpx.Response(
            200,
            json={
                "access_token": self._access(jkt),
                "refresh_token": refresh,
                "id_token": _jwt({"sub": PUUID}),
                "expires_in": 3600,
                "token_type": "DPoP" if jkt else "Bearer",
            },
        )

    def _authorized(self, req: httpx.Request) -> bool:
        scheme, _, token = req.headers.get("Authorization", "").partition(" ")
        if token not in self.access_tokens:
            return False
        if scheme == "DPoP":
            return self._proof(req, token) == self.access_tokens[token]
        return scheme == "Bearer" and not (self.require_dpop_scheme and self.access_tokens[token])

    @staticmethod
    def _proof(req: httpx.Request, access_token: str | None = None) -> str:
        """Проверяет DPoP-подпись и возвращает отпечаток ключа."""
        head, body, sig = req.headers["DPoP"].split(".")
        header, claims, raw = json.loads(_dec(head)), json.loads(_dec(body)), _dec(sig)
        jwk = header["jwk"]
        assert header["typ"] == "dpop+jwt" and header["alg"] == "ES256" and "d" not in jwk
        assert claims["htm"] == req.method and claims["htu"] == str(req.url).split("?")[0]
        if access_token:
            assert claims["ath"] == _enc(hashlib.sha256(access_token.encode()).digest())
        x, y = (int.from_bytes(_dec(jwk[k]), "big") for k in "xy")
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        key = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
        key.verify(der, f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
        canonical = json.dumps({k: jwk[k] for k in ("crv", "kty", "x", "y")}, separators=(",", ":"))
        return _enc(hashlib.sha256(canonical.encode()).digest())

    def storefront(self) -> dict:
        def offer(i: int) -> dict:
            return {
                "OfferID": skin_id(i),
                "IsDirectPurchase": True,
                "Cost": {VP: SKINS[i][4]},
                "Rewards": [{"ItemTypeID": "e7c63390-eda7-46e0-bb7a-a6abdacd2433", "ItemID": skin_id(i), "Quantity": 1}],
            }

        data = {
            "FeaturedBundle": {
                "Bundles": [
                    {
                        "DataAssetID": BUNDLE_ID,
                        "TotalDiscountedCost": {VP: 7100},
                        "DurationRemainingInSeconds": 777_600,
                        "Items": [],
                    }
                ]
            },
            "SkinsPanelLayout": {
                "SingleItemOffers": [skin_id(i) for i in range(4)],
                "SingleItemStoreOffers": [offer(i) for i in range(4)],
                "SingleItemOffersRemainingDurationInSeconds": self.seconds_left,
            },
        }
        if not self.bundles:
            data["FeaturedBundle"]["Bundles"] = []
        if self.night:
            percents = [37, 22, 41, 15, 28, 33]
            data["BonusStore"] = {
                "BonusStoreRemainingDurationInSeconds": 1_036_800,
                "BonusStoreOffers": [
                    {
                        "BonusOfferID": str(i),
                        "Offer": offer(i),
                        "DiscountPercent": p,
                        "DiscountCosts": {VP: round(SKINS[i][4] * (100 - p) / 100)},
                        "IsSeen": True,
                    }
                    for i, p in enumerate(percents, start=4)
                ],
            }
        return data

    def _catalog(self, path: str) -> httpx.Response:
        if path == "/v1/version":
            data = {"riotClientVersion": "release-99.00-shipping-1-1"}
        elif path == "/v1/weapons/skins":
            data = [
                {
                    "displayName": name,
                    "displayIcon": f"{MEDIA}/weaponskins/{skin}/displayicon.png",
                    "contentTierUuid": TIERS[tier][0],
                    "chromas": [
                        {"displayName": title, "fullRender": f"{MEDIA}/weaponskinchromas/{chroma}/fullrender.png"}
                        for chroma, title in REAVER
                    ]
                    if name == 'Vandal "Жнец"'
                    else [{"displayName": name, "fullRender": None}],
                    "levels": [
                        {
                            "uuid": level,
                            "displayIcon": f"{MEDIA}/weaponskinlevels/{level}/displayicon.png"
                            if skin == BROKEN_ICON
                            else None,
                        }
                    ],
                }
                for level, skin, name, tier, _ in SKINS
            ]
        elif path == "/v1/contenttiers":
            data = [{"uuid": uuid, "devName": key, "displayName": name} for key, (uuid, name) in TIERS.items()]
        elif path == "/v1/bundles":
            data = [{"uuid": BUNDLE_ID, "displayName": "Жнец", "displayIcon": f"{MEDIA}/bundles/x/displayicon.png"}]
        else:
            return httpx.Response(404, json={})
        return httpx.Response(200, json={"data": data})
