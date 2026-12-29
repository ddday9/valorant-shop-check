"""Имитация Riot и valorant-api.com для тестов и демо.

Проверяет то же, что положено настоящему серверу по стандартам: PKCE, подпись DPoP,
одноразовость кода и refresh-токена. Названия скинов выдуманы.
"""

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

VP = "85ad13f7-3d1b-5128-9eb2-7cd8ee0b5741"
PUUID = "11111111-2222-3333-4444-555555555555"
TIERS = ["Select", "Deluxe", "Premium", "Ultra", "Exclusive"]

# (название, редкость, цена)
SKINS = [
    ("Вандал «Полярная сова»", "Premium", 1775),
    ("Фантом «Янтарный прибой»", "Exclusive", 2175),
    ("Классик «Мокрый асфальт»", "Select", 875),
    ("Оператор «Тихая гавань»", "Deluxe", 1275),
    ("Призрак «Медный век»", "Deluxe", 1275),
    ("Спектр «Северный ветер»", "Premium", 1775),
    ("Шериф «Последний трамвай»", "Ultra", 2475),
    ("Одиссей «Бумажный тигр»", "Select", 875),
    ("Гардиан «Чайная церемония»", "Premium", 1775),
    ("Бульдог «Ржавое солнце»", "Deluxe", 1275),
]


def skin_id(i: int) -> str:
    return f"aaaaaaaa-0000-4000-8000-{i:012d}"


def tier_id(i: int) -> str:
    return f"bbbbbbbb-0000-4000-8000-{i:012d}"


def _dec(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _enc(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwt(payload: dict) -> str:
    return ".".join([_enc(b'{"alg":"none"}'), _enc(json.dumps(payload).encode()), "sig"])


class FakeRiot:
    def __init__(self, *, require_dpop_scheme: bool = False, region: str | None = "eu", night: bool = True):
        self.require_dpop_scheme = require_dpop_scheme
        self.region = region
        self.night = night
        self.down = False
        self.blocked = False
        self.seconds_left = 52_328
        self.image_base = "https://media.valorant-api.com"
        self.logins: dict[str, dict] = {}
        self.refresh_tokens: dict[str, str | None] = {}
        self.access_tokens: dict[str, str | None] = {}
        self.calls: list[str] = []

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

    # --- сервер ---

    async def handle(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(f"{req.method} {req.url.host}{req.url.path}")
        if req.url.host == "valorant-api.com":
            return self._catalog(req.url.path)
        if self.down:
            return httpx.Response(503, text="<html>maintenance</html>")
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
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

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
                "Cost": {VP: SKINS[i][2]},
                "Rewards": [{"ItemTypeID": "e7c63390-eda7-46e0-bb7a-a6abdacd2433", "ItemID": skin_id(i), "Quantity": 1}],
            }

        data = {
            "FeaturedBundle": {
                "Bundles": [
                    {
                        "DataAssetID": "cccccccc-0000-4000-8000-000000000001",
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
        if self.night:
            percents = [37, 22, 41, 15, 28, 33]
            data["BonusStore"] = {
                "BonusStoreRemainingDurationInSeconds": 1_036_800,
                "BonusStoreOffers": [
                    {
                        "BonusOfferID": str(i),
                        "Offer": offer(i),
                        "DiscountPercent": p,
                        "DiscountCosts": {VP: round(SKINS[i][2] * (100 - p) / 100)},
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
                    "displayIcon": None,
                    "contentTierUuid": tier_id(TIERS.index(tier)),
                    "chromas": [{"fullRender": f"{self.image_base}/weapon{i}.svg"}],
                    "levels": [{"uuid": skin_id(i), "displayIcon": None}],
                }
                for i, (name, tier, _) in enumerate(SKINS)
            ]
        elif path == "/v1/contenttiers":
            data = [
                {"uuid": tier_id(i), "devName": t, "displayName": t, "rank": i} for i, t in enumerate(TIERS)
            ]
        elif path == "/v1/bundles":
            data = [
                {
                    "uuid": "cccccccc-0000-4000-8000-000000000001",
                    "displayName": "Полярная сова",
                    "displayIcon": f"{self.image_base}/bundle.svg",
                }
            ]
        else:
            return httpx.Response(404, json={})
        return httpx.Response(200, json={"data": data})
