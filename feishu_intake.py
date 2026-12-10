"""Private, authenticated Feishu/Lark message -> local Inbox adapter.

No listener, network client, credentials, or outbound actions. Only call
submit_authenticated after a trusted official SDK handler validated delivery.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re
import sqlite3
from threading import RLock
from typing import Callable

from inbox import Inbox, MAX_FILES

MAX_FILE_BYTES = 256 * 1024
TYPES = frozenset((".txt", ".md", ".csv", ".tsv", ".json", ".log"))
ID = re.compile(r"[A-Za-z0-9_-]{1,180}\Z")
COLLECT = re.compile(r"/collect[ \t]+([1-9][0-9]?)[ \t]+(.+)\Z", re.DOTALL)
COLLECT_ZH = re.compile(r"收集[ \t]*([1-9][0-9]?)[ \t]*份[：:][ \t]*(.+)\Z", re.DOTALL)


class IntakeRejected(ValueError):
    """A malformed, out-of-scope or conflicting event; never echoes event data."""


class ResourceUnavailable(Exception):
    """A configured downloader could not retrieve an authorized resource yet."""


def _identifier(value, *, empty=False):
    if empty and value in (None, ""):
        return ""
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise IntakeRejected("invalid identifier")
    return value


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _timestamp(value):
    # SDK models may hold the same wire timestamp as str or int.
    if isinstance(value, str):
        if not re.fullmatch(r"[1-9][0-9]{0,15}", value):
            raise IntakeRejected("invalid message timestamp")
        value = int(value)
    if type(value) is not int or not 0 < value < 10**16:
        raise IntakeRejected("invalid message timestamp")
    return value


def _filename(value):
    if (not isinstance(value, str) or not 0 < len(value) <= 255 or value != value.strip()
            or value in (".", "..") or "/" in value or "\\" in value
            or PureWindowsPath(value).drive or Path(value).suffix.lower() not in TYPES
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise IntakeRejected("unsupported or invalid attachment filename")
    return value


def _text_bytes(data):
    if type(data) is not bytes or len(data) > MAX_FILE_BYTES:
        return False
    try:
        value = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return not any(ord(c) < 32 and c not in "\r\n\t" for c in value)


def _object(container, key):
    value = container.get(key) if isinstance(container, dict) else None
    if not isinstance(value, dict):
        raise IntakeRejected("invalid event structure")
    return value


@dataclass(frozen=True)
class OwnerRoute:
    app_id: str
    tenant_key: str
    chat_id: str
    owner_open_id: str

    def __post_init__(self):
        for value in (self.app_id, self.tenant_key, self.chat_id, self.owner_open_id):
            _identifier(value)

    @property
    def account(self):
        return sha256(_canonical((self.tenant_key, self.app_id)).encode()).hexdigest()

    @property
    def profile(self):
        return sha256(_canonical((self.account, self.chat_id, self.owner_open_id)).encode()).hexdigest()

    def scope(self, anchor):
        return ("feishu", self.account, self.chat_id, _identifier(anchor), self.owner_open_id)


@dataclass(frozen=True)
class Resource:
    """Already scoped to a pinned owner DM; never a caller-provided URL."""
    message_id: str
    file_key: str
    file_name: str


@dataclass(frozen=True)
class Event:
    event_id: str
    message_id: str
    time_ms: int
    parent_id: str
    root_id: str
    kind: str
    instruction: str = ""
    expected: int = 0
    resource: Resource | None = None

    def fingerprint(self):
        resource = self.resource
        return sha256(_canonical((self.time_ms, self.parent_id, self.root_id, self.kind,
                                  self.instruction, self.expected,
                                  (resource.file_key, resource.file_name) if resource else None
                                  )).encode()).hexdigest()


def normalize_authenticated(envelope, route):
    """Parse only the supported authenticated 2.0 owner-P2P events.

    Scope checks do not authenticate a callback. A caller that merely parses
    arbitrary HTTP JSON cannot use this function to establish trust.
    """
    if not isinstance(envelope, dict) or envelope.get("schema") != "2.0":
        raise IntakeRejected("expected a Feishu 2.0 event")
    header = _object(envelope, "header")
    if header.get("event_type") != "im.message.receive_v1":
        return None
    if header.get("app_id") != route.app_id or header.get("tenant_key") != route.tenant_key:
        raise IntakeRejected("event outside configured app or tenant")
    event_id = _identifier(header.get("event_id"))
    payload = _object(envelope, "event")
    sender, message = _object(payload, "sender"), _object(payload, "message")
    sender_ids = _object(sender, "sender_id")
    if (sender.get("sender_type") != "user" or sender_ids.get("open_id") != route.owner_open_id
            or sender.get("tenant_key") != route.tenant_key or message.get("chat_type") != "p2p"
            or message.get("chat_id") != route.chat_id):
        raise IntakeRejected("only the configured owner DM is accepted")
    kind = message.get("message_type")
    if kind not in ("text", "file"):
        return None
    raw = message.get("content")
    if not isinstance(raw, str) or len(raw) > 48_000:
        raise IntakeRejected("invalid message content")
    try:
        def pairs(items):
            result = {}
            for k, v in items:
                if k in result:
                    raise ValueError("duplicate JSON key")
                result[k] = v
            return result
        def reject_constant(_):
            raise ValueError("non-JSON number")
        content = json.loads(raw, object_pairs_hook=pairs, parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise IntakeRejected("invalid message content JSON") from exc
    if not isinstance(content, dict):
        raise IntakeRejected("invalid message content JSON")
    fields = dict(event_id=event_id, message_id=_identifier(message.get("message_id")),
                  time_ms=_timestamp(message.get("create_time")),
                  parent_id=_identifier(message.get("parent_id"), empty=True),
                  root_id=_identifier(message.get("root_id"), empty=True))
    if kind == "text":
        command = content.get("text")
        if not isinstance(command, str):
            raise IntakeRejected("invalid text event")
        command = command.strip()
        match = COLLECT.fullmatch(command) or COLLECT_ZH.fullmatch(command)
        if match is None:
            if command.startswith(("/collect", "收集")):
                raise IntakeRejected("expected /collect 1..32 instruction")
            return None
        count, instruction = int(match[1]), match[2].strip()
        if not 1 <= count <= MAX_FILES or not 0 < len(instruction) <= 8192 or "\x00" in instruction:
            raise IntakeRejected("invalid collection request")
        return Event(**fields, kind="begin", expected=count, instruction=instruction)
    return Event(**fields, kind="file",
                 resource=Resource(fields["message_id"], _identifier(content.get("file_key")),
                                   _filename(content.get("file_name"))))


class FeishuIntake:
    """Single-process private bridge; durable routing and replay across restart."""
    def __init__(self, db_path, route: OwnerRoute,
                 fetch_file: Callable[[Resource, int], bytes | None]):
        if not isinstance(route, OwnerRoute) or not callable(fetch_file):
            raise ValueError("expected one pinned OwnerRoute and a bounded downloader")
        self.route, self.fetch_file = route, fetch_file
        self._lock = RLock()
        self._processing = RLock()
        # Keep a separate lock database so the same application data DB can
        # run Workbench/Inbox readers; lock releases automatically on crash.
        path = Path(db_path).resolve()
        self.db_path = path
        self._owner = sqlite3.connect(str(path) + ".feishu-lock", timeout=0,
                                      check_same_thread=False)
        self._db = None
        self.inbox = None
        try:
            self._owner.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            self._owner.close()
            raise RuntimeError("another Feishu intake may own this workspace") from None
        try:
            self.inbox = Inbox(str(path))
            self._db = sqlite3.connect(str(path), timeout=20, isolation_level=None,
                                       check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS feishu_intake_routes (
                    profile TEXT PRIMARY KEY, anchor TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feishu_intake_batches (
                    profile TEXT NOT NULL, anchor TEXT NOT NULL, opened_ms INTEGER NOT NULL,
                    instruction TEXT NOT NULL, expected INTEGER NOT NULL, inbox_id TEXT,
                    PRIMARY KEY(profile,anchor)
                );
                CREATE TABLE IF NOT EXISTS feishu_intake_messages (
                    profile TEXT NOT NULL, message_id TEXT NOT NULL, kind TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, anchor TEXT NOT NULL, status TEXT NOT NULL,
                    filename TEXT, file_key TEXT,
                    PRIMARY KEY(profile,message_id)
                );
                CREATE TABLE IF NOT EXISTS feishu_intake_deliveries (
                    profile TEXT NOT NULL, event_id TEXT NOT NULL, message_id TEXT NOT NULL,
                    PRIMARY KEY(profile,event_id)
                );
            """)
        except BaseException:
            self.close()
            raise

    def close(self):
        with self._processing, self._lock:
            for conn in (self._db, self.inbox, self._owner):
                if conn is not None:
                    conn.close()
            self._db = self.inbox = self._owner = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def _tx(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise

    def _row(self, table, field, key):
        # Table/field are fixed internal literals at every call site.
        return self._db.execute(f"SELECT * FROM feishu_intake_{table} WHERE profile=? AND {field}=?",
                                (self.route.profile, key)).fetchone()

    def _active(self):
        r = self._db.execute("SELECT anchor FROM feishu_intake_routes WHERE profile=?",
                             (self.route.profile,)).fetchone()
        return r["anchor"] if r else ""

    def _set_status(self, message_id, status):
        self._db.execute("UPDATE feishu_intake_messages SET status=? WHERE profile=? AND message_id=?",
                         (status, self.route.profile, message_id))

    def _batch(self, anchor):
        r = self._row("batches", "anchor", anchor)
        if r is None:
            raise IntakeRejected("no matching attachment collection")
        scope = self.route.scope(anchor)
        key = r["inbox_id"]
        if key is None:
            # An interruption can occur between Inbox.begin committing and
            # recording the ID. The begin-message scope is unique to this batch.
            previous = self.inbox.list_batches(scope, limit=2)
            if previous:
                if (len(previous) != 1 or previous[0]["instruction"] != r["instruction"]
                        or previous[0]["expected"] != r["expected"]):
                    raise IntakeRejected("existing collection does not match its start message")
                key = previous[0]["batch_id"]
            else:
                key = self.inbox.begin(scope, r["instruction"], r["expected"])
            self._db.execute("UPDATE feishu_intake_batches SET inbox_id=? WHERE profile=? AND anchor=?",
                             (key, self.route.profile, anchor))
        return self.inbox.status(scope, key)

    def _anchor_for(self, e):
        if e.parent_id or e.root_id:
            found = set()
            for ref in (e.parent_id, e.root_id):
                if not ref:
                    continue
                r = self._row("messages", "message_id", ref)
                if r and r["anchor"] and r["status"] not in ("ignored", "rejected"):
                    found.add(r["anchor"])
            return found.pop() if len(found) == 1 else ""
        return self._active()

    def _ensure_delivery(self, e):
        old = self._row("deliveries", "event_id", e.event_id)
        if old is not None and old["message_id"] != e.message_id:
            raise IntakeRejected("event ID already belongs to another message")
        self._db.execute("INSERT OR IGNORE INTO feishu_intake_deliveries VALUES(?,?,?)",
                         (self.route.profile, e.event_id, e.message_id))

    def _stage(self, e):
        registered = self._row("deliveries", "event_id", e.event_id)
        if registered is not None and registered["message_id"] != e.message_id:
            raise IntakeRejected("event ID already belongs to another message")
        previous = self._row("messages", "message_id", e.message_id)
        if previous is not None:
            if previous["fingerprint"] != e.fingerprint():
                raise IntakeRejected("message ID already belongs to another payload")
            with self._tx():
                self._ensure_delivery(e)
            return previous
        if e.kind == "begin":
            active = self._active()
            if active and self._batch(active)["state"] == "collecting":
                raise IntakeRejected("finish the current collection before beginning another")
            # Prevent a delayed start from rotating the active pointer backward.
            last = self._row("batches", "anchor", active) if active else None
            if last is not None and e.time_ms <= last["opened_ms"]:
                raise IntakeRejected("start message predates the current collection")
            anchor, status = e.message_id, "pending"
        else:
            anchor = self._anchor_for(e)
            batch = self._row("batches", "anchor", anchor) if anchor else None
            if batch is None or e.time_ms < batch["opened_ms"] or (
                    e.time_ms == batch["opened_ms"] and not (e.parent_id or e.root_id)):
                # Ignore rather than binding again if the same late callback is replayed.
                anchor, status = "", "ignored"
            else:
                snapshot = self._batch(anchor)
                status = "pending" if snapshot["state"] == "collecting" else "ignored"
                if status == "ignored":
                    anchor = ""
        with self._tx():
            self._ensure_delivery(e)
            profile = self.route.profile
            self._db.execute("INSERT INTO feishu_intake_messages VALUES(?,?,?,?,?,?,?,?)",
                             (profile, e.message_id, e.kind, e.fingerprint(), anchor, status,
                              e.resource.file_name if e.resource else None,
                              e.resource.file_key if e.resource else None))
            if e.kind == "begin":
                self._db.execute("INSERT INTO feishu_intake_batches VALUES(?,?,?,?,?,NULL)",
                                 (profile, anchor, e.time_ms, e.instruction, e.expected))
                self._db.execute("INSERT INTO feishu_intake_routes VALUES(?,?) "
                                 "ON CONFLICT(profile) DO UPDATE SET anchor=excluded.anchor",
                                 (profile, anchor))
        return self._row("messages", "message_id", e.message_id)

    @staticmethod
    def _reply(status, view=None):
        if view is None:
            return {"status": status}
        return {"status": status, "batch_id": view["batch_id"], "batch_state": view["state"],
                "ready": view["ready"], "expected": view["expected"]}

    def _apply(self, row):
        # The caller holds _processing; staging never waits for the transport.
        with self._lock:
            key = row["message_id"]
            row = self._row("messages", "message_id", key)
            state, anchor = row["status"], row["anchor"]
            if state in ("ignored", "rejected"):
                return self._reply(state)
            view = self._batch(anchor)
            if row["kind"] == "begin":
                if state == "pending":
                    self._set_status(key, "accepted")
                return self._reply("accepted", view)
            existing = next((f for f in view["files"] if f["event_id"] == key), None)
            if existing and existing["status"] == "ready":
                self._set_status(key, "accepted")
                return self._reply("accepted", view)
            if state == "accepted":
                raise IntakeRejected("durable attachment receipt no longer matches its Inbox slot")
            if view["state"] != "collecting" or (existing is None and len(view["files"]) >= view["expected"]):
                self._set_status(key, "ignored")
                return self._reply("ignored")
            resource = Resource(key, row["file_key"], row["filename"])
        try:
            data = self.fetch_file(resource, MAX_FILE_BYTES)
        except (OSError, ResourceUnavailable):
            data = None
        with self._lock:
            if data is not None and not _text_bytes(data):
                # If a failed slot was already recorded, retain retryable status:
                # only the original event can repair that slot in the Inbox.
                state = "retry" if existing else "rejected"
                self._set_status(key, state)
                return self._reply(state, view)
            view = self.inbox.receive(self.route.scope(anchor), key, resource.file_name, data)
            state = "accepted" if data is not None else "retry"
            self._set_status(key, state)
            return self._reply(state, view)

    def stage_authenticated(self, envelope):
        """Durably accept a verified callback without downloading any attachment."""
        e = normalize_authenticated(envelope, self.route)
        if e is None:
            return self._reply("ignored")
        with self._lock:
            return self._reply(self._stage(e)["status"])

    def submit_authenticated(self, envelope):
        """Synchronous helper for offline tests, not an SDK callback handler."""
        e = normalize_authenticated(envelope, self.route)
        if e is None:
            return self._reply("ignored")
        with self._processing:
            with self._lock:
                row = self._stage(e)
            return self._apply(row)

    def drain(self, limit=8):
        """Run a bounded set of newly staged events away from the SDK callback."""
        if type(limit) is not int or not 1 <= limit <= MAX_FILES:
            raise ValueError("drain limit must be 1..32")
        with self._processing:
            with self._lock:
                records = self._db.execute("""SELECT * FROM feishu_intake_messages
                    WHERE profile=? AND status='pending' ORDER BY rowid LIMIT ?""",
                                           (self.route.profile, limit)).fetchall()
            return [self._apply(r) for r in records]

    def retry_files(self, limit=8):
        """Explicit caller-driven bounded retry of persisted interrupted downloads."""
        if type(limit) is not int or not 1 <= limit <= MAX_FILES:
            raise ValueError("retry limit must be 1..32")
        with self._processing:
            with self._lock:
                records = self._db.execute("""SELECT * FROM feishu_intake_messages
                    WHERE profile=? AND kind='file' AND status IN ('pending','retry')
                    ORDER BY rowid LIMIT ?""", (self.route.profile, limit)).fetchall()
            return [self._apply(r) for r in records]

    def queued_jobs(self):
        """List this route's queued work and exact Inbox scopes; not a worker."""
        with self._lock:
            recent = self._db.execute("""SELECT anchor,inbox_id FROM feishu_intake_batches
                WHERE profile=? AND inbox_id IS NOT NULL ORDER BY rowid""",
                                      (self.route.profile,)).fetchall()
            by_key = {r["inbox_id"]: self.route.scope(r["anchor"]) for r in recent}
            return [{**j, "scope": by_key[j["batch_id"]]} for j in self.inbox.jobs()
                    if j["batch_id"] in by_key]
