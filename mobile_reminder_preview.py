"""Candidate mobile reminder proposal only, with no network or execution.

A verified transport may call preview; only a trusted local owner may manage
consent. Existing AssistantStore.create_proposal owns reminder parsing and
staging; desktop decide_proposal remains the only action/confirmation path.
"""
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import sqlite3
from uuid import UUID, uuid4

from assistant_api import proposal_timezone
from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from mobile_grants import MobileGrantStore, _ID, _match
from mobile_policy import _text, _uuid
from mobile_sessions import _digest

CONSENT_TTL_SECONDS = 15 * 60
MAX_REQUESTS_PER_CONSENT = 8
_MAX_TRACKED_TEXT = 2048


def _now():
    return datetime.now(timezone.utc)


def _source_id(session_digest, thread_id, client_id):
    return sha256(b"dot-mobile-reminder-v1\0" + session_digest
                  + bytes.fromhex(thread_id) + UUID(client_id).bytes).hexdigest()[:32]


class MobileReminderPreview:
    """Bind a fixed proposal store and a separate mobile consent database.

    The candidate is off by default and knows neither a provider, action service,
    nor general API dispatcher. Lock order: mobile DB -> assistant DB.
    """

    def __init__(self, store, grants, *, workspace_scope, owner_timezone,
                 enabled=False, now=_now):
        if (type(store) is not AssistantStore or type(grants) is not MobileGrantStore
                or type(workspace_scope) is not str or workspace_scope != grants._workspace):
            raise ValueError("fixed local workspace and stores required")
        self._owner_timezone = owner_timezone
        self._zone = proposal_timezone(owner_timezone)
        self._store, self._grants, self._sessions = store, grants, grants._sessions
        self._scope, self._now, self._enabled = workspace_scope, now, enabled is True
        if self._enabled:
            with self._sessions._tx() as db:
                if not self._grants._bound(db):
                    raise ValueError("wrong local workspace")
                db.execute("""CREATE TABLE IF NOT EXISTS mobile_reminder_consent(
                    device_id TEXT NOT NULL, thread_id TEXT NOT NULL, consent_ref TEXT NOT NULL,
                    expires_at INTEGER NOT NULL, PRIMARY KEY(device_id,thread_id)) WITHOUT ROWID""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_reminder_thread_cleanup
                    AFTER DELETE ON mobile_object_grant WHEN OLD.kind='thread' BEGIN
                        DELETE FROM mobile_reminder_consent
                        WHERE device_id=OLD.device_id AND thread_id=OLD.object_id;
                    END""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_reminder_device_cleanup
                    AFTER DELETE ON mobile_device BEGIN
                        DELETE FROM mobile_reminder_consent WHERE device_id=OLD.device_id;
                    END""")
            # Keep the deterministic message/source binding in the same DB and
            # transaction as the actual message. No mutable client metadata
            # can change the clock anchor or timezone during crash recovery.
            with self._store._tx(True):
                self._store._db.execute("""CREATE TABLE IF NOT EXISTS assistant_mobile_reminder_source(
                    message_id TEXT PRIMARY KEY REFERENCES assistant_messages(id),
                    consent_ref TEXT NOT NULL, owner_zone TEXT NOT NULL) WITHOUT ROWID""")
                self._store._db.execute("""CREATE INDEX IF NOT EXISTS assistant_mobile_reminder_by_consent
                    ON assistant_mobile_reminder_source(consent_ref)""")

    def _thread_granted(self, db, device, thread):
        return self._grants._live(db, device) and db.execute(
            """SELECT 1 FROM mobile_object_grant
               WHERE device_id=? AND object_id=? AND kind='thread'""",
            (device, thread)).fetchone() is not None

    def grant(self, device, thread, *, confirmed=False):
        """Local only: explicitly approve future reminder requests, not effects."""
        if (not self._enabled or confirmed is not True
                or not _match(_ID, device) or not _match(_ID, thread)):
            return None
        try:
            with self._sessions._tx() as db:
                if not self._thread_granted(db, device, thread):
                    return None
                with self._store._tx():
                    self._store._one("threads", thread)
                now = self._sessions._checked_time(db)
                if now is None:
                    return None
                ref = uuid4().hex
                db.execute("""INSERT INTO mobile_reminder_consent VALUES(?,?,?,?)
                    ON CONFLICT(device_id,thread_id) DO UPDATE
                    SET consent_ref=excluded.consent_ref, expires_at=excluded.expires_at""",
                    (device, thread, ref, now + CONSENT_TTL_SECONDS))
                return ref
        except (ValueError, sqlite3.Error):
            return None

    def revoke(self, device, thread):
        """Local only: remove this consent, not phone read rights or reminders."""
        if not self._enabled or not _match(_ID, device) or not _match(_ID, thread):
            return False
        try:
            with self._sessions._tx() as db:
                return self._grants._bound(db) and db.execute("""DELETE FROM mobile_reminder_consent
                    WHERE device_id=? AND thread_id=?""", (device, thread)).rowcount == 1
        except sqlite3.Error:
            return False

    def _reserve_source(self, message, thread, text, moment, ref):
        with self._store._tx(True):
            db = self._store._db
            previous = db.execute("""SELECT m.thread_id,m.role,m.text,s.consent_ref,s.owner_zone
                FROM assistant_messages m LEFT JOIN assistant_mobile_reminder_source s ON s.message_id=m.id
                WHERE m.id=?""", (message,)).fetchone()
            if previous is not None:
                return tuple(previous) == (thread, "user", text, ref, self._owner_timezone)
            if db.execute("SELECT count(*) FROM assistant_mobile_reminder_source WHERE consent_ref=?",
                          (ref,)).fetchone()[0] >= MAX_REQUESTS_PER_CONSENT:
                return False
            match = propose(text, now=datetime.fromisoformat(moment), tz=self._zone)
            if (match.get("status") != "proposal" or match.get("kind") != "reminder"
                    or match.get("requires_confirmation") is not True):
                return False
            self._store._one("threads", thread)
            self._store._insert("messages", id=message, thread_id=thread, role="user",
                                text=text, created_at=moment)
            db.execute("INSERT INTO assistant_mobile_reminder_source VALUES(?,?,?)",
                       (message, ref, self._owner_timezone))
            return True

    def preview(self, session_secret, csrf_secret, thread, consent_ref, client_id,
                text, *, trusted_origin=False):
        """Return only the resulting state; never return chat/IDs or vote on a draft."""
        if (not self._enabled or trusted_origin is not True
                or not _match(_ID, thread) or not _match(_ID, consent_ref)
                or not _uuid(client_id) or not _text(text, _MAX_TRACKED_TEXT)):
            return None
        session_digest, csrf_digest = _digest("session", session_secret), _digest("csrf", csrf_secret)
        if session_digest is None or csrf_digest is None:
            return None
        try:
            session = self._sessions.authorize_write(session_secret, csrf_secret)
            if session is None or session.workspace_scope != self._scope:
                return None
            with self._sessions._tx() as db:
                device = session.device_id
                if not self._thread_granted(db, device, thread):
                    return None
                row = db.execute("""SELECT d.session_digest,d.csrf_digest,r.consent_ref,r.expires_at
                    FROM mobile_device d JOIN mobile_reminder_consent r ON r.device_id=d.device_id
                    WHERE d.device_id=? AND r.thread_id=?""", (device, thread)).fetchone()
                now = self._sessions._checked_time(db)
                if (row is None or now is None or row[3] <= now
                        or not compare_digest(row[0], session_digest)
                        or not compare_digest(row[1], csrf_digest)
                        or not compare_digest(row[2], consent_ref)):
                    return None
                source, moment = _source_id(session_digest, thread, client_id), utc(self._now())
                if not self._reserve_source(source, thread, text.strip(), moment, consent_ref):
                    return None
                made = self._store.create_proposal(thread, source, tz=self._zone, now=moment)
                row = made.get("proposal")
                if row is None or row.get("kind") != "reminder":
                    return None
                return {"state": row["state"], "requires_desktop_confirmation": row["state"] == "pending"}
        except (ValueError, OverflowError, sqlite3.Error):
            return None
