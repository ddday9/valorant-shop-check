"""Запросы к игровым серверам Riot — те же, что делает сам клиент VALORANT."""

import base64
import json
import time
from collections.abc import Awaitable, Callable

import httpx

from .auth import RiotSession, jwt_payload
from .errors import RegionUnknown, RiotError, RiotUnavailable, SessionExpired, ShopNotFound

ENTITLEMENTS_URL = "https://entitlements.auth.riotgames.com/api/token/v1"
USERINFO_URL = "https://auth.riotgames.com/userinfo"
GEO_URL = "https://riot-geo.pas.si.riotgames.com/pas/v1/product/valorant"

# Регион аккаунта -> сервер, на котором лежит его магазин
SHARDS = {"eu": "eu", "ap": "ap", "kr": "kr", "na": "na", "latam": "na", "br": "na"}

VP = "85ad13f7-3d1b-5128-9eb2-7cd8ee0b5741"
RADIANITE = "e59aa87c-4cbf-517a-5983-6e81511be9b7"
KINGDOM = "85ca954a-41f2-ce94-9b45-8ca3dd39a00d"

CLIENT_PLATFORM = base64.b64encode(
    json.dumps(
        {
            "platformType": "PC",
            "platformOS": "Windows",
            "platformOSVersion": "10.0.19042.1.256.64bit",
            "platformChipset": "Unknown",
        }
    ).encode()
).decode()


class RiotClient:
    def __init__(self, http: httpx.AsyncClient, client_version: Callable[[], Awaitable[str]]):
        self._http = http
        self._client_version = client_version

    async def account(self, session: RiotSession) -> tuple[str, str]:
        """Возвращает (puuid, «имя#тег»)."""
        data = await self._call("GET", USERINFO_URL, session)
        acct = data.get("acct") or {}
        name = acct.get("game_name") or ""
        tag = acct.get("tag_line") or ""
        if not data.get("sub"):
            raise RiotError("userinfo without sub")
        return data["sub"], f"{name}#{tag}" if name else "Аккаунт Riot"

    async def region(self, session: RiotSession) -> str:
        if not session.id_token:
            raise RegionUnknown("no id_token")
        try:
            data = await self._call("PUT", GEO_URL, session, body={"id_token": session.id_token})
        except (SessionExpired, RiotUnavailable):
            raise
        except RiotError as exc:
            raise RegionUnknown(str(exc)) from exc
        # Регион приходит либо в самом ответе, либо внутри JWT из поля token.
        claims = jwt_payload(str(data.get("token", "")))
        for source in (data, claims):
            affinities = source.get("affinities")
            for value in ((affinities or {}).get("live"), source.get("affinity")):
                if isinstance(value, str) and value.lower() in SHARDS:
                    return value.lower()
        raise RegionUnknown("no live affinity")

    async def storefront(self, session: RiotSession, puuid: str, region: str) -> dict:
        entitlement = await self._entitlement(session)
        url = f"https://pd.{SHARDS[region]}.a.pvp.net/store/v3/storefront/{puuid}"
        data = await self._call("POST", url, session, body={}, entitlement=entitlement)
        return parse_storefront(data)

    async def wallet(self, session: RiotSession, puuid: str, region: str) -> dict:
        entitlement = await self._entitlement(session)
        url = f"https://pd.{SHARDS[region]}.a.pvp.net/store/v1/wallet/{puuid}"
        balances = (await self._call("GET", url, session, entitlement=entitlement)).get("Balances") or {}
        return {"vp": balances.get(VP, 0), "radianite": balances.get(RADIANITE, 0), "kingdom": balances.get(KINGDOM, 0)}

    async def _entitlement(self, session: RiotSession) -> str:
        data = await self._call("POST", ENTITLEMENTS_URL, session, body={})
        token = data.get("entitlements_token")
        if not token:
            raise RiotError("no entitlements token")
        return token

    async def _call(
        self,
        method: str,
        url: str,
        session: RiotSession,
        *,
        body: dict | None = None,
        entitlement: str | None = None,
    ) -> dict:
        headers = {}
        if entitlement:
            headers = {
                "X-Riot-Entitlements-JWT": entitlement,
                "X-Riot-ClientPlatform": CLIENT_PLATFORM,
                "X-Riot-ClientVersion": await self._client_version(),
            }
        # Токен, привязанный к DPoP-ключу, часть серверов принимает как обычный Bearer,
        # часть может потребовать схему DPoP. Удачный вариант запоминается в сессии.
        key = session.dpop
        schemes = [session.scheme]
        if key:
            schemes.append("DPoP" if session.scheme == "Bearer" else "Bearer")
        for scheme in schemes:
            headers["Authorization"] = f"{scheme} {session.access_token}"
            headers.pop("DPoP", None)
            if scheme == "DPoP":
                headers["DPoP"] = key.proof(method, url, access_token=session.access_token)
            try:
                resp = await self._http.request(method, url, headers=headers, json=body)
            except httpx.HTTPError as exc:
                raise RiotUnavailable(f"{_host(url)}: {type(exc).__name__}") from exc
            if resp.status_code != 401:
                session.scheme = scheme
                break
        return _unwrap(resp, url)


def _host(url: str) -> str:
    return url.split("/")[2]


def _unwrap(resp: httpx.Response, url: str) -> dict:
    where = f"{_host(url)}: HTTP {resp.status_code}"
    try:
        data = resp.json()
    except ValueError:
        data = None
    code = data.get("errorCode", "") if isinstance(data, dict) else ""
    if resp.status_code == 401 or code == "BAD_CLAIMS":
        raise SessionExpired(f"{where} {code}")
    if resp.status_code == 404 and "/store/" in url:
        raise ShopNotFound(f"{where} {code}")
    if code == "SCHEDULED_DOWNTIME":
        raise RiotUnavailable(where, "В VALORANT идут технические работы. Магазин появится после них.")
    if resp.status_code == 429 or resp.status_code >= 500 or data is None:
        raise RiotUnavailable(where)
    if resp.status_code >= 400:
        raise RiotError(f"{where} {code}")
    if not isinstance(data, dict):
        raise RiotError(f"{where}: unexpected body")
    return data


def parse_storefront(data: dict, now: float | None = None) -> dict:
    """Приводит ответ Riot к короткому виду: ID предметов, цены и время окончания.

    Названия и картинки подставляются позже из каталога, чтобы кэш магазина
    не устаревал вместе с ним.
    """
    now = time.time() if now is None else now
    try:
        panel = data["SkinsPanelLayout"]
        prices = {
            _reward(offer): _vp(offer.get("Cost")) for offer in panel.get("SingleItemStoreOffers") or []
        }
        skins = [{"id": item, "price": prices.get(item)} for item in panel["SingleItemOffers"]]
        skins_expire_at = now + panel["SingleItemOffersRemainingDurationInSeconds"]
    except (KeyError, TypeError) as exc:
        raise RiotError(f"storefront format changed: {exc!r}") from exc

    night = None
    bonus = data.get("BonusStore")
    if bonus and bonus.get("BonusStoreOffers"):
        night = {
            "expire_at": now + bonus.get("BonusStoreRemainingDurationInSeconds", 0),
            "items": [
                {
                    "id": _reward(entry["Offer"]),
                    "base_price": _vp(entry["Offer"].get("Cost")),
                    "price": _vp(entry.get("DiscountCosts")),
                    "discount": round(entry.get("DiscountPercent", 0)),
                }
                for entry in bonus["BonusStoreOffers"]
            ],
        }

    bundles = []
    for bundle in (data.get("FeaturedBundle") or {}).get("Bundles") or []:
        price = _vp(bundle.get("TotalDiscountedCost"))
        if price is None:
            price = sum(item.get("DiscountedPrice", 0) for item in bundle.get("Items") or []) or None
        bundles.append(
            {
                "id": bundle["DataAssetID"],
                "price": price,
                "expire_at": now + bundle.get("DurationRemainingInSeconds", 0),
            }
        )
    return {"skins": skins, "skins_expire_at": skins_expire_at, "night_market": night, "bundles": bundles}


def _reward(offer: dict) -> str:
    rewards = offer.get("Rewards") or []
    return rewards[0]["ItemID"] if rewards else offer["OfferID"]


def _vp(cost: dict | None) -> int | None:
    if not cost:
        return None
    # Скины продаются только за VP. Если валюта одна, цена понятна и при новом ID валюты.
    return cost.get(VP) or (next(iter(cost.values())) if len(cost) == 1 else None)
