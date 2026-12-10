"""Offline pairing/session store for a future private gateway, not an HTTP API.

Only separately protected local owner controls may call new_invite, pending_pair,
approve_pair, reject_pair, devices, revoke, or revoke_all. The future HTTPS adapter handles transport,
CSRF origin/header checks, request rate limits and safe cookie/secret delivery.
Call revoke_all at gateway startup/disable to make restarting fail closed; store
persistence alone is not a gateway (re)start. Use a private local ACL directory.
"""

import base64
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
import os
import re
import secrets
import sqlite3
import stat
import time


INVITE_TTL_S = 120
IDLE_SESSION_TTL_S = 30 * 60
ABSOLUTE_SESSION_TTL_S = 7 * 24 * 60 * 60
MAX_DEVICES = 8
_SCOPE = re.compile(r"[a-zA-Z0-9_-]{1,80}")
_PUBLIC_ID = re.compile(r"[0-9a-f]{32}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_CODE = re.compile(r"[0-9]{6}")


@dataclass(frozen=True, repr=False)
class PairClaim:
    claim_secret: str
    comparison_code: str


@dataclass(frozen=True)
class PendingPair:
    pair_id: str
    comparison_code: str
    expires_at: int


@dataclass(frozen=True, repr=False)
class SessionSecrets:
    device_id: str
    session_secret: str
    csrf_secret: str
    absolute_expires_at: int


@dataclass(frozen=True)
class SessionContext:
    device_id: str
    # Internal server scope: never expose this value to the browser.
    workspace_scope: str


def _timestamp():
    return int(time.time())


def _valid(regex, value):
    return type(value) is str and regex.fullmatch(value) is not None


def _digest(kind, secret):
    if not _valid(_TOKEN, secret):
        return None
    return sha256((kind + ":" + secret).encode("ascii")).digest()


class MobileSessionStore:
    def __init__(self, db_path, workspace_scope, *, now=_timestamp, entropy=secrets.token_bytes):
        if not _valid(_SCOPE, workspace_scope):
            raise ValueError("workspace scope must be a fixed, opaque local identifier")
        self._scope = workspace_scope
        self._now = now
        self._entropy = entropy
        if os.fspath(db_path) in {"", ":memory:"}:
            raise ValueError("a private local database file is required")
        self._path = Path(db_path).absolute()
        try:
            fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if not stat.S_ISREG(self._path.lstat().st_mode):
                raise ValueError("a private regular database file is required") from None
        else:
            os.close(fd)
        with self._tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS mobile_meta(
                one INTEGER PRIMARY KEY CHECK (one = 1),
                workspace TEXT NOT NULL, last_time INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS mobile_pair(
                one INTEGER PRIMARY KEY CHECK (one = 1),
                invite_digest BLOB NOT NULL, expires_at INTEGER NOT NULL,
                pair_id TEXT, claim_digest BLOB, comparison_code TEXT,
                approved INTEGER NOT NULL DEFAULT 0 CHECK (approved IN (0, 1)))""")
            db.execute("""CREATE TABLE IF NOT EXISTS mobile_device(
                device_id TEXT PRIMARY KEY, session_digest BLOB NOT NULL UNIQUE,
                csrf_digest BLOB NOT NULL, absolute_expires_at INTEGER NOT NULL,
                idle_expires_at INTEGER NOT NULL)""")
            existing = db.execute("SELECT workspace FROM mobile_meta WHERE one=1").fetchone()
            if existing is None:
                db.execute("INSERT INTO mobile_meta VALUES (1, ?, ?)",
                           (self._scope, self._read_clock()))
            elif existing["workspace"] != self._scope:
                raise ValueError("session store is bound to a different workspace")

    @contextmanager
    def _tx(self):
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _read_clock(self):
        now = self._now()
        if type(now) is not int or not 0 <= now <= 2**62:
            raise ValueError("invalid session clock")
        return now

    def _checked_time(self, db):
        now = self._read_clock()
        row = db.execute("SELECT last_time FROM mobile_meta WHERE one=1").fetchone()
        # Never revive old credentials on OS clock rollback.
        if now < row["last_time"]:
            return None
        db.execute("UPDATE mobile_meta SET last_time=? WHERE one=1", (now,))
        return now

    def _random(self, size):
        value = self._entropy(size)
        if type(value) is not bytes or len(value) != size:
            raise ValueError("invalid session entropy")
        return value

    def _secret(self):
        return base64.urlsafe_b64encode(self._random(32)).decode("ascii").rstrip("=")

    @staticmethod
    def _pair(db, now):
        return db.execute("SELECT * FROM mobile_pair WHERE one=1 AND expires_at>?", (now,)).fetchone()

    def new_invite(self):
        """Local owner only. Replace the outstanding invite/claim, not devices."""
        with self._tx() as db:
            now = self._checked_time(db)
            if now is None:
                return None
            secret = self._secret()
            db.execute("DELETE FROM mobile_pair")
            db.execute("INSERT INTO mobile_pair (one, invite_digest, expires_at) VALUES (1, ?, ?)",
                       (_digest("invite", secret), now + INVITE_TTL_S))
            return secret

    def claim_invite(self, invite_secret):
        """Phone step: reserving an invite does not authorize app access."""
        digest = _digest("invite", invite_secret)
        if digest is None:
            return None
        with self._tx() as db:
            now = self._checked_time(db)
            row = self._pair(db, now) if now is not None else None
            if row is None or row["claim_digest"] is not None or not compare_digest(digest, row["invite_digest"]):
                return None
            pair_id = self._random(16).hex()
            secret = self._secret()
            # A visual comparison code, not an auth factor; approval needs the
            # trusted local owner channel and the separate 256-bit claim secret.
            code = f"{int.from_bytes(self._random(4), 'big') % 1_000_000:06d}"
            db.execute("UPDATE mobile_pair SET pair_id=?, claim_digest=?, comparison_code=? WHERE one=1",
                       (pair_id, _digest("claim", secret), code))
            return PairClaim(secret, code)

    def pending_pair(self):
        """Local owner only. Return no invitation/claim/session credentials."""
        with self._tx() as db:
            now = self._checked_time(db)
            row = self._pair(db, now) if now is not None else None
            if row is None or row["pair_id"] is None or row["approved"]:
                return None
            return PendingPair(row["pair_id"], row["comparison_code"], row["expires_at"])

    def approve_pair(self, pair_id, comparison_code):
        """Local owner only; adapter calls after owner checks the phone code."""
        if not _valid(_PUBLIC_ID, pair_id) or not _valid(_CODE, comparison_code):
            return False
        with self._tx() as db:
            now = self._checked_time(db)
            row = self._pair(db, now) if now is not None else None
            if (row is None or row["pair_id"] != pair_id or row["approved"]
                    or not compare_digest(comparison_code, row["comparison_code"])):
                return False
            db.execute("UPDATE mobile_pair SET approved=1 WHERE one=1")
            return True

    def reject_pair(self, pair_id):
        """Local owner only. Cancel this pending/approved-but-unexchanged claim."""
        if not _valid(_PUBLIC_ID, pair_id):
            return False
        with self._tx() as db:
            return db.execute("DELETE FROM mobile_pair WHERE pair_id=?", (pair_id,)).rowcount == 1

    def redeem_claim(self, claim_secret):
        """Phone step: atomically exchange one separately approved claim."""
        digest = _digest("claim", claim_secret)
        if digest is None:
            return None
        with self._tx() as db:
            now = self._checked_time(db)
            row = self._pair(db, now) if now is not None else None
            if row is None or not row["approved"] or not compare_digest(digest, row["claim_digest"]):
                return None
            db.execute("DELETE FROM mobile_device WHERE absolute_expires_at<=? OR idle_expires_at<=?", (now, now))
            if db.execute("SELECT count(*) FROM mobile_device").fetchone()[0] >= MAX_DEVICES:
                return None
            device_id, session, csrf = self._random(16).hex(), self._secret(), self._secret()
            absolute = now + ABSOLUTE_SESSION_TTL_S
            db.execute("INSERT INTO mobile_device VALUES (?, ?, ?, ?, ?)",
                       (device_id, _digest("session", session), _digest("csrf", csrf),
                        absolute, now + IDLE_SESSION_TTL_S))
            db.execute("DELETE FROM mobile_pair")
            return SessionSecrets(device_id, session, csrf, absolute)

    def _authorize(self, session_secret, csrf_secret, write):
        digest = _digest("session", session_secret)
        proof = _digest("csrf", csrf_secret) if write else None
        if digest is None or (write and proof is None):
            return None
        with self._tx() as db:
            now = self._checked_time(db)
            if now is None:
                return None
            row = db.execute("SELECT * FROM mobile_device WHERE session_digest=?", (digest,)).fetchone()
            if (row is None or now >= min(row["absolute_expires_at"], row["idle_expires_at"])
                    or write and not compare_digest(proof, row["csrf_digest"])):
                return None
            db.execute("UPDATE mobile_device SET idle_expires_at=? WHERE device_id=?",
                       (min(row["absolute_expires_at"], now + IDLE_SESSION_TTL_S), row["device_id"]))
            return SessionContext(row["device_id"], self._scope)

    def authorize_read(self, session_secret):
        return self._authorize(session_secret, None, False)

    def authorize_write(self, session_secret, csrf_secret):
        return self._authorize(session_secret, csrf_secret, True)

    def devices(self):
        """Local owner only, only opaque IDs; not a public identity inventory."""
        with self._tx() as db:
            now = self._checked_time(db)
            if now is None:
                return ()
            return tuple(row[0] for row in db.execute(
                "SELECT device_id FROM mobile_device WHERE absolute_expires_at>? AND idle_expires_at>? ORDER BY device_id",
                (now, now)))

    def revoke(self, device_id):
        """Local owner only. Idempotent result; never depends on wall time."""
        if not _valid(_PUBLIC_ID, device_id):
            return False
        with self._tx() as db:
            return db.execute("DELETE FROM mobile_device WHERE device_id=?", (device_id,)).rowcount == 1

    def revoke_all(self):
        """Local owner/gateway lifecycle only. Invalidate devices and pairings."""
        with self._tx() as db:
            db.execute("DELETE FROM mobile_pair")
            return db.execute("DELETE FROM mobile_device").rowcount
