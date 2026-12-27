"""Explicit first-party HTTPS phone host; literal loopback by default.

Trusted app code supplies already-open local owners, the owner's one selected
conversation, an enabled local model, and existing certificate/key files
outside the code directory. One native Linux private interface may be
separately confirmed by trusted caller code; no wildcard/public listening,
relay, CLI, automatic startup, OS configuration, or handset trust is implied.
An independently confirmed native attachment batch can extend only the literal
loopback listener; this still adds no default route or browser page.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.utils import formatdate
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import secrets
import socket
from socketserver import TCPServer
import ssl
import stat
from threading import Event, Lock, Thread, current_thread, local
from time import monotonic
from types import MappingProxyType
from unicodedata import category

from assistant_store import OFFLINE, TURN_ID, existing_thread_stamp
from literal_fields import requested as requested_fields
from mobile_backend_local import _main_database, bind_local_status_backend
from mobile_first_party_attachment_protocol import (
    ATTACHMENT_BOOTSTRAP_ROUTE, ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, ATTACHMENT_RESULT_READ_ROUTE,
    ATTACHMENT_UPLOAD_ROUTE, MAX_ATTACHMENT_BODY_BYTES, open_first_party_browser_attachments,
)
from mobile_first_party_attachments import MAX_ATTACHMENT_COUNT, open_first_party_attachment_admission
from mobile_first_party_chat import MAX_BODY_BYTES, REPLY_ROUTE, SEND_ROUTE, open_first_party_mobile_chat
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE, open_first_party_browser_send
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_model_owner_control import open_mobile_model_owner_control
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_pairing_owner import PairedPhone
from mobile_sessions import _digest
from mobile_readonly_protocol import (
    CLAIM_ROUTE, CLEAR_INVALID_ROUTE, REDEEM_ROUTE, MobileWireReply, ReadOnlyMobileProtocol,
    TrustedMobileEndpoint, _COOKIE, _DENIED, _fetch_fields, _fields, _reply, _same_origin_fetch,
)


_PHONE_ROOT = "/mobile/chat/"
_PAIR_ROOT = "/mobile/pair/"
_ASSETS = MappingProxyType({
    _PAIR_ROOT: ("mobile_first_party_pair.html", "text/html; charset=utf-8"),
    _PAIR_ROOT + "mobile_first_party_pair.mjs": ("mobile_first_party_pair.mjs", "text/javascript; charset=utf-8"),
    _PAIR_ROOT + "mobile_first_party_pair.css": ("mobile_first_party_pair.css", "text/css; charset=utf-8"),
    _PHONE_ROOT: ("mobile_first_party_phone.html", "text/html; charset=utf-8"),
    _PHONE_ROOT + "mobile_first_party_phone.mjs": ("mobile_first_party_phone.mjs", "text/javascript; charset=utf-8"),
    _PHONE_ROOT + "mobile_conversation_composer.mjs": ("mobile_conversation_composer.mjs", "text/javascript; charset=utf-8"),
    _PHONE_ROOT + "mobile_first_party_phone.css": ("mobile_first_party_phone.css", "text/css; charset=utf-8"),
    _PHONE_ROOT + "mobile_conversation_composer.css": ("mobile_conversation_composer.css", "text/css; charset=utf-8"),
})
_LIMITS = MappingProxyType({CLAIM_ROUTE: 128, REDEEM_ROUTE: 128, CLEAR_INVALID_ROUTE: 2, BOOTSTRAP_ROUTE: 2,
           SEND_ROUTE: MAX_BODY_BYTES, REPLY_ROUTE: MAX_BODY_BYTES})
_ATTACHMENT_LIMITS = MappingProxyType({
    ATTACHMENT_BOOTSTRAP_ROUTE: 2, ATTACHMENT_UPLOAD_ROUTE: MAX_ATTACHMENT_BODY_BYTES,
    ATTACHMENT_RESULT_BOOTSTRAP_ROUTE: 2, ATTACHMENT_RESULT_READ_ROUTE: 2,
})
_CSP = ("default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
        "connect-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'")
_MAX_HEAD = 8192
_MAX_ASSET = 128 * 1024
MAX_WORKERS = 8
READ_BUDGET_SECONDS = 4.0  # Shared by TLS handshake, request line, headers and body.
_DRAIN_SECONDS = 3
_REQUEST_LINE = re.compile(rb"(GET|POST) (/[A-Za-z0-9_./-]{1,95}) HTTP/1\.1")
_LENGTH = re.compile(r"[1-9][0-9]{0,4}")
_ATTACHMENT_LENGTH = re.compile(r"[1-9][0-9]{0,5}")
_THREAD = re.compile(r"[a-f0-9]{32}")
_HIDDEN = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


# Opt-in read snapshots. Keep their authority separate from the SEND owner
# and keep all history routes unmounted unless the native host explicitly
# selects this literal-loopback capability. Nothing persists disclosed text.
HISTORY_BOOTSTRAP_ROUTE = "/api/mobile/history/bootstrap"
HISTORY_READ_ROUTE = "/api/mobile/history/read"
HISTORY_BOOTSTRAP_HEADER = "x-dot-mobile-history-bootstrap"
HISTORY_READ_HEADER = "x-dot-mobile-history-proof"
HISTORY_ROUTES = frozenset((HISTORY_BOOTSTRAP_ROUTE, HISTORY_READ_ROUTE))
HISTORY_SECONDS, HISTORY_ROWS, HISTORY_CHARS = 120, 6, 512
_ID = re.compile(r"[0-9a-f]{32}")
_PROOF = re.compile(r"[0-9a-f]{64}")
_MAX_BYTES = 4 * HISTORY_CHARS


@dataclass(frozen=True, repr=False)
class HistoryLine:
    role: str
    text: str


@dataclass(frozen=True, repr=False)
class HistoryOwnerView:
    thread_id: str
    device_id: str
    state: str
    messages: tuple
    expires_at: int
    _fence: tuple = field(repr=False)


@dataclass(frozen=True, repr=False)
class _Grant:
    session: bytes
    revision: bytes
    rows: tuple
    scope: str
    proof: str
    expires_at: int
    deadline: float


# Only bounded, positively attributed text. Do not infer provenance from
# words in a transcript: arbitrary assistant replies can contain saved memory.
# Even a verified ordinary user line requires explicit review by the owner.
_ROW_QUERY = """
 SELECT m.rowid,m.id,m.role,m.text,o.id,o.user_message_id,o.assistant_message_id
 FROM {schema}assistant_messages m JOIN {schema}assistant_turn_operations o
   ON (o.user_message_id=m.id OR o.assistant_message_id=m.id)
 WHERE m.thread_id=? AND o.thread_id=m.thread_id AND o.state='complete'
   AND NOT EXISTS (SELECT 1 FROM {schema}assistant_mobile_turn_origins a WHERE a.operation_id=o.id)
   AND NOT EXISTS (SELECT 1 FROM {schema}assistant_native_turn_origins a WHERE a.operation_id=o.id)
   AND ((m.role='user' AND o.user_message_id=m.id) OR
        (m.role='assistant' AND o.assistant_message_id=m.id AND m.text=?))
   AND typeof(m.text)='text' AND length(CAST(m.text AS BLOB)) BETWEEN 1 AND ?
   AND length(m.text) BETWEEN 1 AND ? AND length(m.id)=32 AND length(o.id)=36
   AND m.rowid IN ({indices}) ORDER BY m.rowid
"""


def _reviewed_history_rows(app, thread, *, selected=None, joined_app=False):
    """Shared bounded exact-source allowlist, only within a caller's live app reservation.

    The schema selector is internal only: joined_app means the existing
    independently pinned enrollment transaction. No DB path/source/limit is
    chosen by wire data. This routine grants or releases no content.
    """
    schema = "app." if joined_app is True else ""
    if selected is None:
        positions = tuple(r[0] for r in app.execute(
            f"SELECT rowid FROM {schema}assistant_messages WHERE thread_id=? ORDER BY rowid DESC LIMIT ?",
            (thread, HISTORY_ROWS)))
    else:
        positions = tuple(r[0] for r in selected)
    if len(positions) > HISTORY_ROWS:
        return None
    rows = []
    if positions:
        sql = _ROW_QUERY.format(indices=",".join("?" for _ in positions), schema=schema)
        for pos, ident, role, text, op, user, assistant in app.execute(
                sql, (thread, OFFLINE, _MAX_BYTES, HISTORY_CHARS, *positions)):
            if (not _ID.fullmatch(ident) or not TURN_ID.fullmatch(op)
                    or not _ID.fullmatch(user) or not _ID.fullmatch(assistant)
                    or not text.strip() or any(c not in "\n\t" and category(c) in
                                               ("Cc", "Cf", "Cs") for c in text)):
                continue
            rows.append((pos, ident, op, HistoryLine(role, text)))
    return tuple(rows) if len(rows) <= HISTORY_ROWS else None


def _history_refs(rows):
    # Retain IDs and content digests, never the owner-readable transcript.
    return tuple((pos, ident, op, line.role, sha256(line.text.encode("utf-8")).digest())
                 for pos, ident, op, line in rows)


class HistoryViewControls:
    """Store fixed local consent and expose only separate read-purpose wire calls."""

    def __init__(self, workspace, assistant, thread_id, endpoint):
        self._workspace, self._assistant, self._thread_id = workspace, assistant, thread_id
        self.endpoint = endpoint
        if endpoint.authority.split(":")[0] != "127.0.0.1":
            raise ValueError("history sharing requires the exact literal-loopback listener")
        self._pid, self._epoch = os.getpid(), object()
        self._grants, self._closed = {}, False
        self._path = Path(_main_database(assistant._db)).resolve(strict=True)
        info = self._path.stat()
        self._identity = info.st_dev, info.st_ino
        with self._app() as app:
            self._stamp = self._thread_stamp(app)
        if self._stamp is None:
            raise ValueError("selected history thread unavailable")
        # A local status-grant delete/replacement clears the revision even if
        # performed through another DB connection. Same-device A->B->A or
        # clear->restore cannot resurrect an old snapshot or consent dialog.
        with workspace._sessions._tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS mobile_history_view_revision(
                device_id TEXT NOT NULL, thread_id TEXT NOT NULL, revision BLOB NOT NULL,
                PRIMARY KEY(device_id,thread_id)) WITHOUT ROWID""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_history_view_revision_drop
                AFTER DELETE ON mobile_object_grant WHEN OLD.kind='thread' BEGIN
                 DELETE FROM mobile_history_view_revision
                 WHERE device_id=OLD.device_id AND thread_id=OLD.object_id; END""")

    def _alive(self):
        return (self._pid == os.getpid() and not self._closed and not self._workspace._closed
                and self._workspace._readiness() is True)

    @contextmanager
    def _section(self):
        owner = self._workspace
        with owner._lock:
            if not self._alive() or not owner._ready():
                yield None
                return
            with owner._sessions._tx() as db:
                now = owner._sessions._checked_time(db) if owner._grants._bound(db) else None
                yield (db, now) if now is not None and self._alive() else None

    @contextmanager
    def _app(self):
        a = self._assistant
        if not a._lock.acquire(blocking=False):
            yield None
            return
        try:
            w = self._workspace._workbench()
            info = self._path.stat()
            if (w is None or w.stop.is_set() or not self._alive()
                    or (info.st_dev, info.st_ino) != self._identity or a._db.in_transaction):
                yield None
                return
            with a._tx():
                yield a._db
        finally:
            a._lock.release()

    def _thread_stamp(self, app):
        if app is None:
            return None
        row = app.execute("SELECT rowid,created_at FROM assistant_threads WHERE id=? "
                          "AND typeof(created_at)='text' AND length(created_at) BETWEEN 1 AND 64",
                          (self._thread_id,)).fetchone()
        return existing_thread_stamp(self._thread_id, *row) if row else None

    def _rows(self, app, *, selected=None):
        if self._thread_stamp(app) != self._stamp:
            return None
        return _reviewed_history_rows(app, self._thread_id, selected=selected)

    _refs = staticmethod(_history_refs)

    def _device(self, db, now, *, phone=None, session=None):
        where, value = ("d.device_id", phone.device_id) if phone is not None else ("d.session_digest", session)
        return db.execute("""SELECT d.device_id,d.session_digest,d.absolute_expires_at,d.idle_expires_at,
                v.revision FROM mobile_device d JOIN mobile_object_grant g
                ON g.device_id=d.device_id AND g.kind='thread' AND g.object_id=?
                LEFT JOIN mobile_history_view_revision v ON v.device_id=g.device_id AND v.thread_id=g.object_id
                WHERE """ + where + "=? AND d.absolute_expires_at>? AND d.idle_expires_at>?",
                (self._thread_id, value, now, now)).fetchone()

    def _grant(self, row, now):
        ident = row["device_id"]
        g = self._grants.get(ident)
        if g is not None and (g.session != row["session_digest"] or g.revision != row["revision"]
                or now >= g.expires_at or monotonic() >= g.deadline):
            self._grants.pop(ident, None)
            return None
        return g

    def _view(self, db, now, phone, *, initialize):
        if type(phone) is not PairedPhone or not _ID.fullmatch(phone.device_id):
            return None
        row = self._device(db, now, phone=phone)
        if row is None:
            return None
        revision = row["revision"]
        if revision is None:
            if not initialize:
                return None
            revision = secrets.token_bytes(32)
            db.execute("INSERT INTO mobile_history_view_revision VALUES(?,?,?)",
                       (phone.device_id, self._thread_id, revision))
        grant = self._grant(row, now)
        with self._app() as app:
            if self._thread_stamp(app) != self._stamp:
                return None
            rows = self._rows(app, selected=grant.rows if grant else None)
            if grant and rows is not None and self._refs(rows) != grant.rows:
                rows = ()  # A changed source stays withheld; owner may still revoke.
        if rows is None:
            return None
        state = "shared" if grant else ("ready" if rows else "empty")
        return HistoryOwnerView(self._thread_id, phone.device_id, state, tuple(r[-1] for r in rows),
                    grant.expires_at if grant else 0,
                    (self._epoch, self._stamp, row["session_digest"], revision, self._refs(rows)))

    def snapshot(self, phone):
        try:
            with self._section() as section:
                if section:
                    return self._view(*section, phone, initialize=True)
        except Exception:
            return None

    def _change(self, phone, confirmed, shown, share):
        if confirmed is not True or type(shown) is not HistoryOwnerView:
            return False
        try:
            with self._section() as section:
                if not section:
                    return False
                db, now = section
                current = self._view(db, now, phone, initialize=False)
                required = "ready" if share else "shared"
                if (current is None or current.state != required or current != shown or not self._alive()):
                    return False
                sessions = self._workspace._sessions
                if share:
                    # Opening a new grant keeps the original strict clock fence.
                    if now != sessions._read_clock():
                        return False
                else:
                    # A withdraw must not fail just because a live reviewed
                    # grant crosses a wall-clock second during its decision.
                    # Advance the durable clock floor under the same owner
                    # lock and transaction; never accept rollback or an expired
                    # proof, and never extend or replace that grant here.
                    now = sessions._checked_time(db)
                    if now is None or not self._alive():
                        return False
                row = self._device(db, now, phone=phone)
                if not share:
                    grant = self._grant(row, now) if row is not None else None
                    if (grant is None or row["session_digest"] != current._fence[2]
                            or row["revision"] != current._fence[3] or grant.expires_at != current.expires_at):
                        return False
                revision = secrets.token_bytes(32)
                if row is None or not db.execute("UPDATE mobile_history_view_revision SET revision=? "
                        "WHERE device_id=? AND thread_id=? AND revision=?",
                        (revision, phone.device_id, self._thread_id, row["revision"])).rowcount:
                    return False
                if share:
                    # Bound retained opaque handles even under rapid pairing churn.
                    for old in tuple(self._grants):
                        g = self._grants[old]
                        if now >= g.expires_at or monotonic() >= g.deadline or self._device(
                                db, now, phone=PairedPhone(old)) is None:
                            self._grants.pop(old, None)
                    until = min(now + HISTORY_SECONDS, row["absolute_expires_at"], row["idle_expires_at"])
                    self._grants[phone.device_id] = _Grant(row["session_digest"], revision, current._fence[-1],
                            secrets.token_hex(32), secrets.token_hex(32), until, monotonic() + (until - now))
                else:
                    self._grants.pop(phone.device_id, None)
                return True
        except Exception:
            return False

    def grant(self, phone, *, confirmed=False, _shown=None):
        return self._change(phone, confirmed, _shown, True)

    def revoke(self, phone, *, confirmed=False, _shown=None):
        return self._change(phone, confirmed, _shown, False)

    def _publish(self, session, proof):
        with self._section() as section:
            if not section:
                return None
            db, now = section
            row = self._device(db, now, session=session)
            grant = self._grant(row, now) if row is not None else None
            if grant is None or (proof is not None and not compare_digest(grant.proof, proof)):
                return None
            with self._app() as app:
                if self._thread_stamp(app) != self._stamp:
                    return None
                # Suppress the metadata bootstrap too when the reviewed
                # source disappeared; an already-open view can then clear.
                rows = self._rows(app, selected=grant.rows)
                if rows is None or self._refs(rows) != grant.rows:
                    return None
            if (not self._alive() or monotonic() >= grant.deadline or not now <=
                    self._workspace._sessions._read_clock() < min(grant.expires_at, row["idle_expires_at"],
                                                                  row["absolute_expires_at"])):
                return None
            out = dict(thread_id=self._thread_id, history_scope=grant.scope, expires_at=grant.expires_at)
            if proof is None:
                out["history_proof"] = grant.proof
            else:
                out["messages"] = [{"role": line.role, "text": line.text} for *_, line in rows]
            return out

    def reply(self, *, received_on, method, raw_target, headers, body=b""):
        if (received_on is not self.endpoint or method != "POST" or raw_target not in HISTORY_ROUTES
                or type(body) is not bytes or body != b"{}"):
            return _DENIED
        f = _fields(headers)
        if (f is None or f.get("host") != self.endpoint.authority or f.get("origin") != self.endpoint.origin
                or f.get("content-type") != "application/json" or f.get("content-length") != "2"
                or not _same_origin_fetch(f, _fetch_fields(f), allowed_modes=("same-origin",))):
            return _DENIED
        cookie = _COOKIE.fullmatch(f.get("cookie", ""))
        key = HISTORY_BOOTSTRAP_HEADER if raw_target == HISTORY_BOOTSTRAP_ROUTE else HISTORY_READ_HEADER
        if cookie is None or {k for k in f if k.startswith("x-dot-")} != {key}:
            return _DENIED
        proof = None
        if key == HISTORY_BOOTSTRAP_HEADER:
            if f[key] != "v1":
                return _DENIED
        else:
            proof = f[key]
            if not _PROOF.fullmatch(proof):
                return _DENIED
        try:
            out = self._publish(_digest("session", cookie[1]), proof)
            return (_reply(200, json.dumps(out, ensure_ascii=True, separators=(",", ":")).encode("ascii"))
                    if out is not None else _DENIED)
        except Exception:
            return _DENIED

    def close(self):
        with self._workspace._lock:
            self._closed = True
            self._grants.clear()


def _tls_file(value, *, secret, code_root):
    # Trusted process configuration, never an HTTP field. A key must not be
    # included among shipped assets or resolved to a local link.
    raw = Path(value)
    if not raw.is_absolute():
        raise ValueError("an absolute TLS asset path is required")
    info = raw.lstat()
    if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & _HIDDEN
            or info.st_nlink != 1 or not 1 <= info.st_size <= _MAX_ASSET):
        raise ValueError("a bounded regular TLS asset is required")
    path = raw.resolve(strict=True)
    if code_root == path or code_root in path.parents:
        raise ValueError("TLS material must be outside the code directory")
    if secret and os.name != "nt" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
        raise ValueError("TLS key is not private to the local owner")
    # On Windows the trusted loader is responsible for the TLS key's ACL,
    # separate from the verified mobile SQLite directory policy.
    return path


def _asset_bundle(code_root, *, attachment_panel=False, history_panel=False):
    entries = {}
    for target, (name, media) in _ASSETS.items():
        path = code_root / name
        if not path.is_file() or path.is_symlink() or not 1 <= path.stat().st_size <= _MAX_ASSET:
            raise ValueError("missing trusted first-party static asset")
        with path.open("rb") as data:
            body = data.read(_MAX_ASSET + 1)
        if not 1 <= len(body) <= _MAX_ASSET:
            raise ValueError("invalid trusted first-party static asset")
        if attachment_panel and target == _PHONE_ROOT:
            marker = b'data-attachment-panel="off"'
            if body.count(marker) != 1:
                raise ValueError("missing exact trusted attachment page marker")
            body = body.replace(marker, b'data-attachment-panel="on"', 1)
        if history_panel and target == _PHONE_ROOT:
            marker = b'data-history-panel="off"'
            if body.count(marker) != 1:
                raise ValueError("missing exact trusted history page marker")
            body = body.replace(marker, b'data-history-panel="on"', 1)
        entries[target] = MobileWireReply(200, (
            ("Content-Type", media), ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"), ("Content-Security-Policy", _CSP),
            ("Referrer-Policy", "no-referrer"), ("X-Content-Type-Options", "nosniff"),
            ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
        ), body)
    return MappingProxyType(entries)


def _bounded_recv(conn, limit, deadline):
    budget = deadline - monotonic()
    if budget <= 0:
        raise TimeoutError("private request deadline")
    conn.settimeout(budget)
    return conn.recv(limit)


def _read_request(conn, endpoint, deadline, limits=_LIMITS, *, get_targets=_ASSETS):
    data = bytearray()
    head_end = -1
    while head_end < 0:
        if len(data) >= _MAX_HEAD:
            return None
        block = _bounded_recv(conn, min(2048, _MAX_HEAD - len(data)), deadline)
        if not block:
            return None
        data += block
        head_end = data.find(b"\r\n\r\n")
    # Bound the raw HTTP envelope, not the parsed path. Reject relaxed
    # newlines, folding, duplicates, request-target normalization and
    # websocket overrides before handing anything to the product adapters.
    lines = data[:head_end].split(b"\r\n")
    match = _REQUEST_LINE.fullmatch(lines[0])
    if match is None or not 2 <= len(lines) <= 33:
        return None
    method, target = (part.decode("ascii") for part in match.groups())
    headers = []
    try:
        for raw in lines[1:]:
            key, delim, value = raw.partition(b":")
            if not delim:
                return None
            headers.append((key.decode("ascii"), value.decode("ascii").strip(" \t")))
    except UnicodeError:
        return None
    envelope = tuple(headers)
    fields = _fields(envelope)
    if (fields is None or fields.get("host") != endpoint.authority
            or fields.get("origin") not in (None, endpoint.origin)):
        return None
    body = data[head_end + 4:]
    length = fields.get("content-length")
    if method == "GET":
        if target not in get_targets or body or length not in (None, "0") or "content-type" in fields:
            return None
        return method, target, envelope, b""
    allowed = limits.get(target)
    length_pattern = _ATTACHMENT_LENGTH if allowed is not None and target == ATTACHMENT_UPLOAD_ROUTE else _LENGTH
    if (allowed is None or fields.get("origin") != endpoint.origin or fields.get("content-type") != "application/json"
            or length is None or not length_pattern.fullmatch(length)
            or len(body) > int(length) or int(length) > allowed):
        return None
    size = int(length)
    while len(body) < size:
        block = _bounded_recv(conn, min(4096, size - len(body)), deadline)
        if not block:
            return None
        body += block
    return method, target, envelope, bytes(body)


def _send(conn, reply):
    if type(reply) is not MobileWireReply or reply.status not in (200, 403):
        reply = _DENIED
    reason = "OK" if reply.status == 200 else "Forbidden"
    # Only our fixed static responses or adapter-generated exact headers.
    # No request material, Python server signature, or raw target appears.
    pairs = (("Connection", "close"), ("Date", formatdate(usegmt=True))) + reply.headers
    head = f"HTTP/1.1 {reply.status} {reason}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in pairs) + "\r\n"
    conn.settimeout(2)
    conn.sendall(head.encode("ascii") + reply.body)


class _Server(TCPServer):
    address_family = socket.AF_INET
    allow_reuse_address = False
    request_queue_size = MAX_WORKERS

    def __init__(self, tls, ready, binding=None):
        self.tls = tls
        self.ready = ready
        self.lock = Lock()
        self.workers = {}
        self.stopped = False
        self._private_binding = binding
        self._next_device_check = 0.0
        if binding is None:
            super().__init__(("127.0.0.1", 0), None)
            if self.server_address[0] != "127.0.0.1" or self.socket.family != socket.AF_INET:
                self.server_close()
                raise RuntimeError("expected literal IPv4 loopback")
            self.endpoint = TrustedMobileEndpoint(f"https://127.0.0.1:{self.server_address[1]}")
            return
        super().__init__(binding.address, None, bind_and_activate=False)
        try:
            # Applying and verifying the kernel interface pin precedes bind.
            # The listener authority is from preflight, never request headers.
            binding.prepare_socket(self.socket)
            self.server_bind()
            if not binding.still_ready(self.socket):
                raise ValueError("private handset listener did not acquire the approved interface")
            self.endpoint = binding.endpoint
            self.server_activate()
        except BaseException:
            self.server_close()
            raise

    def _require_private_device(self):
        binding = self._private_binding
        if binding is not None and (self.stopped or not binding.still_ready(self.socket)):
            self.ready.clear()
            self.refuse_and_disconnect()
            raise OSError("approved private interface no longer verified")

    def service_actions(self):
        if self._private_binding is not None and monotonic() >= self._next_device_check:
            self._next_device_check = monotonic() + .5
            self._require_private_device()

    def configure(self, assets, pairing, chat, *, attachments=None, history=None):
        if attachments is not None and (self._private_binding is not None or attachments.endpoint is not self.endpoint):
            raise ValueError("attachment routes require the exact literal loopback listener")
        self.assets, self.pairing, self.chat, self.attachments = assets, pairing, chat, attachments
        self.history = history
        self._history_routes = frozenset()
        self._history_request = local()
        self._attachment_result_request = local()
        if history is not None:
            if self._private_binding is not None or history.endpoint is not self.endpoint:
                raise ValueError("history viewing requires the exact literal loopback listener")
            self._history_routes = HISTORY_ROUTES
        self._limits = MappingProxyType({**_LIMITS, **(_ATTACHMENT_LIMITS if attachments else {}),
                                         **dict.fromkeys(self._history_routes, 2)})

    def process_request(self, conn, peer):
        binding = self._private_binding
        permitted = peer[0] == "127.0.0.1" if binding is None else binding.permits_peer(peer)
        if permitted and binding is not None:
            self._require_private_device()
        with self.lock:
            if (self.stopped or not self.ready.is_set() or not permitted
                    or len(self.workers) >= MAX_WORKERS):
                self.shutdown_request(conn)
                return
            worker = Thread(name="dot-private-phone-connection", target=self._worker, args=(conn,), daemon=True)
            self.workers[worker] = conn
            try:
                worker.start()
            except RuntimeError:
                self.workers.pop(worker, None)
                self.shutdown_request(conn)

    def handle_error(self, *_):
        # Neither socket errors nor parser/library details go to logs.
        pass

    def _worker(self, accepted):
        owner = current_thread()
        conn = accepted
        try:
            deadline = monotonic() + READ_BUDGET_SECONDS
            # Install the wrapped socket under lock so stop() can close
            # whichever object owns the descriptor; no handshake under lock.
            with self.lock:
                if self.stopped:
                    return
                conn = self.tls.wrap_socket(accepted, server_side=True, do_handshake_on_connect=False)
                self.workers[owner] = conn
            conn.settimeout(max(.001, deadline - monotonic()))
            conn.do_handshake()
            parsed = _read_request(conn, self.endpoint, deadline, self._limits)
            if parsed is None or not self.ready.is_set():
                _send(conn, _DENIED)
                return
            method, target, headers, body = parsed
            if method == "GET":
                reply = self.assets[target]
            else:
                if target in self._history_routes:
                    adapter = self.history
                    self._history_request.headers = headers
                elif target in _ATTACHMENT_LIMITS:
                    adapter = self.attachments
                    if target == ATTACHMENT_RESULT_READ_ROUTE:
                        self._attachment_result_request.headers = headers
                elif target in (CLAIM_ROUTE, REDEEM_ROUTE, CLEAR_INVALID_ROUTE):
                    adapter = self.pairing
                else:
                    adapter = self.chat
                reply = adapter.reply(received_on=self.endpoint, method=method, raw_target=target,
                                      headers=headers, body=body)
            self._emit(conn, target, reply if self.ready.is_set() else _DENIED, body)
        except Exception:
            # Fail closed; in particular don't echo TLS/body/parser errors.
            pass
        finally:
            self.shutdown_request(conn)
            with self.lock:
                self.workers.pop(owner, None)

    def _emit(self, conn, target, reply, body):
        # If a successful history reply waited before TLS egress, a revoke,
        # replacement, expiry, or changed source during that wait wins. Nothing
        # can recall bytes already delivered. No locks held across TLS I/O.
        if target in self._history_routes and reply.status == 200:
            headers = getattr(self._history_request, "headers", None)
            current = self.history.reply(received_on=self.endpoint, method="POST",
                                         raw_target=target, headers=headers, body=body)
            reply = current if self.ready.is_set() and current.body == reply.body else _DENIED
        elif target == ATTACHMENT_RESULT_READ_ROUTE and reply.status == 200:
            # Repeat only the existing pure, bounded result projection under
            # its exact read proof. The same current owner/device/manifest and
            # consent must still authorize identical bytes at egress. No
            # extra HTTP request, upload acceptance or new permission.
            headers = getattr(self._attachment_result_request, "headers", None)
            current = self.attachments.reply(received_on=self.endpoint, method="POST",
                                             raw_target=target, headers=headers, body=body)
            reply = current if self.ready.is_set() and current.body == reply.body else _DENIED
        _send(conn, reply)

    def refuse_and_disconnect(self):
        with self.lock:
            self.stopped = True
            for conn in tuple(self.workers.values()):
                self.shutdown_request(conn)

    def join_workers(self, seconds):
        end = monotonic() + seconds
        with self.lock:
            workers = tuple(self.workers)
        for worker in workers:
            worker.join(max(0, end - monotonic()))
        with self.lock:
            return not self.workers


@dataclass(frozen=True, repr=False)
class LoopbackAttachmentBatch:
    """Trusted process configuration, not an upload grant or wire field."""
    task_id: str
    expected: int

    def __post_init__(self):
        if (type(self.task_id) is not str or not _THREAD.fullmatch(self.task_id)
                or type(self.expected) is not int or not 1 <= self.expected <= MAX_ATTACHMENT_COUNT):
            raise ValueError("select one exact local attachment task and expected count")


@dataclass(frozen=True, repr=False, eq=False)
class _LoopbackAttachmentOwner:
    _admission: object
    _thread_id: str
    _batch: LoopbackAttachmentBatch

    def snapshot(self, phone):
        """Counts and native capability state only; never re-use the browser receipt."""
        return self._admission.owner_status(phone, thread_id=self._thread_id, task_id=self._batch.task_id,
                                            expected=self._batch.expected)

    def grant(self, phone, *, confirmed=False, _shown=None):
        """Separate native decision, never return the internal receipt."""
        return self._admission.grant(phone, thread_id=self._thread_id, task_id=self._batch.task_id,
                                     expected=self._batch.expected, confirmed=confirmed, _shown=_shown) is not None

    def revoke(self, phone, *, confirmed=False, _shown=None):
        return self._admission.revoke(phone, thread_id=self._thread_id, task_id=self._batch.task_id,
                                      confirmed=confirmed, _shown=_shown)

    def grant_result(self, phone, *, confirmed=False, _shown=None):
        """Separately share the safe result for this exact already-complete batch."""
        return self._admission.grant_result(phone, thread_id=self._thread_id, task_id=self._batch.task_id,
                                            expected=self._batch.expected, confirmed=confirmed, _shown=_shown)

    def revoke_result(self, phone, *, confirmed=False, _shown=None):
        return self._admission.revoke_result(phone, thread_id=self._thread_id, task_id=self._batch.task_id,
                                             confirmed=confirmed, _shown=_shown)

    def _close(self):
        self._admission.close()


def _attachment_batch_exists(db, thread_id, selection):
    # Read-only preflight on existing app DB. No body, file name, error, or
    # result leaves the query. The admission writer independently fences it.
    from inbox import _scope_key
    from server import Workbench

    row = db.execute("""SELECT b.instruction, w.thread, b.scope FROM batches b
        JOIN workbench_tasks w ON w.id=b.id
        JOIN workbench_chat_task_links l ON l.task_id=b.id
        LEFT JOIN workbench_feishu_jobs f ON f.id=b.id
        WHERE b.id=? AND l.assistant_thread_id=? AND b.expected=? AND b.state='collecting'
            AND f.id IS NULL AND w.outcome IS NULL AND length(CAST(b.instruction AS BLOB))<=8192
            AND NOT EXISTS (SELECT 1 FROM files WHERE batch_id=b.id)
            AND NOT EXISTS (SELECT 1 FROM workbench_chat_batch_requests r WHERE r.batch_id=b.id)
            AND NOT EXISTS (SELECT 1 FROM native_attachment_reservations WHERE batch_id=b.id)
    """, (selection.task_id, thread_id, selection.expected)).fetchone()
    try:
        return (row is not None and type(row[1]) is str and _THREAD.fullmatch(row[1]) is not None
                and row[2] == _scope_key(Workbench.scope(row[1]))
                and requested_fields(row[0]) is not None)
    except (ValueError, TypeError):
        return False


def _attachment_batch_preflight(workbench, thread_id, selection):
    with workbench.lock:
        return _attachment_batch_exists(workbench.db, thread_id, selection)


@dataclass(repr=False, eq=False)
class FirstPartyMobileHost:
    """Trusted desktop-side handle; never serialize or expose it to a client."""
    _server: _Server
    _ready: Event
    _workspace: object
    owner_controls: object
    _runner: Thread
    attachment_controls: _LoopbackAttachmentOwner | None = field(default=None, repr=False, kw_only=True)
    history_controls: object | None = field(default=None, repr=False, kw_only=True)
    _closing: Lock = field(default_factory=Lock, repr=False)

    @property
    def origin(self):
        return self._server.endpoint.origin

    @property
    def pairing(self):
        return self._workspace.pairing

    def allow_status_for_thread(self, phone, *, confirmed=False):
        """Allow read-only scope for this exact phone and fixed host thread."""
        if type(phone) is not PairedPhone or confirmed is not True or not self._ready.is_set():
            return False
        return self._workspace.replace_status_scope(phone.device_id,
                    thread_ids=frozenset({self._server.chat._thread_id}), confirmed=True)

    def close(self):
        """Latch ingress closed and revoke all pairings; report pending drain."""
        with self._closing:
            self._ready.clear()  # Fences persistent completion even if a model still runs.
            self._server.refuse_and_disconnect()
            self._server.shutdown()
            self._runner.join(_DRAIN_SECONDS)
            self._server.server_close()
            revoked = self._workspace.stop()
            return revoked and not self._runner.is_alive() and self._server.join_workers(_DRAIN_SECONDS)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if not self.close():
            raise RuntimeError("private host closed to ingress; worker drain or revocation not yet confirmed")


def open_first_party_mobile_host(*, enabled=False, assistant=None, workbench=None, thread_id=None,
                                  local_model=None, cert_file=None, key_file=None,
                                  verify_private_directory=None, native_history_review=None,
                                  private_network=None, confirm_private_network=False,
                                  loopback_attachment_batch=None, confirm_loopback_attachments=False,
                                  enable_history_view=False):
    """Start the loopback host or one separately approved Linux interface.

    Private binding, history review and loopback attachment admission are
    separate trusted owner options. No CLI, wire input or defaults enable them.
    """
    if enabled is not True:
        return None
    if (type(thread_id) is not str or not _THREAD.fullmatch(thread_id)
            or type(local_model) is not LoopbackMobileTextProvider or not local_model._enabled
            or (native_history_review is not None and not callable(native_history_review))):
        raise ValueError("select one existing conversation and enable a verified local text adapter")
    if loopback_attachment_batch is not None:
        if (type(loopback_attachment_batch) is not LoopbackAttachmentBatch
                or confirm_loopback_attachments is not True
                or private_network is not None or confirm_private_network is not False):
            raise ValueError("attachments require one explicitly approved literal loopback batch")
    elif confirm_loopback_attachments is not False:
        raise ValueError("attachment transport approval requires an exact batch")
    if type(enable_history_view) is not bool or (enable_history_view and private_network is not None):
        raise ValueError("history viewing requires a trusted explicit literal-loopback selection")
    code_root = Path(__file__).resolve().parent
    assets = _asset_bundle(code_root, attachment_panel=loopback_attachment_batch is not None,
                           history_panel=enable_history_view)
    binding = None
    if private_network is not None:
        if confirm_private_network is not True:
            raise ValueError("explicit local owner approval is required for the exact private interface")
        from mobile_private_phone_network import prepare_private_phone_network
        binding = prepare_private_phone_network(config=private_network, cert_file=cert_file, key_file=key_file)
        tls = binding.context
    elif confirm_private_network is not False:
        raise ValueError("private transport approval requires the exact interface settings")
    else:
        cert = _tls_file(cert_file, secret=False, code_root=code_root)
        key = _tls_file(key_file, secret=True, code_root=code_root)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.set_alpn_protocols(["http/1.1"])
        try:
            tls.load_cert_chain(cert, key)
        except (OSError, ssl.SSLError):
            raise ValueError("private TLS certificate or key unavailable") from None
    # Verify the same actual app database before acquiring a listening socket.
    backend = bind_local_status_backend(workspace_scope="first-party-local-host", assistant=assistant,
                                        workbench=workbench)
    if backend.dashboard("first-party-local-host", frozenset({thread_id}), frozenset()) != {
            "threads": [{"id": thread_id}], "alerts": []}:
        raise ValueError("selected conversation unavailable")
    if loopback_attachment_batch is not None and not _attachment_batch_preflight(
            workbench, thread_id, loopback_attachment_batch):
        raise ValueError("attachment task must be an empty unreserved literal lookup linked to this conversation")
    ready = Event()
    server = _Server(tls, ready, binding)
    workspace = None
    admission = None
    history = None
    try:
        ready.set()
        workspace = open_mobile_owner_workspace(enabled=True, assistant=assistant, workbench=workbench,
                private_transport_ready=ready.is_set, verify_private_directory=verify_private_directory)
        consent = MobileModelLiveConsent(workspace._grants, endpoint=server.endpoint,
                                          binding_key=secrets.token_bytes(32), enabled=True)
        controls = open_mobile_model_owner_control(enabled=True, workspace=workspace, consent=consent)
        backend_chat = open_first_party_mobile_chat(enabled=True, endpoint=server.endpoint, assistant=assistant,
                                                   owner_control=controls, local_model=local_model,
                                                   native_history_review=native_history_review)
        browser_chat = open_first_party_browser_send(enabled=True, chat=backend_chat, thread_id=thread_id)
        if browser_chat is None:
            raise RuntimeError("could not bind private browser session scope")
        pairing = ReadOnlyMobileProtocol(server.endpoint, workspace.transport,
                                         reset_invalid_browser_cookie=workspace.reset_invalid_browser_cookie)
        attachment_protocol, attachment_controls = None, None
        if loopback_attachment_batch is not None:
            admission = open_first_party_attachment_admission(
                enabled=True, workspace=workspace, assistant=assistant, thread_id=thread_id)
            attachment_protocol = open_first_party_browser_attachments(
                enabled=True, admission=admission, endpoint=server.endpoint,
                task_id=loopback_attachment_batch.task_id, expected=loopback_attachment_batch.expected)
            if attachment_protocol is None:
                raise RuntimeError("could not bind the exact loopback attachment admission")
            attachment_controls = _LoopbackAttachmentOwner(admission, thread_id, loopback_attachment_batch)
        if enable_history_view:
            history = HistoryViewControls(workspace, assistant, thread_id, server.endpoint)
        server.configure(assets, pairing, browser_chat, attachments=attachment_protocol, history=history)

        def serve():
            try:
                server.serve_forever(poll_interval=.025)
            except OSError:
                # Listener loss is handled below, not through raw logging.
                pass
            finally:
                # Unexpected listener exit also disables and revokes. Don't
                # require another request to notice losing the transport.
                ready.clear()
                server.refuse_and_disconnect()
                server.server_close()
                if history is not None:
                    history.close()
                if admission is not None:
                    admission.close()
                workspace.stop()

        runner = Thread(name="dot-private-phone", target=serve, daemon=True)
        runner.start()
        return FirstPartyMobileHost(server, ready, workspace, controls, runner,
                                   attachment_controls=attachment_controls, history_controls=history)
    except BaseException:
        ready.clear()
        server.refuse_and_disconnect()
        server.server_close()
        if history is not None:
            history.close()
        if admission is not None:
            admission.close()
        if workspace is not None:
            workspace.stop()
        raise
