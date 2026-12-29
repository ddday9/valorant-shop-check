"""Telegram-bound handoff and read-through cache. Never hold a SQLite write lock over HTTP."""

import hashlib
import json
import secrets
import time
from contextlib import contextmanager

import httpx
from cryptography.fernet import InvalidToken

import riot
import shop

TERMINAL_ERRORS = {"reauth", "denied", "identity", "entitlements"}

DDL = """
CREATE TABLE IF NOT EXISTS pending (
    uid INTEGER PRIMARY KEY, state_hash TEXT UNIQUE, shard TEXT NOT NULL,
    request BLOB NOT NULL, expires INTEGER NOT NULL, ticket_hash TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS linked (
    uid INTEGER PRIMARY KEY, grant BLOB NOT NULL, retry_at INTEGER NOT NULL DEFAULT 0,
    problem TEXT, lease TEXT
);
"""


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Links:
    def __init__(self, config: riot.Config, db, transport=None):
        self.cfg = config
        self.db = db
        self.transport = transport

    @contextmanager
    def client(self):
        with httpx.Client(
            timeout=6, follow_redirects=False, trust_env=False, transport=self.transport
        ) as http:
            yield riot.Client(self.cfg, http)

    def seal(self, uid, **data):
        return self.cfg.cipher.encrypt(json.dumps({"uid": uid, **data}).encode())

    def read(self, uid, blob):
        try:
            record = json.loads(self.cfg.cipher.decrypt(blob))
        except InvalidToken:
            raise riot.Unavailable("reauth") from None
        if record.pop("uid") != uid:
            raise riot.Unavailable("reauth")
        return record

    def begin(self, uid, shard):
        if shard not in riot.SHARDS:
            raise riot.Unavailable("region")
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = int(time.time())
        with self.db() as conn:
            conn.execute("DELETE FROM pending WHERE expires<=?", (now,))
            conn.execute(
                """INSERT OR REPLACE INTO pending(uid,state_hash,shard,request,expires)
                            VALUES(?,?,?,?,?)""",
                (
                    uid,
                    digest(state),
                    shard,
                    self.seal(uid, verifier=verifier),
                    now + 300,
                ),
            )
        return self.cfg.authorize(state, verifier)

    def callback(self, state, code):
        # The browser only gets a one-use handle. The initiating Telegram user
        # must independently present the handle in a signed start_param.
        ticket = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.db() as conn:
            row = conn.execute(
                """UPDATE pending SET state_hash=NULL WHERE state_hash=? AND expires>?
                                RETURNING uid,request""",
                (digest(state), now),
            ).fetchone()
            if not row:
                raise riot.Unavailable("expired")
            uid, blob = row
            if not code or len(code) > 4096:
                conn.execute("DELETE FROM pending WHERE uid=?", (uid,))
                return None
            request = self.seal(uid, code=code, **self.read(uid, blob))
            conn.execute(
                """UPDATE pending SET request=?,ticket_hash=?,expires=? WHERE uid=?""",
                (request, digest(ticket), now + 120, uid),
            )
        return f"https://t.me/{self.cfg.bot}?startapp=rso_{ticket}"

    def finish(self, uid, ticket):
        with self.db() as conn:
            row = conn.execute(
                """UPDATE pending SET ticket_hash=NULL
                                WHERE uid=? AND ticket_hash=? AND expires>? RETURNING request,shard""",
                (uid, digest(ticket), int(time.time())),
            ).fetchone()
        if not row:
            raise riot.Unavailable("expired")
        request, shard = row
        credentials = self.read(uid, request)
        refresh = None
        old = None
        try:
            with self.client() as api:
                access, refresh = api.exchange(**credentials)
                subject, daily, captured = api.daily(access, shard)
            grant = self.seal(uid, refresh=refresh, subject=subject, shard=shard)
            with self.db() as conn:
                # A new login or DELETE while waiting for Riot cancels this attempt.
                if not conn.execute(
                    "DELETE FROM pending WHERE uid=? AND request=? AND expires>?",
                    (uid, request, int(time.time())),
                ).rowcount:
                    raise riot.Unavailable("expired")
                old = conn.execute(
                    "SELECT grant FROM linked WHERE uid=?", (uid,)
                ).fetchone()
                conn.execute(
                    "INSERT OR REPLACE INTO linked(uid,grant) VALUES (?,?)",
                    (uid, grant),
                )
                shop.save(conn, uid, daily, captured)
        except riot.Unavailable:
            with self.db() as conn:
                conn.execute(
                    "DELETE FROM pending WHERE uid=? AND request=?", (uid, request)
                )
            self.revoke_token(refresh)
            raise
        if old:
            self.revoke(uid, old[0], unless=refresh)

    def revoke_token(self, token):
        if token:
            with self.client() as api:
                api.revoke(token)

    def revoke(self, uid, blob, unless=None):
        try:
            token = self.read(uid, blob)["refresh"]
        except riot.Unavailable:
            return
        if token != unless:
            self.revoke_token(token)

    def refresh_if_due(self, uid):
        now = int(time.time())
        lease = secrets.token_urlsafe(18)
        with self.db() as conn:
            row = conn.execute(
                """UPDATE linked SET retry_at=?,lease=? WHERE uid=? AND retry_at<=?
                              AND NOT EXISTS(SELECT 1 FROM daily WHERE uid=? AND source='riot' AND expires>?)
                              RETURNING grant""",
                (now + 90, lease, uid, now, uid, now),
            ).fetchone()
        if not row:
            return
        grant = row[0]
        rotated = None
        try:
            data = self.read(uid, grant)
            if not data["refresh"]:
                raise riot.Unavailable("reauth")
            with self.client() as api:
                access, rotated = api.renew(data["refresh"])
                # Retain a rotated refresh token even if the shop request fails.
                if rotated:
                    data["refresh"] = rotated
                    grant = self.seal(uid, **data)
                _, daily, captured = api.daily(access, data["shard"], data["subject"])
            error = None
            retry_at = 0
        except riot.Unavailable as exc:
            error = exc.reason
            retry_at = int(time.time()) + exc.delay
        with self.db() as conn:
            if error in TERMINAL_ERRORS:
                updated = conn.execute(
                    "DELETE FROM linked WHERE uid=? AND lease=?", (uid, lease)
                ).rowcount
                if updated:
                    conn.execute(
                        "DELETE FROM daily WHERE uid=? AND source='riot'", (uid,)
                    )
            else:
                updated = conn.execute(
                    """UPDATE linked SET grant=?,problem=?,retry_at=?,lease=NULL
                                        WHERE uid=? AND lease=?""",
                    (grant, error, retry_at, uid, lease),
                ).rowcount
                if updated and not error:
                    shop.save(conn, uid, daily, captured)
        if updated and error in TERMINAL_ERRORS:
            self.revoke(uid, grant)
            return error
        if not updated:
            self.revoke_token(rotated)
