"""Local, synthetic attachment batching; channel authentication belongs in an adapter."""

from contextlib import contextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
import json
import sqlite3
from threading import RLock
from uuid import uuid4


MAX_FILES = 32
MAX_BYTES = 4 * 1024 * 1024


def _text(value, limit, *, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise ValueError("invalid or oversized text field")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("control characters are not allowed")
    return value


def _scope_key(scope):
    if not isinstance(scope, tuple) or len(scope) != 5:
        raise ValueError("scope must be (channel, account, conversation, thread, sender)")
    for i, value in enumerate(scope):
        _text(value, 256, empty=(i == 3))
    return json.dumps(scope, ensure_ascii=False, separators=(",", ":"))


def _filename(name):
    from pathlib import PureWindowsPath
    _text(name, 255)
    if name in {".", ".."} or "/" in name or "\\" in name or PureWindowsPath(name).drive:
        raise ValueError("filename must be a basename")
    return name


@dataclass(frozen=True, repr=False)
class _NativeAttachmentReservation:
    task_id: str
    scope: str
    thread_id: str
    expected: int
    instruction_digest: bytes
    owner_binding: bytes


class Inbox:
    """Trusted local API. One collecting batch per scope, one outbox row per batch."""

    def __init__(self, db_path):
        self._lock = RLock()
        self._db = sqlite3.connect(db_path, timeout=20, isolation_level=None,
                                   check_same_thread=False)
        try:
            self._initialize_schema()
        except BaseException:
            # The caller has no instance to close if construction failed.
            with suppress(sqlite3.Error):
                self._db.close()
            raise

    def _initialize_schema(self):
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        # The first application schema is all-or-nothing, including upgrades.
        # A warm, unchanged schema needs no write reservation (deferred BEGIN).
        self._db.executescript("""
            BEGIN;
            CREATE TABLE IF NOT EXISTS batches(
                id TEXT PRIMARY KEY, scope TEXT NOT NULL, instruction TEXT NOT NULL,
                expected INTEGER, state TEXT NOT NULL CHECK(state IN ('collecting','queued'))
            );
            CREATE UNIQUE INDEX IF NOT EXISTS collecting_scope ON batches(scope)
                WHERE state='collecting';
            CREATE TABLE IF NOT EXISTS files(
                seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, event_id TEXT NOT NULL,
                batch_id TEXT NOT NULL REFERENCES batches(id), filename TEXT NOT NULL,
                digest TEXT, content BLOB,
                CHECK((digest IS NULL) = (content IS NULL)), UNIQUE(scope, event_id)
            );
            CREATE INDEX IF NOT EXISTS files_by_batch ON files(batch_id, seq);
            CREATE TABLE IF NOT EXISTS native_attachment_reservations(
                batch_id TEXT PRIMARY KEY NOT NULL REFERENCES batches(id),
                scope TEXT NOT NULL, thread_id TEXT NOT NULL, expected INTEGER NOT NULL,
                instruction_digest BLOB NOT NULL CHECK(typeof(instruction_digest)='blob'
                                                        AND length(instruction_digest)=32),
                owner_binding BLOB NOT NULL CHECK(typeof(owner_binding)='blob' AND length(owner_binding)=32)
            );
            CREATE TABLE IF NOT EXISTS outbox(
                serial INTEGER PRIMARY KEY, batch_id TEXT NOT NULL UNIQUE REFERENCES batches(id),
                payload TEXT NOT NULL
            );
            COMMIT;
        """)

    def close(self):
        with self._lock:
            self._db.close()

    @contextmanager
    def _transaction(self, *, write):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

    @staticmethod
    def _begin_collecting(db, scope, instruction, expected):
        """Trusted writer: share the caller's active SQLite transaction."""
        if not db.in_transaction:
            raise ValueError("attachment writer transaction required")
        key = _scope_key(scope)
        if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 8192:
            raise ValueError("instruction must be non-empty and at most 8192 characters")
        if expected is not None and (type(expected) is not int or not 1 <= expected <= MAX_FILES):
            raise ValueError(f"expected must be 1..{MAX_FILES}, or None")
        if db.execute("SELECT 1 FROM batches WHERE scope=? AND state='collecting'", (key,)).fetchone():
            raise ValueError("finish the current batch before beginning another")
        batch_id = uuid4().hex
        db.execute("INSERT INTO batches VALUES (?,?,?,?,'collecting')", (batch_id, key, instruction, expected))
        return batch_id

    def begin(self, scope, instruction, expected=None):
        with self._transaction(write=True):
            return self._begin_collecting(self._db, scope, instruction, expected)

    @staticmethod
    def _prepare_text(scope, instruction):
        """Validate a text task before acquiring the write lock."""
        key = _scope_key(scope)
        if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 8192:
            raise ValueError("instruction must be non-empty and at most 8192 characters")
        return uuid4().hex, key, instruction

    @staticmethod
    def _begin_text(db, draft):
        """Insert one prepared text task in the caller's active transaction."""
        if not db.in_transaction:
            raise ValueError("text writer transaction required")
        batch_id, key, instruction = draft
        db.execute("INSERT INTO batches VALUES (?,?,?,?, 'queued')", (batch_id, key, instruction, 0))
        payload = {"batch_id": batch_id, "instruction": instruction, "files": []}
        db.execute("INSERT INTO outbox(batch_id,payload) VALUES(?,?)",
                   (batch_id, json.dumps(payload, ensure_ascii=False)))
        return batch_id

    def begin_text(self, scope, instruction):
        """Explicit text-only path; does not weaken required-attachment checks."""
        draft = self._prepare_text(scope, instruction)
        with self._transaction(write=True):
            return self._begin_text(self._db, draft)

    def _batch(self, key, batch_id):
        row = self._db.execute("SELECT * FROM batches WHERE id=? AND scope=?",
                               (batch_id, key)).fetchone()
        if row is None:
            raise ValueError("unknown batch in this scope")
        return row

    def _view(self, batch):
        files = [dict(row) for row in self._db.execute("""
            SELECT event_id,filename,digest AS sha256,
                CASE WHEN digest IS NULL THEN 'failed' ELSE 'ready' END AS status
            FROM files WHERE batch_id=? ORDER BY seq
        """, (batch["id"],))]
        return {"batch_id": batch["id"], "instruction": batch["instruction"],
                "state": batch["state"], "files": files,
                "ready": sum(f["status"] == "ready" for f in files),
                "expected": batch["expected"]}

    def status(self, scope, batch_id):
        with self._transaction(write=False):
            return self._view(self._batch(_scope_key(scope), batch_id))

    def _maybe_queue(self, batch, manual=False):
        view = self._view(batch)
        if view["state"] == "queued":
            return view
        n, expected = len(view["files"]), view["expected"]
        complete = n > 0 and view["ready"] == n and (
            (expected is not None and n == expected) or (expected is None and manual))
        if complete:
            manifest = [{k: f[k] for k in ("event_id", "filename", "sha256")} for f in view["files"]]
            payload = {"batch_id": batch["id"], "instruction": batch["instruction"], "files": manifest}
            self._db.execute("INSERT INTO outbox(batch_id,payload) VALUES(?,?)",
                             (batch["id"], json.dumps(payload, ensure_ascii=False)))
            self._db.execute("UPDATE batches SET state='queued' WHERE id=?", (batch["id"],))
            view["state"] = "queued"
        elif manual:
            raise ValueError("batch has missing or failed attachments")
        return view

    @staticmethod
    def _reservation_row(db, batch_id):
        row = db.execute("""SELECT batch_id,scope,thread_id,expected,instruction_digest,owner_binding
                           FROM native_attachment_reservations WHERE batch_id=?""", (batch_id,)).fetchone()
        return _NativeAttachmentReservation(*row) if row is not None else None

    def _reserve_native_locked(self, reservation):
        """Only the trusted Workbench writer calls inside its validated transaction."""
        if not self._db.in_transaction or type(reservation) is not _NativeAttachmentReservation:
            raise ValueError("native attachment writer required")
        batch = self._batch(reservation.scope, reservation.task_id)
        if batch["state"] != "collecting" or batch["expected"] != reservation.expected:
            return False
        existing = self._reservation_row(self._db, batch["id"])
        if existing is not None:
            return existing == reservation
        if self._db.execute("SELECT 1 FROM files WHERE batch_id=? LIMIT 1", (batch["id"],)).fetchone():
            return False
        self._db.execute("INSERT INTO native_attachment_reservations VALUES(?,?,?,?,?,?)",
                         (reservation.task_id, reservation.scope, reservation.thread_id,
                          reservation.expected, reservation.instruction_digest, reservation.owner_binding))
        return True

    def _attachment_origin_locked(self, batch, reservation):
        actual = self._reservation_row(self._db, batch["id"])
        if reservation is None:
            if actual is not None:
                raise ValueError("this batch accepts only its reserved native source")
        elif type(reservation) is not _NativeAttachmentReservation or actual != reservation or (
                batch["id"] != reservation.task_id or batch["scope"] != reservation.scope
                or batch["expected"] != reservation.expected):
            raise ValueError("native attachment reservation does not match this batch")

    def receive(self, scope, event_id, filename, data):
        key = _scope_key(scope)
        with self._transaction(write=True):
            return self._receive_locked(key, event_id, filename, data)

    def _receive_to_batch(self, scope, batch_id, event_id, filename, data):
        """Keep a Workbench upload pinned to the task that was selected."""
        with self._transaction(write=True):
            return self._receive_locked(_scope_key(scope), event_id, filename, data, task_id=batch_id)

    def _receive_locked(self, key, event_id, filename, data, *, task_id=None, reservation=None):
        if not self._db.in_transaction:
            raise ValueError("attachment writer transaction required")
        _text(event_id, 256)
        _filename(filename)
        if data is not None and (not isinstance(data, bytes) or len(data) > MAX_BYTES):
            raise ValueError(f"data must be bytes (at most {MAX_BYTES}) or None")
        digest = sha256(data).hexdigest() if data is not None else None
        if task_id is not None:
            selected = self._batch(key, task_id)
            self._attachment_origin_locked(selected, reservation)
        existing = self._db.execute("""SELECT batch_id,filename,digest FROM files
            WHERE scope=? AND event_id=?""", (key, event_id)).fetchone()
        if existing:
            batch = self._batch(key, existing["batch_id"])
            if task_id is not None and batch["id"] != task_id:
                raise ValueError("event identifier belongs to a different attachment task")
            if task_id is None:
                self._attachment_origin_locked(batch, reservation)
            if existing["filename"] != filename or (
                digest is not None and existing["digest"] not in (None, digest)
            ):
                raise ValueError("event identifier already used for another payload")
            if existing["digest"] is None and digest is not None and batch["state"] == "collecting":
                self._db.execute("UPDATE files SET digest=?,content=? WHERE scope=? AND event_id=?",
                                 (digest, data, key, event_id))
            return self._maybe_queue(batch)
        batch = self._db.execute("SELECT * FROM batches WHERE scope=? AND state='collecting'",
                                 (key,)).fetchone()
        if batch is None or (task_id is not None and batch["id"] != task_id):
            raise ValueError("no collecting batch for the selected attachment task")
        if task_id is None:
            self._attachment_origin_locked(batch, reservation)
        n = self._db.execute("SELECT COUNT(*) FROM files WHERE batch_id=?",
                             (batch["id"],)).fetchone()[0]
        if n >= (batch["expected"] or MAX_FILES):
            raise ValueError("batch already has its maximum number of attachment events")
        self._db.execute("""INSERT INTO files(scope,event_id,batch_id,filename,digest,content)
            VALUES(?,?,?,?,?,?)""", (key, event_id, batch["id"], filename, digest, data))
        return self._maybe_queue(batch)

    def start(self, scope, batch_id):
        with self._transaction(write=True):
            batch = self._batch(_scope_key(scope), batch_id)
            self._attachment_origin_locked(batch, None)
            return self._maybe_queue(batch, manual=True)

    def jobs(self):
        """Trusted local worker view; does not mark jobs consumed or call any provider."""
        with self._transaction(write=False):
            return [json.loads(r["payload"]) for r in self._db.execute(
                "SELECT payload FROM outbox ORDER BY serial")]

    def read_bytes(self, scope, batch_id, event_id):
        """Read one queued attachment. User-supplied names never become filesystem paths."""
        key = _scope_key(scope)
        with self._transaction(write=False):
            if self._batch(key, batch_id)["state"] != "queued":
                raise ValueError("batch not queued")
            row = self._db.execute("""SELECT content FROM files
                WHERE scope=? AND batch_id=? AND event_id=?""", (key, batch_id, event_id)).fetchone()
            if row is None or row["content"] is None:
                raise ValueError("unknown ready attachment in batch")
            return row["content"]

    def list_batches(self, scope, limit=50):
        """Return at most 100 recent batches in exactly this scope, newest first."""
        key = _scope_key(scope)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer in 1..100")
        with self._transaction(write=False):
            rows = self._db.execute("""SELECT * FROM batches WHERE scope=?
                ORDER BY rowid DESC LIMIT ?""", (key, limit)).fetchall()
            return [self._view(row) for row in rows]
