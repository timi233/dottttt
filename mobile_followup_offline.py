"""Offline-only synthetic proof of explicit mobile conversation send consent.

No listener, HTTP dispatcher, retry facility, task/tool execution, history
export or configured inference. Frontend/transport must separately verify the
request's origin and get explicit local consent for an exact device + thread.
"""
from hashlib import sha256
from hmac import compare_digest
import sqlite3
from uuid import UUID, uuid4

from assistant_api import AssistantAPI, OFFLINE
from assistant_store import AssistantStore
from mobile_grants import MobileGrantStore, _ID, _match
from mobile_policy import _text, _uuid
from mobile_sessions import _digest


def _op_id(session_digest, thread_id, client_id):
    material = b"dottttt-mobile-followup-v1\0" + session_digest + bytes.fromhex(thread_id)
    return str(UUID(bytes=sha256(material + UUID(client_id).bytes).digest()[:16], version=4))


class OfflineMobileFollowup:
    """Allow one operation only: append tracked text to an explicitly shared thread.

    A tagged offline receipt already supported by the desktop is returned. No
    newly created remote entry point may hold or invoke the owner consent APIs.
    The assistant instance must be the exact, fixed offline AssistantAPI owned
    by this workspace. Production model dispatch is intentionally not wired.
    """

    def __init__(self, grants, assistant, *, workspace_scope, enabled=False):
        if (type(grants) is not MobileGrantStore or type(assistant) is not AssistantAPI
                or type(assistant.store) is not AssistantStore or type(workspace_scope) is not str
                or workspace_scope != grants._workspace):
            raise ValueError("fixed local workspace and owner components required")
        self._grants = grants
        self._sessions = grants._sessions
        self._assistant = assistant
        self._enabled = enabled is True and assistant.model is None
        if self._enabled:
            with self._sessions._tx() as db:
                if not grants._bound(db):
                    raise ValueError("wrong local workspace")
                db.execute("""CREATE TABLE IF NOT EXISTS mobile_followup_consent(
                    device_id TEXT NOT NULL, thread_id TEXT NOT NULL, consent_ref TEXT NOT NULL,
                    PRIMARY KEY(device_id,thread_id)) WITHOUT ROWID""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_followup_thread_cleanup
                    AFTER DELETE ON mobile_object_grant WHEN OLD.kind='thread' BEGIN
                      DELETE FROM mobile_followup_consent
                      WHERE device_id=OLD.device_id AND thread_id=OLD.object_id;
                    END""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_followup_device_cleanup
                    AFTER DELETE ON mobile_device BEGIN
                      DELETE FROM mobile_followup_consent WHERE device_id=OLD.device_id;
                    END""")
                db.execute("""DELETE FROM mobile_followup_consent WHERE NOT EXISTS (
                    SELECT 1 FROM mobile_object_grant g
                    JOIN mobile_device d ON d.device_id=g.device_id
                    WHERE g.device_id=mobile_followup_consent.device_id AND g.kind='thread'
                    AND g.object_id=mobile_followup_consent.thread_id)""")

    @staticmethod
    def _thread_granted(db, device_id, thread_id):
        return db.execute("""SELECT 1 FROM mobile_object_grant
            WHERE device_id=? AND kind='thread' AND object_id=?""",
            (device_id, thread_id)).fetchone() is not None

    def _offline(self):
        # Never hold the authorization transaction across model work. Recheck
        # the trusted configuration at each command as an additional guard.
        return self._enabled and self._assistant.model is None

    def grant_send(self, device_id, thread_id, *, confirmed=False):
        """Trusted local owner only; returns a fresh consent ref for exact handoff."""
        if (not self._offline() or confirmed is not True
                or not _match(_ID, device_id) or not _match(_ID, thread_id)):
            return None
        # Lock order: session DB -> AssistantStore. Never call while the
        # AssistantStore or AssistantAPI's per-thread lock is already held.
        try:
            with self._sessions._tx() as db:
                if not self._grants._live(db, device_id) or not self._thread_granted(db, device_id, thread_id):
                    return None
                with self._assistant.store._tx():
                    if self._assistant.store._db.execute(
                            "SELECT 1 FROM assistant_threads WHERE id=?", (thread_id,)).fetchone() is None:
                        return None
                ref = uuid4().hex
                db.execute("""INSERT INTO mobile_followup_consent VALUES (?,?,?)
                    ON CONFLICT(device_id,thread_id)
                    DO UPDATE SET consent_ref=excluded.consent_ref""", (device_id, thread_id, ref))
                return ref
        except (sqlite3.Error, ValueError):
            return None

    def revoke_send(self, device_id, thread_id):
        """Trusted local owner only; the existing thread status scope is unchanged."""
        if not self._enabled or not _match(_ID, device_id) or not _match(_ID, thread_id):
            return False
        try:
            with self._sessions._tx() as db:
                return self._grants._bound(db) and db.execute(
                    "DELETE FROM mobile_followup_consent WHERE device_id=? AND thread_id=?",
                    (device_id, thread_id)).rowcount == 1
        except (sqlite3.Error, ValueError):
            return False

    def send(self, session_secret, csrf_secret, thread_id, consent_ref, client_id, text,
             *, trusted_origin=False):
        """Return a bounded receipt or identical None denial; no history or IDs."""
        if (not self._offline() or trusted_origin is not True
                or not _match(_ID, thread_id) or not _match(_ID, consent_ref)
                or not _uuid(client_id) or not _text(text, 8000)):
            return None
        session_digest = _digest("session", session_secret)
        csrf_digest = _digest("csrf", csrf_secret)
        if session_digest is None or csrf_digest is None:
            return None
        try:
            # Use the store's real session+CSRF validation, then recheck both
            # digests with exact ownership inside the same serialized mobile
            # consent transaction as local tracked acceptance.
            session = self._sessions.authorize_write(session_secret, csrf_secret)
            if session is None or session.workspace_scope != self._grants._workspace:
                return None
            with self._sessions._tx() as db:
                device_id = session.device_id
                if not self._grants._live(db, device_id) or not self._thread_granted(db, device_id, thread_id):
                    return None
                live = db.execute("SELECT session_digest,csrf_digest FROM mobile_device WHERE device_id=?",
                                  (device_id,)).fetchone()
                if (not live or not compare_digest(live[0], session_digest)
                        or not compare_digest(live[1], csrf_digest)):
                    return None
                grant = db.execute("""SELECT consent_ref FROM mobile_followup_consent
                    WHERE device_id=? AND thread_id=?""", (device_id, thread_id)).fetchone()
                if not grant or not compare_digest(grant[0], consent_ref) or not self._offline():
                    return None
                # A fresh consent ref invalidates a pre-revocation request, but
                # does not change the operation ID. Reusing an accepted client
                # ID never appends twice on this session and thread.
                op = _op_id(session_digest, thread_id, client_id)
                view = self._assistant._tracked_turn(thread_id, op, text=text.strip())
                if view["state"] == "complete" and view["assistant_message"]["text"] == OFFLINE:
                    return {"state": "saved_without_model", "reply": OFFLINE}
                if view["state"] in {"pending", "running", "failed", "unknown", "superseded", "expired"}:
                    return {"state": view["state"]}
                return None
        except (sqlite3.Error, ValueError):
            return None
