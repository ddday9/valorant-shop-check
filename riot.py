"""Opt-in authorization-code client. Riot Sign On alone does not grant Storefront access."""

import base64
import hashlib
import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode
from uuid import UUID

import httpx
from cryptography.fernet import Fernet

from shop import Snapshot, convert

AUTH = "https://auth.riotgames.com"
ENTITLEMENTS = "https://entitlements.auth.riotgames.com/api/token/v1"
SHARDS = ("eu", "na", "ap", "kr")


class Unavailable(Exception):
    """Only these local, non-sensitive status codes are safe for the API."""

    def __init__(self, reason="unavailable", delay=60):
        self.reason = reason
        self.delay = delay
        super().__init__(reason)


@dataclass(frozen=True)
class Config:
    client_id: str
    secret: str = field(repr=False)
    callback: str
    bot: str
    cipher: Fernet = field(repr=False)

    @classmethod
    def load(cls, domain):
        names = ("RSO_CLIENT_ID", "RSO_CLIENT_SECRET", "RSO_STORAGE_KEY")
        client, secret, key = [os.getenv(k, "").strip() for k in names]
        if not any((client, secret, key)):
            return None
        bot = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
        if not (
            client
            and secret
            and key
            and re.fullmatch(r"[a-zA-Z0-9.-]+", domain)
            and re.fullmatch(r"[a-zA-Z0-9_]{2,29}bot", bot, re.IGNORECASE)
        ):
            raise RuntimeError(
                "Set all RSO variables, DOMAIN and BOT_USERNAME, or leave RSO disabled"
            )
        return cls(client, secret, f"https://{domain}/riot/callback", bot, Fernet(key))

    def authorize(self, state, verifier):
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        return (
            AUTH
            + "/authorize?"
            + urlencode(
                {
                    "client_id": self.client_id,
                    "redirect_uri": self.callback,
                    "response_type": "code",
                    "scope": "openid offline_access",
                    "state": state,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                }
            )
        )


class Client:
    def __init__(self, config: Config, http: httpx.Client):
        self.config = config
        self.http = http

    def request(self, method, url, **kwargs):
        try:
            response = self.http.request(method, url, **kwargs)
            if response.status_code == 429:
                retry = response.headers.get("retry-after", "")
                delay = int(retry) if retry.isdecimal() and len(retry) < 8 else 300
                raise Unavailable("limited", max(delay, 60))
            if response.status_code in (400, 401, 403):
                if url == AUTH + "/token":
                    try:
                        failure = response.json()
                    except ValueError:
                        failure = {}
                    if (
                        isinstance(failure, dict)
                        and failure.get("error") == "invalid_grant"
                    ):
                        raise Unavailable("reauth")
                    raise Unavailable("client")
                if response.status_code == 401:
                    raise Unavailable("reauth")
                if url == AUTH + "/userinfo":
                    raise Unavailable("identity")
                if url == ENTITLEMENTS:
                    raise Unavailable("entitlements")
                raise Unavailable("denied")
            if not response.is_success:
                raise Unavailable()
            body = response.json()
            if isinstance(body, dict):
                return body
        except (httpx.HTTPError, ValueError, RecursionError):
            pass
        raise Unavailable()

    def grant(self, **data):
        result = self.request(
            "POST",
            AUTH + "/token",
            auth=(self.config.client_id, self.config.secret),
            data=data,
        )
        refresh = (
            self.value(result, "refresh_token") if "refresh_token" in result else None
        )
        return self.value(result, "access_token"), refresh

    @staticmethod
    def value(data, key):
        value = data.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,32768}", value):
            raise Unavailable("format")
        return value

    def exchange(self, code, verifier):
        return self.grant(
            grant_type="authorization_code",
            code=code,
            code_verifier=verifier,
            redirect_uri=self.config.callback,
        )

    def renew(self, refresh):
        return self.grant(grant_type="refresh_token", refresh_token=refresh)

    def revoke(self, refresh):
        if not refresh:
            return
        try:
            self.http.post(
                AUTH + "/revoke",
                auth=(self.config.client_id, self.config.secret),
                data={"token": refresh, "token_type_hint": "refresh_token"},
            )
        except httpx.HTTPError:
            pass  # Local disconnect must work even when Riot is offline.

    def daily(self, access: str, shard: str, expected_subject: str | None = None):
        if shard not in SHARDS:
            raise Unavailable("region")
        headers = {"Authorization": "Bearer " + access}
        identity = self.request("GET", AUTH + "/userinfo", headers=headers)
        try:
            subject = str(UUID(self.value(identity, "sub")))
        except (ValueError, Unavailable):
            raise Unavailable("identity") from None
        if expected_subject is not None and subject != expected_subject:
            raise Unavailable("reauth")
        result = self.request("POST", ENTITLEMENTS, headers=headers, json={})
        headers["X-Riot-Entitlements-JWT"] = self.value(result, "entitlements_token")
        captured = int(time.time())
        body = self.request(
            "POST",
            f"https://pd.{shard}.a.pvp.net/store/v3/storefront/{subject}",
            headers=headers,
            json={},
        )
        try:
            shop = Snapshot.model_validate(convert(body, captured))
            shop.check(int(time.time()))
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise Unavailable("format", 300) from None
        return subject, shop, captured
