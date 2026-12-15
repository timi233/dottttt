"""Default-off native attachment admission for one linked first-party task.

This is not a listener, a route, a pairing/credential issuer, a file reader,
or a generic uploader. A checked paired session with write proof AND a separate
native owner's short-lived task receipt are needed. Workbench/Inbox alone
store attachments, enqueue the finished batch and publish a local result.
The only eligible task is an explicit, already-linked, deterministic literal
field lookup. Doc bytes do not enter chat, an assistant prompt or a model.
"""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest, digest as mac
import json
from os import getpid
from pathlib import Path
import re
from secrets import token_bytes, token_urlsafe
import sqlite3
from threading import get_ident
from time import monotonic
from unicodedata import category
from weakref import WeakSet

from assistant_store import AssistantStore, TURN_ID
from inbox import _NativeAttachmentReservation, _filename, _scope_key
from literal_fields import requested
from mobile_backend_local import bind_local_status_backend, _main_database
from mobile_grants import _ID, _match
from mobile_owner_workspace import _Workspace
from mobile_pairing_owner import PairedPhone
from mobile_readonly_protocol import TrustedMobileEndpoint
from mobile_sessions import IDLE_SESSION_TTL_S, MAX_DEVICES, _digest
from server import FILE_LIMIT, Problem, Workbench, _NativeAttachmentIntent, text_file


MAX_ATTACHMENT_COUNT = 8
MAX_ACTIVE_GRANTS = 8
_WORKBENCH_LOCK_SECONDS = .25
_NATIVE_PROOF_SECONDS = 1.0
ATTACHMENT_GRANT_SECONDS = 15 * 60
BROWSER_ATTACHMENT_PROOF_SECONDS = 45
_BROWSER_PROOF = re.compile(r"[A-Za-z0-9_-]{66}\Z")
_BROWSER_DOMAIN = b"dot.mobile.browser.attachments.upload.v1\0"
_BROWSER_VERSION = b"\x01"
_RESULT_VERSION = b"\x02"
_RESULT_DOMAIN = b"dot.mobile.browser.attachments.result.v1\0"
_EVENT = re.compile(r"fp-attachment-v1:([0-9a-f-]{36}):([0-9a-f]{64})\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_EXTENSIONS = frozenset({".txt", ".log"})
_ERRORS = (OSError, RuntimeError, sqlite3.Error, ValueError, TypeError, KeyError, Problem)


@dataclass(frozen=True, repr=False)
class MobileAttachmentGrantReceipt:
    """Native handoff only. A reference alone is not a bearer credential."""
    reference: str
    expires_at: int


@dataclass(frozen=True)
class MobileAttachmentReceipt:
    """Counts only; never return names, content, hashes, history or task results."""
    expected: int
    received: int
    state: str
    duplicate: bool


@dataclass(frozen=True)
class AttachmentOwnerStatus:
    """Native-only view. The private stamp is not a wire selector or credential."""
    expected: int
    received: int
    device_number: int
    receive: str
    result: str
    expires_at: int | None
    _stamp: tuple = field(repr=False)

    def permits(self, action):
        return ((action == "grant" and self.receive == "available")
                or (action == "revoke" and self.receive in ("receiving", "received"))
                or (action == "grant_result" and self.result == "ready")
                or (action == "revoke_result" and self.result == "shared"))


@dataclass(frozen=True, repr=False)
class _Task:
    instruction_digest: bytes
    state: str
    files: tuple
    scope: str
    outcome: str | None


@dataclass(frozen=True, repr=False)
class _ResultConsent:
    device_id: str
    session_digest: bytes
    attachment_generation: bytes
    result_digest: bytes
    generation: bytes
    expires_at: int


def _result_digest(rows):
    return sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")).digest()


def _is_hex_id(value):
    return _match(_ID, value)


def _event_id(value):
    return type(value) is str and len(value) == 36 and TURN_ID.fullmatch(value) is not None


def _visible(value, *, simple=False):
    allowed = "" if simple else "\r\n\t"
    return all(c in allowed or category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value)


def _safe_file(name, data):
    if (type(name) is not str or not 1 <= len(name) <= 255 or type(data) is not bytes
            or not 1 <= len(data) <= FILE_LIMIT or name != name.strip() or ":" in name
            or not _visible(name, simple=True)):
        return False
    try:
        _filename(name)  # basename only; never read/open a supplied path
        name.encode("utf-8")
        if Path(name).suffix.lower() not in _EXTENSIONS:
            return False
        text = text_file(name, data)  # same UTF-8 and size gate as Workbench
        return bool(text.strip()) and _visible(text) and "\r" not in text.replace("\r\n", "")
    except (ValueError, Problem):
        return False


@dataclass(frozen=True, repr=False, eq=False)
class _LiveAttachmentAuthority:
    issuer: object
    transaction: sqlite3.Connection
    task_id: str
    expected: int
    device_id: str
    instruction_digest: bytes
    checked_at: int
    expires_at: int
    absolute_session_expiry: int


class _BrowserAttachmentPort:
    """An in-process binding, never built from a browser request."""
    def __init__(self, endpoint, task_id, expected):
        self.endpoint = endpoint
        self._task_id, self._expected = task_id, expected
        self._key = token_bytes(32)
        self._pid = getpid()

    def _mac(self, workspace, thread, grant, device, prefix, result_generation=None):
        fields = (workspace.encode("ascii"), self.endpoint.origin.encode("ascii"),
                  bytes.fromhex(thread), bytes.fromhex(self._task_id), bytes([self._expected]),
                  bytes.fromhex(device["device_id"]), device["session_digest"], device["csrf_digest"],
                  grant["grant_digest"], grant["instruction_digest"], grant["expires_at"].to_bytes(8, "big"),
                  prefix)
        domain = _BROWSER_DOMAIN
        if result_generation is not None:
            domain = _RESULT_DOMAIN
            fields += (result_generation,)
        return mac(self._key, domain + b"".join(
            len(value).to_bytes(2, "big") + value for value in fields), "sha256")

    def _issue(self, workspace, thread, grant, device, now, until, *, result_generation=None):
        version = _BROWSER_VERSION if result_generation is None else _RESULT_VERSION
        prefix = version + now.to_bytes(8, "big") + until.to_bytes(8, "big")
        sealed = prefix + self._mac(workspace, thread, grant, device, prefix, result_generation)
        return urlsafe_b64encode(sealed).decode("ascii").rstrip("=")

    def _panel_scope(self, workspace, thread, grant, device):
        # Opaque equality marker only, distinct from the upload MAC input
        # shape and not accepted as a session, upload or native credential.
        return self._mac(workspace, thread, grant, device, b"panel-scope").hex()

    def _result_scope(self, workspace, thread, grant, device, generation):
        return self._mac(workspace, thread, grant, device, b"result-view", generation).hex()

    def _verify(self, workspace, thread, grant, device, proof, now, limit, *, result_generation=None):
        if type(proof) is not str or len(proof) != 66 or not _BROWSER_PROOF.fullmatch(proof):
            return None
        raw = urlsafe_b64decode(proof + "==")
        version = _BROWSER_VERSION if result_generation is None else _RESULT_VERSION
        if (len(raw) != 49 or raw[:1] != version
                or urlsafe_b64encode(raw).decode("ascii").rstrip("=") != proof):
            return None
        start = int.from_bytes(raw[1:9], "big")
        end = int.from_bytes(raw[9:17], "big")
        if not start <= now < end <= min(limit, start + BROWSER_ATTACHMENT_PROOF_SECONDS):
            return None
        return end if compare_digest(
            raw[17:], self._mac(workspace, thread, grant, device, raw[:17], result_generation)) else None


class _AttachmentAdmission:
    def __init__(self, workspace, workbench, selected_thread):
        self._workspace = workspace
        self._workbench = workbench
        self._selected = selected_thread
        self._closed = False
        self._sessions, self._grants = workspace._sessions, workspace._grants
        self._database = workbench.db_path
        info = self._database.stat()
        self._identity = info.st_dev, info.st_ino
        with self._sessions._tx() as db:
            if not self._grants._bound(db):
                raise ValueError("wrong private attachment workspace")
            db.execute("""CREATE TABLE IF NOT EXISTS mobile_attachment_key (
                one INTEGER PRIMARY KEY CHECK(one=1), secret BLOB NOT NULL
                   CHECK(typeof(secret)='blob' AND length(secret)=32))""")
            db.execute("INSERT OR IGNORE INTO mobile_attachment_key VALUES(1,?)", (token_bytes(32),))
            db.execute("""CREATE TABLE IF NOT EXISTS mobile_attachment_grant (
                task_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                session_digest BLOB NOT NULL, grant_digest BLOB NOT NULL, expected INTEGER NOT NULL,
                instruction_digest BLOB NOT NULL, expires_at INTEGER NOT NULL)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_attachment_device_cleanup
                AFTER DELETE ON mobile_device BEGIN
                    DELETE FROM mobile_attachment_grant WHERE device_id=OLD.device_id;
                END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_attachment_thread_cleanup
                AFTER DELETE ON mobile_object_grant WHEN OLD.kind='thread' BEGIN
                    DELETE FROM mobile_attachment_grant
                       WHERE device_id=OLD.device_id AND thread_id=OLD.object_id;
                END""")
            db.execute("""DELETE FROM mobile_attachment_grant WHERE NOT EXISTS (
                SELECT 1 FROM mobile_device d JOIN mobile_object_grant g USING (device_id)
                 WHERE d.device_id=mobile_attachment_grant.device_id
                   AND d.session_digest=mobile_attachment_grant.session_digest
                   AND g.kind='thread' AND g.object_id=mobile_attachment_grant.thread_id)""")
        self._issued = None
        self._authority_issuer = object()
        self._browser_ports = WeakSet()
        self._result_consents = {}  # Ephemeral: reopening the workspace releases no result.
        self._port = workbench._bind_native_attachments(self._take_intent)

    def close(self):
        """Latch this native adapter closed; normal workspace lifecycle owns unpairing."""
        with self._workspace._lock:
            self._closed = True
            self._issued = None
            self._browser_ports.clear()
            self._result_consents.clear()

    def _take_intent(self, proof):
        # Workbench calls this with its lock held. It must not reacquire the
        # native workspace lock or DB transaction, perform I/O, or retain a
        # reference to its caller. A same-thread opaque proof is single-use.
        issued = self._issued
        if (issued is None or self._closed or issued[0] != get_ident() or issued[1] is not proof):
            return None
        self._issued = None
        # Take only inside the app writer, not just before waiting for it.
        if (not self._alive() or monotonic() >= issued[5]
                or not issued[3] <= self._sessions._read_clock() < issued[4]):
            return None
        return issued[2]

    def _owner_binding(self, secret, device, task_id, expected, instruction):
        return mac(secret, b"dot.mobile.attachment.owner.v1\0"
                   + self._sessions._scope.encode("ascii") + b"\0" + bytes.fromhex(device)
                   + bytes.fromhex(self._selected) + bytes.fromhex(task_id)
                   + bytes([expected]) + instruction, "sha256")

    def _use_native(self, action, *, secret, device, task_id, expected, instruction,
                    issued_at, expires_at, event_id=None, filename=None, data=None):
        if self._issued is not None or not self._alive():
            return False
        binding = self._owner_binding(secret, device, task_id, expected, instruction)
        attempt = object()
        self._issued = (get_ident(), attempt, _NativeAttachmentIntent(
            action, task_id, self._selected, expected, instruction, binding, event_id, filename, data),
            issued_at, expires_at, monotonic() + _NATIVE_PROOF_SECONDS)
        try:
            return self._workbench._apply_native_attachment(self._port, attempt)
        finally:
            self._issued = None

    def _alive(self):
        # _Workspace._ready() can revoke using its own mobile transaction.
        # Never invoke it while already holding the mobile DB writer.
        owner = self._workspace
        try:
            return not self._closed and not owner._closed and owner._readiness() is True
        except Exception:
            return False

    @contextmanager
    def _section(self):
        # Lock order: local owner -> mobile writer -> workbench/inbox.
        # Mobile writer serializes with independent device/thread revokers,
        # not just actions using this instance's process-local owner lock.
        with self._workspace._lock:
            if self._closed or not self._workspace._ready():
                yield None
                return
            with self._sessions._tx() as db:
                if not self._grants._bound(db):
                    yield None
                    return
                now = self._sessions._checked_time(db)
                if now is None or not self._alive():
                    yield None
                    return
                yield db, now

    @contextmanager
    def _app(self):
        wb = self._workbench
        if not wb.lock.acquire(timeout=_WORKBENCH_LOCK_SECONDS):
            yield False
            return
        try:
            same_workbench = self._workspace._workbench() is wb and not wb.stop.is_set()
            identity = self._database.stat()
            if (not self._alive() or not same_workbench
                    or (identity.st_dev, identity.st_ino) != self._identity
                    or Path(_main_database(wb.db)).resolve(strict=True) != self._database):
                yield False
                return
            yield True
        finally:
            wb.lock.release()

    def _scope(self, thread_id, task_id, expected):
        return (type(thread_id) is str and thread_id == self._selected and _is_hex_id(task_id)
                and type(expected) is int and 1 <= expected <= MAX_ATTACHMENT_COUNT)

    @staticmethod
    def _secret(db):
        row = db.execute("SELECT secret FROM mobile_attachment_key WHERE one=1").fetchone()
        key = row["secret"] if row is not None else None
        if type(key) is not bytes or len(key) != 32:
            raise ValueError("private attachment event key unavailable")
        return key

    def _event_key(self, key, *, device, task_id, expected, instruction, event_id, filename, digest):
        # Every variable field has a fixed size or is an existing bounded
        # canonical identifier. Changing grant generation intentionally
        # does not change admission-event identity for this same device/task.
        parts = (self._sessions._scope.encode("ascii"), device.encode("ascii"),
                 self._selected.encode("ascii"), task_id.encode("ascii"),
                 bytes([expected]), instruction, event_id.encode("ascii"),
                 filename.encode("utf-8"), bytes.fromhex(digest))
        proof = mac(key, b"dot.mobile.attachment.event.v1" +
                    b"".join(len(part).to_bytes(2, "big") + part for part in parts), "sha256").hex()
        return f"fp-attachment-v1:{event_id}:{proof}"

    def _task(self, task_id, expected, device, key, *, pinned=None):
        # Read only bounded metadata. No task queries may load the original
        # file bytes, the result, an attachment path, or another task's data.
        wb = self._workbench
        row = wb.db.execute("""SELECT b.scope,b.state,b.expected,b.instruction,w.thread,w.outcome
            FROM workbench_tasks w JOIN batches b ON b.id=w.id
            JOIN workbench_chat_task_links l ON l.task_id=w.id
            JOIN assistant_threads c ON c.id=l.assistant_thread_id
            LEFT JOIN workbench_feishu_jobs f ON f.id=w.id
            WHERE w.id=? AND c.id=? AND f.id IS NULL AND length(CAST(b.instruction AS BLOB))<=8192
              AND NOT EXISTS (SELECT 1 FROM workbench_chat_batch_requests r WHERE r.batch_id=b.id)
        """, (task_id, self._selected)).fetchone()
        if (row is None or row["expected"] != expected or not _is_hex_id(row["thread"])
                or row["scope"] != _scope_key(wb.scope(row["thread"]))
                or row["state"] not in ("collecting", "queued")
                or (row["state"] == "collecting" and row["outcome"] is not None)
                or requested(row["instruction"]) is None):
            return None
        fingerprint = sha256(row["instruction"].encode("utf-8")).digest()
        if pinned is not None and (type(pinned) is not bytes or not compare_digest(pinned, fingerprint)):
            return None
        files = wb.db.execute("""SELECT event_id,filename,digest,scope,length(content) AS size
            FROM files
            WHERE batch_id=? ORDER BY seq LIMIT ?
        """, (task_id, expected + 1)).fetchall()
        if len(files) > expected or (len(files) == expected) != (row["state"] == "queued"):
            return None
        used = set()
        for item in files:
            event = item["event_id"]
            m = _EVENT.fullmatch(event) if type(event) is str and len(event) == 118 else None
            if (item["scope"] != row["scope"] or m is None or not _event_id(m[1]) or m[1] in used
                    or type(item["digest"]) is not str or _HASH.fullmatch(item["digest"]) is None
                    or type(item["filename"]) is not str or not 1 <= len(item["filename"]) <= 255
                    or type(item["size"]) is not int or not 1 <= item["size"] <= FILE_LIMIT
                    or not compare_digest(event, self._event_key(
                        key, device=device, task_id=task_id, expected=expected,
                        instruction=fingerprint, event_id=m[1], filename=item["filename"], digest=item["digest"]))):
                return None
            used.add(m[1])
        return _Task(fingerprint, row["state"], tuple(files), row["scope"], row["outcome"])

    def _device(self, db, now, identifier):
        return db.execute("""SELECT d.* FROM mobile_device d
            JOIN mobile_object_grant g ON g.device_id=d.device_id
            WHERE d.device_id=? AND g.kind='thread' AND g.object_id=?
                  AND d.absolute_expires_at>? AND d.idle_expires_at>?
        """, (identifier, self._selected, now, now)).fetchone()

    def _owner_status_locked(self, db, now, phone, task_id, expected):
        device = self._device(db, now, phone.device_id)
        if device is None:
            return None
        visible = tuple(row[0] for row in db.execute("""SELECT device_id FROM mobile_device
            WHERE absolute_expires_at>? AND idle_expires_at>? ORDER BY device_id LIMIT ?""",
            (now, now, MAX_DEVICES + 1)))
        if not 1 <= len(visible) <= MAX_DEVICES or phone.device_id not in visible:
            return None
        active = db.execute("""SELECT * FROM mobile_attachment_grant WHERE task_id=? AND expires_at>?""",
                            (task_id, now)).fetchone()
        grant, until, consent = None, None, None
        if active is not None:
            resolved = self._grant_and_device(db, now, task_id, expected, device["session_digest"])
            if resolved is None:
                return None  # Do not show another phone's task or grant.
            grant, _, until = resolved
            result = self._result_consents.get(task_id)
            if self._matches_result(result, grant, device, now):
                consent = result
        secret = self._secret(db)
        with self._app() as app:
            task = self._task(task_id, expected, phone.device_id, secret,
                              pinned=grant["instruction_digest"] if grant is not None else None) if app else None
            if task is None:
                return None
            wb = self._workbench
            reservation = wb.core._reservation_row(wb.db, task_id)
            candidate = _NativeAttachmentReservation(task_id, task.scope, self._selected, expected,
                task.instruction_digest, self._owner_binding(secret, phone.device_id, task_id, expected,
                                                             task.instruction_digest))
            if ((reservation is None and (task.files or grant is not None))
                    or (reservation is not None and reservation != candidate)):
                return None
            ready = task.outcome == "complete" and wb.db.execute("""SELECT 1 FROM workbench_mobile_literal_results m
                JOIN workbench_tasks w ON w.id=m.task_id
                WHERE m.task_id=? AND w.error IS NULL AND w.result IS NOT NULL
                    AND typeof(m.projection)='blob' AND length(m.projection) BETWEEN 2 AND 4096""",
                (task_id,)).fetchone() is not None
        checked = self._sessions._read_clock()
        device_limit = min(device["absolute_expires_at"], device["idle_expires_at"])
        if not self._alive() or not now <= checked < min(until or device_limit, device_limit):
            return None
        receive = ("receiving" if task.state == "collecting" else "received") if grant is not None else (
                   "available" if task.state == "collecting" else "ended")
        if task.outcome == "failed":
            result_state = "failed"
        elif ready:
            result_state = "shared" if consent is not None else "ready" if grant is not None else "ended"
        elif task.state == "queued" and task.outcome != "complete":
            result_state = "processing"
        elif task.state == "queued":
            result_state = "unavailable"
        else:
            result_state = "waiting"
        # Session and generation equality fences live grants across modal
        # dialogs; no prompt/file/reply/body metadata is rendered.
        stamp = (self._authority_issuer, phone.device_id, self._selected, task_id,
                 device["session_digest"], device["absolute_expires_at"],
                 grant["grant_digest"] if grant is not None else None, consent.generation if consent else None,
                 task.instruction_digest, reservation is not None, task.state, task.outcome)
        return AttachmentOwnerStatus(expected, len(task.files), visible.index(phone.device_id) + 1,
                                     receive, result_state, until, stamp)

    def owner_status(self, phone, *, thread_id, task_id, expected):
        if (type(phone) is not PairedPhone or not _is_hex_id(phone.device_id)
                or not self._scope(thread_id, task_id, expected)):
            return None
        try:
            with self._section() as section:
                if section is not None:
                    return self._owner_status_locked(*section, phone, task_id, expected)
        except _ERRORS:
            return None
        return None

    def _owner_current(self, db, now, phone, task_id, expected, shown, action):
        return (type(shown) is AttachmentOwnerStatus and shown.permits(action)
                and shown == self._owner_status_locked(db, now, phone, task_id, expected))

    def grant(self, phone, *, thread_id, task_id, expected, confirmed=False, _shown=None):
        """Native owner only: grant one exact currently linked literal-lookup task."""
        if (confirmed is not True or type(phone) is not PairedPhone
                or not _is_hex_id(phone.device_id) or not self._scope(thread_id, task_id, expected)):
            return None
        try:
            with self._section() as section:
                if section is None:
                    return None
                db, now = section
                if _shown is not None and not self._owner_current(db, now, phone, task_id, expected, _shown, "grant"):
                    return None
                device = self._device(db, now, phone.device_id)
                if device is None:
                    return None
                db.execute("DELETE FROM mobile_attachment_grant WHERE expires_at<=?", (now,))
                if (db.execute("SELECT 1 FROM mobile_attachment_grant WHERE task_id=?", (task_id,)).fetchone()
                        is not None or db.execute("SELECT count(*) FROM mobile_attachment_grant").fetchone()[0]
                        >= MAX_ACTIVE_GRANTS):
                    return None  # no implicit renew/reassignment of an active grant
                key = self._secret(db)
                with self._app() as app:
                    task = self._task(task_id, expected, phone.device_id, key) if app else None
                    if (task is None or task.state != "collecting" or not self._use_native(
                            "reserve", secret=key, device=phone.device_id, task_id=task_id,
                            expected=expected, instruction=task.instruction_digest, issued_at=now,
                            expires_at=min(device["absolute_expires_at"], device["idle_expires_at"]))):
                        return None
                    # The Inbox reservation already committed. If the mobile
                    # transaction fails below, there is no grant, and the
                    # durable fence cannot be released/claimed by another
                    # device or desktop. A fresh exact owner grant may retry.
                    reference = token_urlsafe(32)
                    until = min(now + ATTACHMENT_GRANT_SECONDS, device["absolute_expires_at"])
                    db.execute("INSERT INTO mobile_attachment_grant VALUES(?,?,?,?,?,?,?,?)",
                               (task_id, phone.device_id, self._selected, device["session_digest"],
                                _digest("attachment-grant", reference), expected, task.instruction_digest, until))
                    out = MobileAttachmentGrantReceipt(reference, until)
            return out if self._alive() else None
        except _ERRORS:
            return None

    def revoke(self, phone, *, thread_id, task_id, confirmed=False, _shown=None):
        """Native owner only. Delete this attachment grant, not the device/bytes."""
        if (confirmed is not True or type(phone) is not PairedPhone or not _is_hex_id(phone.device_id)
                or type(thread_id) is not str or thread_id != self._selected or not _is_hex_id(task_id)):
            return False
        try:
            with self._section() as section:
                if section is None:
                    return False
                db, now = section
                if _shown is not None and (type(_shown) is not AttachmentOwnerStatus or not self._owner_current(
                        db, now, phone, task_id, _shown.expected, _shown, "revoke")):
                    return False
                return db.execute("""DELETE FROM mobile_attachment_grant
                    WHERE task_id=? AND device_id=? AND thread_id=?
                """, (task_id, phone.device_id, self._selected)).rowcount == 1
        except _ERRORS:
            return False

    def _grant_and_device(self, db, now, task_id, expected, session):
        grant = db.execute("""SELECT * FROM mobile_attachment_grant
              WHERE task_id=? AND thread_id=? AND expected=? AND expires_at>?
        """, (task_id, self._selected, expected, now)).fetchone()
        if grant is None or not compare_digest(grant["session_digest"], session):
            return None
        device = self._device(db, now, grant["device_id"])
        if device is None or not compare_digest(device["session_digest"], session):
            return None
        return grant, device, min(grant["expires_at"], device["absolute_expires_at"], device["idle_expires_at"])

    def _read_completed_result(self, db, now, task_id, expected, grant, device, expires_at):
        # Only through the existing one-use Workbench capability, under the
        # current mobile writer and the same original-device checks.
        secret = self._secret(db)
        with self._app() as app:
            task = self._task(task_id, expected, device["device_id"], secret,
                              pinned=grant["instruction_digest"]) if app else None
            if task is None or task.state != "queued" or len(task.files) != expected:
                return None
            rows = self._use_native(
                "result", secret=secret, device=device["device_id"], task_id=task_id,
                expected=expected, instruction=task.instruction_digest, issued_at=now, expires_at=expires_at)
            if (type(rows) is not tuple or not 1 <= len(rows) <= 8 or not self._alive()
                    or not now <= self._sessions._read_clock() < expires_at):
                return None
            return rows

    @staticmethod
    def _matches_result(consent, grant, device, now):
        return (type(consent) is _ResultConsent and consent.expires_at > now
                and consent.device_id == device["device_id"]
                and compare_digest(consent.session_digest, device["session_digest"])
                and compare_digest(consent.attachment_generation, grant["grant_digest"]))

    def grant_result(self, phone, *, thread_id, task_id, expected, confirmed=False, _shown=None):
        """Separate trusted owner decision for this completed native batch only."""
        if (confirmed is not True or type(phone) is not PairedPhone
                or not _is_hex_id(phone.device_id) or not self._scope(thread_id, task_id, expected)):
            return False
        try:
            # Do not register a decision unless the mobile snapshot commits.
            # The same owner lock serializes native revocation and disclosure.
            with self._workspace._lock:
                with self._section() as section:
                    if section is None:
                        return False
                    db, now = section
                    if _shown is not None and not self._owner_current(
                            db, now, phone, task_id, expected, _shown, "grant_result"):
                        return False
                    phone_row = self._device(db, now, phone.device_id)
                    if phone_row is None:
                        return False
                    resolved = self._grant_and_device(db, now, task_id, expected, phone_row["session_digest"])
                    if resolved is None:
                        return False
                    grant, device, limit = resolved
                    if device["device_id"] != phone.device_id:
                        return False
                    for key, saved in tuple(self._result_consents.items()):
                        if saved.expires_at <= now:
                            del self._result_consents[key]
                    current = self._result_consents.get(task_id)
                    if (self._matches_result(current, grant, device, now)
                            or (task_id not in self._result_consents
                                and len(self._result_consents) >= MAX_ACTIVE_GRANTS)):
                        return False  # No implicit renewal.
                    rows = self._read_completed_result(db, now, task_id, expected, grant, device, limit)
                    if rows is None:
                        return False
                    consent = _ResultConsent(device["device_id"], device["session_digest"], grant["grant_digest"],
                                             _result_digest(rows), token_bytes(32), grant["expires_at"])
                if not self._alive() or not now <= self._sessions._read_clock() < limit:
                    return False
                self._result_consents[task_id] = consent
                return True
        except _ERRORS:
            return False

    def revoke_result(self, phone, *, thread_id, task_id, confirmed=False, _shown=None):
        if (confirmed is not True or type(phone) is not PairedPhone or not _is_hex_id(phone.device_id)
                or type(thread_id) is not str or thread_id != self._selected or not _is_hex_id(task_id)):
            return False
        with self._workspace._lock:
            consent = self._result_consents.get(task_id)
            if consent is None or consent.device_id != phone.device_id:
                return False
            if _shown is None:
                del self._result_consents[task_id]
                return True
            try:
                with self._section() as section:
                    if (section is None or type(_shown) is not AttachmentOwnerStatus or not self._owner_current(
                            *section, phone, task_id, _shown.expected, _shown, "revoke_result")):
                        return False
                    del self._result_consents[task_id]
                    return True
            except _ERRORS:
                return False

    def _resolve_result(self, db, now, port, session):
        resolved = self._browser_resolve(db, now, port, session)
        if resolved is None:
            return None
        grant, device, limit = resolved
        consent = self._result_consents.get(port._task_id)
        if not self._matches_result(consent, grant, device, now):
            return None
        return grant, device, consent, min(limit, consent.expires_at)

    def _result_authority(self, db, now, port, session, proof):
        resolved = self._resolve_result(db, now, port, session)
        if resolved is None:
            return None
        grant, device, consent, limit = resolved
        until = port._verify(self._sessions._scope, self._selected, grant, device, proof, now, limit,
                             result_generation=consent.generation)
        return (grant, device, consent, until) if until is not None else None

    def _browser_result(self, port, session_secret, *, proof=None):
        session = _digest("session", session_secret)
        if session is None:
            return None
        try:
            with self._section() as section:
                if section is None:
                    return None
                db, now = section
                resolved = (self._resolve_result(*section, port, session) if proof is None
                            else self._result_authority(*section, port, session, proof))
                if resolved is None:
                    return None
                grant, device, consent, limit = resolved
                owner = self._sessions._scope
                view = port._result_scope(owner, self._selected, grant, device, consent.generation)
                if proof is None:
                    until = min(limit, now + BROWSER_ATTACHMENT_PROOF_SECONDS)
                    proof = port._issue(owner, self._selected, grant, device, now, until,
                                        result_generation=consent.generation)
                    out = dict(expires_at=until, result_proof=proof, result_scope=view,
                               view_scope=port._panel_scope(owner, self._selected, grant, device))
                else:
                    rows = self._read_completed_result(db, now, port._task_id, port._expected, grant, device, limit)
                    if rows is None or not compare_digest(_result_digest(rows), consent.result_digest):
                        return None
                    out = dict(result_scope=view, fields=rows)
            # An interleaved owner action suppresses the response, not the
            # durable task. Do not hold locks across actual TLS delivery.
            with self._section() as section:
                publish = None if section is None else self._result_authority(*section, port, session, proof)
                if publish is None:
                    return None
                _, publish_now = section
            return out if self._alive() and publish_now <= self._sessions._read_clock() < publish[3] else None
        except _ERRORS:
            return None

    def _live_authority(self, db, now, task_id, expected, grant, device, until):
        return _LiveAttachmentAuthority(self._authority_issuer, db, task_id, expected, device["device_id"],
                                        grant["instruction_digest"], now, until, device["absolute_expires_at"])

    def _admit_live(self, authority, event_id, filename, data):
        # A caller cannot carry these fields across transactions, grant
        # generations, or the app writer wait. No wire code calls this directly.
        if (type(authority) is not _LiveAttachmentAuthority or authority.issuer is not self._authority_issuer
                or not authority.transaction.in_transaction or not self._alive()):
            return None
        db = authority.transaction
        task_id, expected, device = authority.task_id, authority.expected, authority.device_id
        payload_hash = sha256(data).hexdigest()
        secret = self._secret(db)
        with self._app() as app:
            task = self._task(task_id, expected, device, secret, pinned=authority.instruction_digest) if app else None
            checked = self._sessions._read_clock()
            if task is None or not self._alive() or not authority.checked_at <= checked < authority.expires_at:
                return None
            bound_event = self._event_key(secret, device=device, task_id=task_id,
                                          expected=expected, instruction=task.instruction_digest,
                                          event_id=event_id, filename=filename, digest=payload_hash)
            # The same original event with changed payload still matches
            # here, so changing bytes cannot fill a second slot.
            matching = next((row for row in task.files if _EVENT.fullmatch(row["event_id"])[1] == event_id), None)
            scope = dict(secret=secret, device=device, task_id=task_id, expected=expected,
                         instruction=task.instruction_digest, issued_at=checked, expires_at=authority.expires_at)
            if matching is not None:
                if (matching["filename"] != filename or not compare_digest(matching["digest"], payload_hash)
                        or not self._use_native("check", **scope)):
                    return None
                out = MobileAttachmentReceipt(expected, len(task.files), task.state, True)
            else:
                if task.state != "collecting" or not self._use_native(
                        "receive", event_id=bound_event, filename=filename, data=data, **scope):
                    return None
                admitted = self._task(task_id, expected, device, secret, pinned=task.instruction_digest)
                if (admitted is None or len(admitted.files) != len(task.files) + 1
                        or admitted.files[-1]["event_id"] != bound_event):
                    return None
                out = MobileAttachmentReceipt(expected, len(admitted.files), admitted.state, False)
        # Only a scoped admission or identical replay refreshes idle; the
        # exact grant generation and browser purpose-proof expiry never move.
        db.execute("UPDATE mobile_device SET idle_expires_at=? WHERE device_id=?",
                   (min(checked + IDLE_SESSION_TTL_S, authority.absolute_session_expiry), device))
        return out

    def receive(self, *, thread_id, task_id, expected, event_id, filename, data, session_secret,
                csrf_secret, grant_reference):
        """Existing native in-process admission with raw trusted write proof."""
        if not self._scope(thread_id, task_id, expected) or not _event_id(event_id):
            return None
        if any(type(value) is not str or len(value) != 43
               for value in (session_secret, csrf_secret, grant_reference)):
            return None
        session = _digest("session", session_secret)
        csrf = _digest("csrf", csrf_secret)
        proof = _digest("attachment-grant", grant_reference)
        if session is None or csrf is None or proof is None or not _safe_file(filename, data):
            return None
        try:
            with self._section() as section:
                if section is None:
                    return None
                db, now = section
                resolved = self._grant_and_device(db, now, task_id, expected, session)
                if resolved is None:
                    return None
                grant, device, until = resolved
                if not compare_digest(grant["grant_digest"], proof) or not compare_digest(device["csrf_digest"], csrf):
                    return None
                authority = self._live_authority(db, now, task_id, expected, grant, device, until)
                out = self._admit_live(authority, event_id, filename, data)
            return out if self._alive() else None
        except _ERRORS:
            return None

    def _bind_browser(self, endpoint, task_id, expected):
        if (type(endpoint) is not TrustedMobileEndpoint
                or not self._scope(self._selected, task_id, expected)):
            return None
        with self._workspace._lock:
            if self._closed or not self._workspace._ready() or len(self._browser_ports) >= MAX_ACTIVE_GRANTS:
                return None
            # A per-instance key also fences another protocol assembly at
            # the exact same endpoint without moving any native grant.
            port = _BrowserAttachmentPort(endpoint, task_id, expected)
            self._browser_ports.add(port)
            return port

    def _browser_resolve(self, db, now, port, session):
        if (type(port) is not _BrowserAttachmentPort or port not in self._browser_ports
                or port._pid != getpid() or not self._alive()):
            return None
        return self._grant_and_device(db, now, port._task_id, port._expected, session)

    def _browser_bootstrap(self, port, session_secret, *, panel=False):
        session = _digest("session", session_secret)
        if session is None:
            return None
        try:
            with self._section() as section:
                if section is None:
                    return None
                db, now = section
                resolved = self._browser_resolve(db, now, port, session)
                if resolved is None:
                    return None
                grant, device, limit = resolved
                until = min(limit, now + BROWSER_ATTACHMENT_PROOF_SECONDS)
                proof = port._issue(self._sessions._scope, self._selected, grant, device, now, until)
                out = {"expected": port._expected, "expires_at": until, "upload_proof": proof}
                if panel is True:
                    # No extra read endpoint or document metadata. Bind this
                    # count to the same live attachment grant and durable
                    # reservation, even across the app-writer lock wait.
                    with self._app() as app:
                        secret = self._secret(db)
                        task = self._task(port._task_id, port._expected, device["device_id"], secret,
                                          pinned=grant["instruction_digest"]) if app else None
                        if task is None or not self._use_native(
                                "check", secret=secret, device=device["device_id"], task_id=port._task_id,
                                expected=port._expected, instruction=task.instruction_digest,
                                issued_at=now, expires_at=until):
                            return None
                        out["received"] = len(task.files)
                        out["view_scope"] = port._panel_scope(self._sessions._scope, self._selected, grant, device)
            if panel is True:
                with self._section() as section:
                    if section is None or self._browser_authority(*section, port, session, proof) is None:
                        return None
            return out if self._alive() else None
        except _ERRORS:
            return None

    def _browser_authority(self, db, now, port, session, proof):
        resolved = self._browser_resolve(db, now, port, session)
        if resolved is None:
            return None
        grant, device, limit = resolved
        until = port._verify(self._sessions._scope, self._selected, grant, device, proof, now, limit)
        if until is None:
            return None
        return self._live_authority(db, now, port._task_id, port._expected, grant, device, until)

    def _browser_receive(self, port, session_secret, proof, event_id, filename, data):
        session = _digest("session", session_secret)
        if session is None or not _event_id(event_id) or not _safe_file(filename, data):
            return None
        try:
            with self._section() as section:
                if section is None:
                    return None
                db, now = section
                authority = self._browser_authority(db, now, port, session, proof)
                if authority is None:
                    return None
                out = self._admit_live(authority, event_id, filename, data)
            if type(out) is not MobileAttachmentReceipt:
                return None
            # A commit is durable even if another owner action wins before
            # response publication. Refuse the receipt in that case, without
            # holding any lock across actual wire delivery.
            with self._section() as section:
                if section is None or self._browser_authority(*section, port, session, proof) is None:
                    return None
            return out if self._alive() else None
        except _ERRORS:
            return None


def open_first_party_attachment_admission(*, enabled=False, workspace=None, assistant=None, thread_id=None):
    """Trusted native assembly only, no argument inspection when off."""
    if enabled is not True:
        return None
    if type(workspace) is not _Workspace or type(assistant) is not AssistantStore or not _is_hex_id(thread_id):
        return None
    try:
        with workspace._lock:
            if not workspace._ready():
                return None
            wb = workspace._workbench()
            backend = bind_local_status_backend(workspace_scope=workspace._grants._workspace,
                                               assistant=assistant, workbench=wb)
            if backend.dashboard(workspace._grants._workspace, frozenset({thread_id}), frozenset()) != {
                    "threads": [{"id": thread_id}], "alerts": []}:
                return None
            return _AttachmentAdmission(workspace, wb, thread_id)
    except _ERRORS:
        return None
