"""Candidate local-only consent for one bounded mobile source preview.

No route, listener, download, mobile-side mutation, source enumeration, or
production wiring. The transport must independently enforce origin and emit
plain inert text (never HTML); it must not expose owner-facing methods.
"""
from hashlib import sha256
from hmac import compare_digest
import re

from mobile_backend_local import bind_local_status_backend
from mobile_grants import MobileGrantStore, _ID, _match
from mobile_projection import MAX_FILES
from mobile_sessions import SessionContext, _digest


MAX_TEXT_BYTES = 16 * 1024
_MAX_PER_DEVICE = 32
_SHA256 = re.compile(r"[a-f0-9]{64}")


def _ref(task_id, index):
    return _match(_ID, task_id) and type(index) is int and 0 <= index < MAX_FILES


class LocalMobileSourcePreview:
    """Bind trusted owner components; the mobile call accepts only task+index."""
    def __init__(self, task_grants, *, assistant, workbench):
        if type(task_grants) is not MobileGrantStore:
            raise TypeError("a fixed local grant store is required")
        self._tasks = task_grants
        self._sessions = task_grants._sessions
        self._workspace = task_grants._workspace
        self._workbench = workbench
        self._backend = bind_local_status_backend(
            workspace_scope=self._workspace, assistant=assistant, workbench=workbench)
        with self._sessions._tx() as db:
            if not self._tasks._bound(db):
                raise ValueError("wrong local workspace")
            db.execute("""CREATE TABLE IF NOT EXISTS mobile_source_grant(
                device_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                item_index INTEGER NOT NULL CHECK(item_index >= 0 AND item_index < 32),
                text_digest TEXT NOT NULL CHECK(length(text_digest)=64),
                PRIMARY KEY(device_id,task_id,item_index)
            ) WITHOUT ROWID""")
            # Status-grant replacement starts by deleting old rows, including
            # identical ones. Consequently even an immediate regrant cannot
            # resurrect previous source consent, with or without clock ticks.
            db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_source_task_cleanup
                AFTER DELETE ON mobile_object_grant WHEN OLD.kind='task' BEGIN
                  DELETE FROM mobile_source_grant
                  WHERE device_id=OLD.device_id AND task_id=OLD.object_id;
                END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_source_device_cleanup
                AFTER DELETE ON mobile_device BEGIN
                  DELETE FROM mobile_source_grant WHERE device_id=OLD.device_id;
                END""")
            db.execute("""DELETE FROM mobile_source_grant WHERE NOT EXISTS (
                SELECT 1 FROM mobile_object_grant g
                JOIN mobile_device d ON d.device_id=g.device_id
                WHERE g.device_id=mobile_source_grant.device_id AND g.kind='task'
                AND g.object_id=mobile_source_grant.task_id)""")

    @staticmethod
    def _status_granted(db, device_id, task_id):
        return db.execute("""SELECT 1 FROM mobile_object_grant
                WHERE device_id=? AND kind='task' AND object_id=?""",
                (device_id, task_id)).fetchone() is not None

    def _source(self, task_id, index):
        # Local status admission is stricter than desktop preview: it excludes
        # Feishu and requires the original local owner scope. Reuse those
        # checks rather than pulling in Workbench's broader desktop lane.
        # Existing Workbench operations serialize updates under this lock.
        with self._workbench.lock:
            row = self._backend.task(self._workspace, task_id)
            if row is None or row["batch_id"] != task_id or row["state"] != "complete":
                return None
            if "files" not in row or index >= len(row["files"]):
                return None
            if row["files"][index]["status"] != "ready":
                return None
            result = self._workbench.preview_source(task_id, index)
        # preview_source already verifies storage, raw bytes/manifest digest,
        # supported original format and strict UTF-8. Consent is for the exact
        # returned normalized text (including empty text; BOM may be removed).
        if type(result) is not dict or set(result) != {"text"} or type(result["text"]) is not str:
            return None
        text = result["text"]
        encoded = text.encode("utf-8")
        if len(encoded) > MAX_TEXT_BYTES:
            return None
        return text, sha256(encoded).hexdigest()

    def approve(self, device_id, task_id, index, displayed_text_digest, *, confirmed=False):
        """Owner only. Require the SHA-256 of the exact UTF-8 text they saw."""
        if (confirmed is not True or not _match(_ID, device_id) or not _ref(task_id, index)
                or type(displayed_text_digest) is not str
                or _SHA256.fullmatch(displayed_text_digest) is None):
            return False
        try:
            # Lock order: session database transaction, Workbench, Assistant.
            # Do not call from inside an already-held app store transaction.
            with self._sessions._tx() as db:
                if not self._tasks._live(db, device_id) or not self._status_granted(db, device_id, task_id):
                    return False
                selected = self._source(task_id, index)
                if selected is None or not compare_digest(selected[1], displayed_text_digest):
                    return False
                current = db.execute("""SELECT 1 FROM mobile_source_grant
                    WHERE device_id=? AND task_id=? AND item_index=?""",
                    (device_id, task_id, index)).fetchone()
                size = db.execute("SELECT count(*) FROM mobile_source_grant WHERE device_id=?",
                                  (device_id,)).fetchone()[0]
                if current is None and size >= _MAX_PER_DEVICE:
                    return False
                db.execute("""INSERT INTO mobile_source_grant VALUES(?,?,?,?)
                    ON CONFLICT(device_id,task_id,item_index)
                    DO UPDATE SET text_digest=excluded.text_digest""",
                    (device_id, task_id, index, displayed_text_digest))
                return True
        except Exception:
            return False

    def revoke(self, device_id, task_id, index):
        """Owner only. Revoke one source without removing task-status access."""
        if not _match(_ID, device_id) or not _ref(task_id, index):
            return False
        try:
            with self._sessions._tx() as db:
                return self._tasks._bound(db) and db.execute("""DELETE FROM mobile_source_grant
                    WHERE device_id=? AND task_id=? AND item_index=?""",
                    (device_id, task_id, index)).rowcount == 1
        except Exception:
            return False

    def preview(self, session_secret, task_id, index, *, trusted_origin=False):
        """Return only plain bounded text, or the same None denial in all cases."""
        if trusted_origin is not True or not _ref(task_id, index):
            return None
        try:
            session = self._sessions.authorize_read(session_secret)
            if type(session) is not SessionContext or session.workspace_scope != self._workspace:
                return None
            with self._sessions._tx() as db:
                device_id = session.device_id
                if not self._tasks._live(db, device_id):
                    return None
                # The original session (not a recycled device ID) must still
                # own this exact digest under the same revocation transaction.
                live = db.execute("SELECT session_digest FROM mobile_device WHERE device_id=?",
                                  (device_id,)).fetchone()
                if not live or not compare_digest(live[0], _digest("session", session_secret)):
                    return None
                if not self._status_granted(db, device_id, task_id):
                    return None
                approved = db.execute("""SELECT text_digest FROM mobile_source_grant
                    WHERE device_id=? AND task_id=? AND item_index=?""",
                    (device_id, task_id, index)).fetchone()
                if not approved:
                    return None
                chosen = self._source(task_id, index)
                if chosen is None or not compare_digest(chosen[1], approved[0]):
                    return None
                return {"text": chosen[0]}
        except Exception:  # Never pass source/status/backend exception details onward.
            return None
