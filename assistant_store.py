"""Single-user local assistant state. No network, providers or executable actions."""

from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from hmac import compare_digest
from threading import RLock, local
from secrets import token_urlsafe
import re
import sqlite3
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


PROPOSAL_TTL = timedelta(minutes=15)
PROPOSAL_ID = re.compile(r"[A-Za-z0-9_-]{43}\Z")
TURN_TTL = timedelta(hours=24)
TURN_LEASE = timedelta(seconds=120)
MAX_TURN_ATTEMPTS = 3
MODEL_NOTE_LIMIT = 32
OFFLINE = "当前未配置本机模型。这条消息已保存在本对话中，但没有生成模型回答。你仍可手动管理记忆、提醒和草稿。"
TURN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
DRAFT_REQUEST_ID = re.compile(r"[0-9a-f]{32}\Z")
_NEW_DRAFT_ID = object()  # Only the omitted keyword retains legacy creation.
_NEW_REMINDER_ID = object()
_NEW_FOLLOWUP_ID = object()



RECURRENCE_DDL = """CREATE TABLE assistant_recurring_rules(
    id TEXT PRIMARY KEY NOT NULL, text TEXT NOT NULL, zone TEXT NOT NULL,
    minute TEXT NOT NULL, weekday INTEGER CHECK(weekday BETWEEN 0 AND 6),
    revision INTEGER NOT NULL CHECK(revision>=1), last_day TEXT
) WITHOUT ROWID"""


TASK_ALERT_SCHEMA = """CREATE TABLE IF NOT EXISTS assistant_task_alerts(
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE,
    outcome TEXT NOT NULL CHECK(outcome IN ('complete','failed')),
    text TEXT NOT NULL, created_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('unread','dismissed')))"""


def utc(value=None):
    if value is None:
        value = datetime.now(timezone.utc)
    elif isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError("expected an ISO-8601 timestamp with timezone") from None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def field(text, limit):
    if not isinstance(text, str) or not text.strip() or len(text) > limit or "\0" in text:
        raise ValueError(f"expected a nonempty text field of at most {limit} characters")
    return text


MEMORY_CHANGED = "这条记忆已变更或删除，未执行本次操作。请刷新核对后再操作。"
MEMORY_SERVICE_CHANGED = "本机记忆服务已变化，未提交修改。请刷新后重新核对。"
_UNCONDITIONAL = object()  # Only for local callers predating guarded writes.


def memory_match(item_id, text):
    """Content precondition, not a credential or a revision counter."""
    return sha256((item_id + "\0" + text).encode("utf-8")).hexdigest()


def new_id():
    return uuid4().hex


def memory_create_id(epoch, request_id):
    """Derive the exact current-row ID, not a grant or a replay credential."""
    if any(type(value) is not str or not re.fullmatch(r"[0-9a-f]{32}", value)
           for value in (epoch, request_id)):
        raise ValueError("记忆创建编号无效")
    return sha256(("dottttt.manual-memory-create.v1\0" + epoch + "\0" + request_id).encode("ascii")).hexdigest()[:32]


def _draft_request_id(value):
    if type(value) is not str or not DRAFT_REQUEST_ID.fullmatch(value):
        raise ValueError("draft request ID must be 32 lowercase hexadecimal characters")
    return value


def _operation_id(value, *, _legacy_desktop=False):
    # The opted-in compatibility lane uses an internal namespace. Local
    # modern callers and mobile origins may still only supply canonical UUIDs.
    if not isinstance(value, str):
        raise ValueError("turn ID must be a canonical UUID v4")
    candidate = value[3:] if _legacy_desktop is True and value.startswith("ld-") else value
    if not TURN_ID.fullmatch(candidate) or (_legacy_desktop is True and candidate == value):
        raise ValueError("turn ID must be a canonical UUID v4")
    return value


class FirstOfflineNotEligible(ValueError):
    """Classifier/zone abstention refusal for an entirely unused first-send ID."""


def first_offline_thread_id(operation_id):
    # Canonical UUIDv4 in, disjoint (version 8) conversation namespace out.
    compact = _operation_id(operation_id).replace("-", "")
    return compact[:12] + "8" + compact[13:]


def existing_thread_stamp(thread, rowid, created):
    """Fingerprint one extant native app row; never a grant or bearer ID."""
    if type(thread) is not str or type(rowid) is not int or rowid <= 0 or type(created) is not str:
        return None
    return sha256(json.dumps((thread, rowid, created), ensure_ascii=True,
                             separators=(",", ":")).encode("ascii")).digest()


# Fixed SQL only. Exclude a one-shot turn's two anchors *before* a model's
# history limit; ordinary owner history and local receipts remain unchanged.
_NATIVE_HISTORY_FILTER = """NOT EXISTS (
    SELECT 1 FROM assistant_turn_operations one_shot
    JOIN assistant_native_turn_origins native ON native.operation_id=one_shot.id
    WHERE one_shot.user_message_id=m.id OR one_shot.assistant_message_id=m.id
)"""


class AssistantStore:
    """Thread-safe managed connection to a private, trusted local workspace."""
    def __init__(self, db_path):
        self._lock = RLock()
        self._native_mobile = local()
        self._recurring_epoch = new_id()
        self._recurring_active = {}
        self._recurring_deleted = set()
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
        # Keep fresh/upgrade DDL atomic. A deferred transaction allows a
        # warm workspace to initialize without reserving the writer lock.
        self._db.executescript("BEGIN;\n" + TASK_ALERT_SCHEMA + ";\n" + """
            CREATE TABLE IF NOT EXISTS assistant_threads(
              id TEXT PRIMARY KEY,title TEXT NOT NULL,created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS assistant_messages(
              id TEXT PRIMARY KEY,thread_id TEXT NOT NULL REFERENCES assistant_threads(id),
              role TEXT NOT NULL,text TEXT NOT NULL,created_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS thread_history ON assistant_messages(thread_id);
            CREATE TABLE IF NOT EXISTS assistant_turn_operations(
              id TEXT PRIMARY KEY, thread_id TEXT NOT NULL REFERENCES assistant_threads(id),
              user_message_id TEXT NOT NULL UNIQUE REFERENCES assistant_messages(id),
              assistant_message_id TEXT UNIQUE REFERENCES assistant_messages(id),
              state TEXT NOT NULL CHECK(state IN
                ('pending','running','failed','unknown','complete','superseded')),
              attempts INTEGER NOT NULL CHECK(attempts BETWEEN 0 AND 3),
              attempt_id TEXT UNIQUE, lease_until TEXT,
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL, expires_at TEXT NOT NULL,
              CHECK ((attempts=0) = (attempt_id IS NULL)),
              CHECK ((state='running') = (lease_until IS NOT NULL)),
              CHECK ((state='complete') = (assistant_message_id IS NOT NULL)),
              CHECK (state IN ('pending','superseded') OR attempts>0),
              CHECK (state<>'pending' OR attempts=0));
            CREATE INDEX IF NOT EXISTS assistant_turn_thread
              ON assistant_turn_operations(thread_id);
            CREATE TABLE IF NOT EXISTS assistant_mobile_turn_origins(
              operation_id TEXT PRIMARY KEY REFERENCES assistant_turn_operations(id) ON DELETE CASCADE,
              origin_binding BLOB NOT NULL CHECK(typeof(origin_binding)='blob'
                                                   AND length(origin_binding)=32)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS assistant_native_turn_origins(
              operation_id TEXT PRIMARY KEY REFERENCES assistant_turn_operations(id) ON DELETE CASCADE,
              origin_binding BLOB NOT NULL CHECK(typeof(origin_binding)='blob'
                                                   AND length(origin_binding)=32)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS assistant_memory(
              id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS assistant_reminders(
              id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL,
              due_at TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('scheduled','fired')));
            CREATE INDEX IF NOT EXISTS pending_due ON assistant_reminders(state,due_at);
            CREATE TABLE IF NOT EXISTS assistant_reminder_cancellations(
              reminder_id TEXT PRIMARY KEY REFERENCES assistant_reminders(id),
              cancelled_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS assistant_alerts(
              id TEXT PRIMARY KEY,reminder_id TEXT NOT NULL UNIQUE REFERENCES assistant_reminders(id),
              text TEXT NOT NULL,due_at TEXT NOT NULL,created_at TEXT NOT NULL,
              state TEXT NOT NULL CHECK(state IN ('unread','dismissed')));
            CREATE TABLE IF NOT EXISTS assistant_followups(
              id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL,
              next_step TEXT NOT NULL,due_at TEXT,
              reminder_id TEXT UNIQUE REFERENCES assistant_reminders(id),
              state TEXT NOT NULL CHECK(state IN ('open','done')),completed_at TEXT);
            CREATE TABLE IF NOT EXISTS assistant_local_proposals(
              id TEXT PRIMARY KEY,
              thread_id TEXT NOT NULL REFERENCES assistant_threads(id),
              message_id TEXT NOT NULL UNIQUE REFERENCES assistant_messages(id),
              kind TEXT NOT NULL CHECK(kind IN ('reminder','followup')),
              text TEXT NOT NULL,next_step TEXT,due_at TEXT,preview_local_time TEXT,
              created_at TEXT NOT NULL,expires_at TEXT NOT NULL,
              state TEXT NOT NULL CHECK(state IN ('pending','confirmed','rejected','expired')),
              receipt_id TEXT UNIQUE,decided_at TEXT,
              target_reminder_id TEXT UNIQUE REFERENCES assistant_reminders(id),
              target_followup_id TEXT UNIQUE REFERENCES assistant_followups(id),
              CHECK ((kind='reminder' AND next_step IS NULL AND due_at IS NOT NULL)
                     OR (kind='followup' AND next_step IS NOT NULL)),
              CHECK ((due_at IS NULL) = (preview_local_time IS NULL)),
              CHECK ((state='pending' AND receipt_id IS NULL AND decided_at IS NULL
                      AND target_reminder_id IS NULL AND target_followup_id IS NULL)
                     OR (state IN ('rejected','expired') AND receipt_id IS NOT NULL
                         AND decided_at IS NOT NULL AND target_reminder_id IS NULL
                         AND target_followup_id IS NULL)
                     OR (state='confirmed' AND receipt_id IS NOT NULL AND decided_at IS NOT NULL
                         AND ((kind='reminder' AND target_reminder_id IS NOT NULL
                               AND target_followup_id IS NULL)
                              OR (kind='followup' AND target_followup_id IS NOT NULL
                                  AND ((due_at IS NULL) = (target_reminder_id IS NULL)))))));
            CREATE INDEX IF NOT EXISTS local_proposals_by_thread
              ON assistant_local_proposals(thread_id);
            CREATE TABLE IF NOT EXISTS assistant_drafts(
              id TEXT PRIMARY KEY,text TEXT NOT NULL,created_at TEXT NOT NULL,
              state TEXT NOT NULL CHECK(state IN ('pending','approved','rejected')));
            COMMIT;
        """)

    def close(self):
        with self._lock:
            self._db.close()

    @contextmanager
    def _tx(self, write=False):
        scoped = getattr(self._native_mobile, "thread", None)
        if not self._lock.acquire(blocking=scoped is None):
            raise sqlite3.OperationalError("selected app database busy")
        previous = None
        try:
            if scoped is not None:
                previous = self._db.execute("PRAGMA busy_timeout").fetchone()[0]
                self._db.execute("PRAGMA busy_timeout=0")
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                if scoped is not None:
                    thread, expected = scoped
                    row = self._db.execute("""SELECT rowid,created_at FROM assistant_threads
                        WHERE id=? AND length(created_at) BETWEEN 1 AND 64""", (thread,)).fetchone()
                    if row is None or existing_thread_stamp(thread, *row) != expected:
                        raise ValueError("selected app thread is no longer current")
                yield
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        finally:
            try:
                if previous is not None:
                    self._db.execute(f"PRAGMA busy_timeout={int(previous)}")
            finally:
                self._lock.release()

    @contextmanager
    def _expect_existing_mobile_thread(self, thread, stamp):
        """Native composition only. Check exact row inside each guarded SQLite transaction."""
        if (type(thread) is not str or re.fullmatch(r"[0-9a-f]{32}", thread) is None
                or type(stamp) is not bytes or len(stamp) != 32
                or getattr(self._native_mobile, "thread", None) is not None):
            raise ValueError("exact native selected app row required")
        self._native_mobile.thread = (thread, stamp)
        try:
            yield
        finally:
            del self._native_mobile.thread

    def _insert(self, table, **record):
        # Table/column names are internal literals, never user input.
        keys = list(record)
        self._db.execute(f"INSERT INTO assistant_{table} ({','.join(keys)}) "
                         f"VALUES ({','.join('?' for _ in keys)})", list(record.values()))
        return record

    def _one(self, table, item_id):
        row = self._db.execute(f"SELECT * FROM assistant_{table} WHERE id=?",
                               (field(item_id, 128),)).fetchone()
        if row is None:
            raise ValueError("unknown record")
        return dict(row)

    def _rows(self, sql, params=()):
        return [dict(r) for r in self._db.execute(sql, params)]

    def new_thread(self, title):
        with self._tx(True):
            return self._insert("threads", id=new_id(), title=field(title, 256), created_at=utc())

    def threads(self):
        with self._tx():
            return self._rows("SELECT * FROM assistant_threads ORDER BY rowid DESC")

    def history_head(self, thread_id):
        """Read one exact conversation's change hint without its contents."""
        with self._tx():
            self._one("threads", thread_id)
            row = self._db.execute("SELECT id FROM assistant_messages WHERE thread_id=? "
                                   "ORDER BY rowid DESC LIMIT 1", (thread_id,)).fetchone()
            return row["id"] if row is not None else None

    def history(self, thread_id):
        with self._tx():
            self._one("threads", thread_id)
            return self._rows("SELECT * FROM assistant_messages WHERE thread_id=? ORDER BY rowid",
                              (thread_id,))

    def model_history(self, thread_id):
        """Legacy ordinary model context only; never re-send a native once-only turn."""
        with self._tx():
            self._one("threads", thread_id)
            return self._rows(f"""SELECT m.* FROM assistant_messages m
                              WHERE m.thread_id=? AND {_NATIVE_HISTORY_FILTER} ORDER BY m.rowid""", (thread_id,))

    def _reply_with_current_notes(self, text, guard):
        # Compare under the same BEGIN IMMEDIATE as publication. A provider
        # request never keeps a DB transaction open. The extra row distinguishes
        # a complete note snapshot from a truncated one (saved-only answers).
        if guard is not None:
            prior, changed = guard
            current = self._rows("SELECT * FROM assistant_memory ORDER BY rowid DESC LIMIT ?",
                                 (MODEL_NOTE_LIMIT + 1,))
            if current != prior:
                return changed
        return text

    def append(self, thread_id, role, text, *, _note_guard=None):
        if role not in ("user", "assistant"):
            raise ValueError("role must be user or assistant")
        with self._tx(True):
            self._one("threads", thread_id)
            if role == "assistant":
                text = self._reply_with_current_notes(text, _note_guard)
            return self._insert("messages", id=new_id(), thread_id=thread_id, role=role,
                                text=field(text, 32768), created_at=utc())

    def _turn_row(self, thread_id, operation_id, *, _legacy_desktop=False, _view=None):
        db, schema = _view or (self._db, "main")
        row = db.execute(f"""
            SELECT * FROM {schema}.assistant_turn_operations WHERE thread_id=? AND id=?
        """, (field(thread_id, 128), _operation_id(operation_id, _legacy_desktop=_legacy_desktop))).fetchone()
        if row is None:
            raise ValueError("unknown turn in this conversation")
        return dict(row)

    def _turn_has_newer_user(self, row, *, _view=None):
        db, schema = _view or (self._db, "main")
        return db.execute(f"""
            SELECT 1 FROM {schema}.assistant_messages
             WHERE thread_id=? AND role='user' AND rowid > (
                SELECT rowid FROM {schema}.assistant_messages
                 WHERE id=? AND thread_id=? AND role='user'
             ) LIMIT 1
        """, (row["thread_id"], row["user_message_id"], row["thread_id"])).fetchone() is not None

    def _turn_state(self, row, moment, *, _view=None):
        state = row["state"]
        if state not in ("complete", "superseded") and self._turn_has_newer_user(row, _view=_view):
            state = "superseded"
        elif state == "running" and row["lease_until"] <= moment:
            # Lease elapsed without a local receipt. The previous model call,
            # if any, might still have run; do not call that success or failure.
            state = "unknown"
        elif state == "pending" and row["expires_at"] <= moment:
            state = "expired"
        return state

    def _turn_view(self, row, moment):
        native = self._is_native_turn(row["id"])
        state = self._native_ack(row, moment)["state"] if native else self._turn_state(row, moment)
        assistant = row["assistant_message_id"]
        return {**{key: row[key] for key in (
                    "id", "thread_id", "attempts", "created_at", "updated_at", "expires_at")},
                **({"origin": "native_once"} if native else {}),
                "state": state, "max_attempts": 1 if native else MAX_TURN_ATTEMPTS,
                "retryable": (not native and state in ("pending", "failed", "unknown")
                              and row["attempts"] < MAX_TURN_ATTEMPTS
                              and row["expires_at"] > moment),
                "lease_until": row["lease_until"] if state in ("running", "unknown") else None,
                "user_message": self._one("messages", row["user_message_id"]),
                "assistant_message": self._one("messages", assistant) if assistant else None}

    def _turn_supersede(self, row, moment):
        if row["state"] not in ("complete", "superseded") and self._turn_has_newer_user(row):
            self._db.execute("""
                UPDATE assistant_turn_operations SET state='superseded',lease_until=NULL,updated_at=?
                WHERE id=?
            """, (moment, row["id"]))
            return {**row, "state": "superseded", "lease_until": None, "updated_at": moment}
        return row

    def _mobile_turn_binding(self, operation_id, *, _view=None):
        db, schema = _view or (self._db, "main")
        row = db.execute(
            f"SELECT origin_binding FROM {schema}.assistant_mobile_turn_origins WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        return row["origin_binding"] if row is not None else None

    def _insert_pending_turn(self, thread_id, operation_id, text, moment):
        # All trusted admissions use the same durable turn queue.
        message = self._insert("messages", id=new_id(), thread_id=thread_id,
                               role="user", text=text, created_at=moment)
        self._db.execute("""
            UPDATE assistant_turn_operations SET state='superseded',lease_until=NULL,updated_at=?
            WHERE thread_id=? AND state NOT IN ('complete','superseded')
              AND NOT (state IN ('failed','unknown') AND EXISTS (
                SELECT 1 FROM assistant_native_turn_origins n WHERE n.operation_id=assistant_turn_operations.id))
        """, (moment, thread_id))
        return self._insert("turn_operations", id=operation_id, thread_id=thread_id,
            user_message_id=message["id"], assistant_message_id=None, state="pending", attempts=0,
            attempt_id=None, lease_until=None, created_at=moment, updated_at=moment,
            expires_at=utc(datetime.fromisoformat(moment) + TURN_TTL))

    def begin_turn(self, thread_id, operation_id, text, *, now=None, _legacy_desktop=False,
                   _fixed_offline=False):
        """Admit once; worker paths claim separately. Only the plain offline route
        may atomically finish a *new* turn with the store's fixed receipt.
        """
        if type(_fixed_offline) is not bool or (_fixed_offline and _legacy_desktop):
            raise ValueError("invalid offline receipt policy")
        operation_id = _operation_id(operation_id, _legacy_desktop=_legacy_desktop)
        text = field(text, 8000)
        with self._tx(True):
            self._one("threads", thread_id)
            moment = utc(now)
            row = self._db.execute("SELECT * FROM assistant_turn_operations WHERE id=?",
                                   (operation_id,)).fetchone()
            if row is not None:
                # Do not reveal the old thread or payload to a mismatched reuse.
                if (row["thread_id"] != thread_id or self._mobile_turn_binding(operation_id) is not None
                        or self._is_native_turn(operation_id)
                        or self._one("messages", row["user_message_id"])["text"] != text):
                    raise ValueError("turn ID cannot be reused with this conversation or message")
                return {"created": False, "turn": self._turn_view(row, moment)}
            row = self._insert_pending_turn(thread_id, operation_id, text, moment)
            if _fixed_offline:
                # No external work, user-supplied reply, or history/memory read.
                # No competing writer can supersede this row within our BEGIN
                # IMMEDIATE. Replays above stay read-only, including old pending turns.
                row = self._reserve_turn(row, moment)
                row = self._commit_turn_attempt(row, OFFLINE, moment, require_live_lease=True)
            return {"created": True, "turn": self._turn_view(row, moment)}

    def _exact_first_offline_pair(self, thread_id, operation_id, moment):
        """Read and verify the first two physical rows inside the caller's transaction."""
        thread = self._db.execute("SELECT * FROM assistant_threads WHERE id=?", (thread_id,)).fetchone()
        row = self._db.execute("SELECT * FROM assistant_turn_operations WHERE id=?", (operation_id,)).fetchone()
        if thread is None and row is None:
            return None
        if (thread is None or row is None or row["thread_id"] != thread_id or row["state"] != "complete"
                or row["attempts"] != 1 or row["lease_until"] is not None
                or thread["created_at"] != row["created_at"] or row["updated_at"] != row["created_at"]
                or self._mobile_turn_binding(operation_id) is not None or self._is_native_turn(operation_id)):
            raise ValueError("first send identity already used")
        turn = self._turn_view(row, moment)
        user, reply = turn["user_message"], turn["assistant_message"]
        first = self._db.execute("SELECT id FROM assistant_messages WHERE thread_id=? ORDER BY rowid LIMIT 2",
                                 (thread_id,)).fetchall()
        if (not reply or user["thread_id"] != thread_id or user["role"] != "user"
                or reply["thread_id"] != thread_id or reply["role"] != "assistant" or reply["text"] != OFFLINE
                or user["created_at"] != thread["created_at"] or reply["created_at"] != thread["created_at"]
                or [r["id"] for r in first] != [user["id"], reply["id"]]):
            raise ValueError("first send identity already used")
        return {"thread": dict(thread), "turn": turn, "messages": [user, reply]}

    def _first_offline_receipt(self, operation_id):
        if getattr(self._native_mobile, "thread", None) is not None:
            raise ValueError("ordinary first send cannot use a native mobile scope")
        thread_id = first_offline_thread_id(operation_id)
        with self._tx():
            pair = self._exact_first_offline_pair(thread_id, operation_id, utc())
            if pair is None:
                raise ValueError("unknown first send")
            return pair

    def _begin_first_offline_turn(self, operation_id, title, text, *, tz, now=None, _fresh_only=False):
        """One explicit owner-local first Send; never a mobile/model/approval entrance."""
        if getattr(self._native_mobile, "thread", None) is not None:
            raise ValueError("ordinary first send cannot use a native mobile scope")
        thread_id = first_offline_thread_id(operation_id)
        title, text = field(title, 160), field(text, 8000)
        from assistant_proposal import propose
        with self._tx(True):
            moment = utc(now)
            # A reused or ambiguous address is NEVER a noneligible/no-write
            # receipt. Classify only after checking the original operation.
            pair = self._exact_first_offline_pair(thread_id, operation_id, moment)
            if pair is not None:
                if _fresh_only or pair["thread"]["title"] != title or pair["messages"][0]["text"] != text:
                    raise ValueError("first send identity already used")
                return pair
            # A typed refusal exits by rollback, before the first INSERT. Never
            # trust a client-side classification and never generate a proposal here.
            decision = propose(text, now=datetime.fromisoformat(moment), tz=tz)["status"]
            if decision in ("proposal", "clarify"):
                raise FirstOfflineNotEligible("first offline send requires plain chat")
            if decision != "abstain":
                raise ValueError("first send classification not verified")
            thread = self._insert("threads", id=thread_id, title=title, created_at=moment)
            row = self._insert_pending_turn(thread_id, operation_id, text, moment)
            row = self._reserve_turn(row, moment)
            row = self._commit_turn_attempt(row, OFFLINE, moment, require_live_lease=True)
            turn = self._turn_view(row, moment)
            if turn["state"] != "complete":
                raise ValueError("first offline send did not complete")
            return {"thread": thread, "turn": turn,
                    "messages": [turn["user_message"], turn["assistant_message"]]}

    def begin_mobile_model_turn(self, thread_id, operation_id, text, *, origin_binding, now=None):
        """Admit only after a trusted caller revalidates the exact mobile consent.

        The binding is a domain-separated 32-byte digest derived by the local
        caller from verified workspace/device/session/consent identity. It is
        neither a cookie, a consent secret nor an authorization by itself; the
        caller must not accept it from the wire. This method neither claims
        the turn nor reads history or invokes a model. Never wire it directly
        into a remote route.
        """
        if type(origin_binding) is not bytes or len(origin_binding) != 32:
            raise ValueError("mobile turn admission denied")
        try:
            thread_id = field(thread_id, 128)
            operation_id, text = _operation_id(operation_id), field(text, 8000)
        except ValueError:
            raise ValueError("mobile turn admission denied") from None
        with self._tx(True):
            moment = utc(now)
            row = self._db.execute("SELECT * FROM assistant_turn_operations WHERE id=?",
                                   (operation_id,)).fetchone()
            if row is not None:
                binding = self._mobile_turn_binding(operation_id)
                if (row["thread_id"] != thread_id or binding is None
                        or not compare_digest(binding, origin_binding)
                        or self._one("messages", row["user_message_id"])["text"] != text):
                    raise ValueError("mobile turn admission denied")
                state = "expired" if row["expires_at"] <= moment else self._turn_state(row, moment)
                return {"created": False, "state": state}
            if self._db.execute("SELECT 1 FROM assistant_threads WHERE id=?",
                                (thread_id,)).fetchone() is None:
                raise ValueError("mobile turn admission denied")
            self._insert_pending_turn(thread_id, operation_id, text, moment)
            self._insert("mobile_turn_origins", operation_id=operation_id, origin_binding=origin_binding)
            return {"created": True, "state": "pending"}

    def _is_native_turn(self, operation_id):
        # Only the local bound writer ever reads the binding itself.
        return self._db.execute("SELECT 1 FROM assistant_native_turn_origins WHERE operation_id=?",
                                (operation_id,)).fetchone() is not None

    def _native_turn_binding(self, operation_id):
        row = self._db.execute("SELECT origin_binding FROM assistant_native_turn_origins WHERE operation_id=?",
                               (operation_id,)).fetchone()
        return row[0] if row is not None else None

    def _native_ack(self, row, moment):
        # A closed native result is durable, including a known failure even if
        # a newer user message exists. A still-running expired lease is unknown.
        state = row["state"]
        if state in ("pending", "running"):
            state = self._turn_state(row, moment)
        return {"state": state, "attempts": row["attempts"], "retryable": False}

    def _bound_native_turn(self, thread_id, operation_id, origin_binding):
        if type(origin_binding) is not bytes or len(origin_binding) != 32:
            raise ValueError("native turn access denied")
        row = self._turn_row(thread_id, operation_id)
        stored = self._native_turn_binding(operation_id)
        if type(stored) is not bytes or not compare_digest(stored, origin_binding):
            raise ValueError("native turn access denied")
        return row

    def begin_native_model_turn(self, thread_id, operation_id, text, *, origin_binding, now=None):
        """Admit only an explicitly authorized in-process native owner; never a route.

        The opaque 32-byte origin is supplied by that live owner, never by HTTP.
        It binds its exact store, scope, model, operation, and text. A stored
        binding does not confer authority to claim after restart or reconfigure.
        """
        if type(origin_binding) is not bytes or len(origin_binding) != 32:
            raise ValueError("native turn access denied")
        thread_id, operation_id, text = field(thread_id, 128), _operation_id(operation_id), field(text, 8000)
        with self._tx(True):
            moment = utc(now)
            found = self._db.execute("SELECT 1 FROM assistant_turn_operations WHERE id=?", (operation_id,)).fetchone()
            if found is not None:
                row = self._bound_native_turn(thread_id, operation_id, origin_binding)
                if self._one("messages", row["user_message_id"])["text"] != text:
                    raise ValueError("native turn access denied")
                return {"created": False, "state": self._native_ack(row, moment)["state"]}
            self._one("threads", thread_id)
            self._insert_pending_turn(thread_id, operation_id, text, moment)
            self._insert("native_turn_origins", operation_id=operation_id, origin_binding=origin_binding)
            return {"created": True, "state": "pending"}

    def claim_native_model_turn(self, thread_id, operation_id, *, origin_binding, now=None):
        """One reservation ever; reads metadata, not history, memory or prompt text."""
        with self._tx(True):
            moment = utc(now)
            row = self._bound_native_turn(thread_id, operation_id, origin_binding)
            ack = self._native_ack(row, moment)
            if ack["state"] != "pending" or row["attempts"] != 0:
                return {"attempt_id": None, "ack": ack}
            updated = self._reserve_turn(row, moment)
            return {"attempt_id": updated["attempt_id"], "ack": self._native_ack(updated, moment)}

    def _native_attempt(self, thread_id, operation_id, attempt_id, origin_binding):
        row = self._bound_native_turn(thread_id, operation_id, origin_binding)
        if (type(attempt_id) is not str or PROPOSAL_ID.fullmatch(attempt_id) is None or row["attempts"] != 1
                or not compare_digest(row["attempt_id"], attempt_id)):
            raise ValueError("native turn access denied")
        return row

    def complete_native_model_turn(self, thread_id, operation_id, attempt_id, reply, *, origin_binding, now=None):
        """The owner must hold its live authorization fence through this short transaction."""
        reply = field(reply, 16000)
        if len(reply.encode("utf-8")) > 32768:
            raise ValueError("native reply too large")
        with self._tx(True):
            moment = utc(now)
            row = self._native_attempt(thread_id, operation_id, attempt_id, origin_binding)
            if row["state"] == "running":
                row = self._turn_supersede(row, moment)
                row = self._commit_turn_attempt(row, reply, moment, require_live_lease=True)
            return self._native_ack(row, moment)

    def fail_native_model_turn(self, thread_id, operation_id, attempt_id, *, origin_binding, unknown=False, now=None):
        """Close without a synthetic reply. No retry, provider, or content read."""
        if type(unknown) is not bool:
            raise ValueError("unknown must be boolean")
        with self._tx(True):
            moment = utc(now)
            row = self._native_attempt(thread_id, operation_id, attempt_id, origin_binding)
            if row["state"] == "running":
                row = self._turn_supersede(row, moment)
                if row["state"] == "running":
                    uncertain = unknown or row["lease_until"] <= moment or row["expires_at"] <= moment
                    row = self._update_closed_turn(row, "unknown" if uncertain else "failed", moment)
            return self._native_ack(row, moment)

    def turn_status(self, thread_id, operation_id, *, now=None):
        """Return local evidence only: this never claims or calls a model."""
        with self._tx():
            turn = self._turn_view(self._turn_row(thread_id, operation_id), utc(now))
            if self._mobile_turn_binding(operation_id) is not None:
                turn["retryable"] = False  # Wait for a separate scoped worker path.
            return turn

    def tracked_turns(self, thread_id, *, now=None):
        """Bounded recovery views for recent operations not already replied to."""
        with self._tx():
            self._one("threads", thread_id)
            moment = utc(now)
            return [self._turn_view(row, moment) for row in self._rows("""
                SELECT * FROM assistant_turn_operations
                WHERE thread_id=? AND state<>'complete' AND expires_at>?
                AND substr(id,1,3)<>'ld-'
                AND NOT EXISTS (SELECT 1 FROM assistant_mobile_turn_origins origin
                                WHERE origin.operation_id=assistant_turn_operations.id)
                ORDER BY rowid DESC LIMIT 25
            """, (thread_id, moment))]

    def _legacy_desktop_history_locked(self, thread_id, anchor_id, anchor_role, limit):
        # Scope the history by row order, not by timestamps. Exclude the actual
        # recorded user and assistant rows of mobile-origin operations in SQL
        # so their contents are not read into this compatibility lane.
        return self._rows(f"""
            SELECT id,thread_id,role,text,created_at FROM (
                SELECT m.rowid,m.id,m.thread_id,m.role,m.text,m.created_at
                FROM assistant_messages m
                WHERE m.thread_id=? AND m.rowid <= (
                    SELECT anchor.rowid FROM assistant_messages anchor
                    WHERE anchor.id=? AND anchor.thread_id=? AND anchor.role=?
                )
                AND {_NATIVE_HISTORY_FILTER}
                AND NOT EXISTS (
                    SELECT 1 FROM assistant_turn_operations mobile_op
                    JOIN assistant_mobile_turn_origins origin ON origin.operation_id=mobile_op.id
                    WHERE mobile_op.user_message_id=m.id OR mobile_op.assistant_message_id=m.id
                )
                ORDER BY m.rowid DESC LIMIT ?
            ) ORDER BY rowid
        """, (thread_id, anchor_id, thread_id, anchor_role, limit))

    def legacy_desktop_turn_messages(self, thread_id, operation_id):
        """Local compatibility view ending at this desktop turn's exact anchor."""
        with self._tx():
            row = self._turn_row(thread_id, operation_id, _legacy_desktop=True)
            if self._mobile_turn_binding(row["id"]) is not None or self._is_native_turn(row["id"]):
                raise ValueError("unknown turn in this conversation")
            reply_id = row["assistant_message_id"] if row["state"] == "complete" else None
            anchor = reply_id or row["user_message_id"]
            rows = self._legacy_desktop_history_locked(
                thread_id, anchor, "assistant" if reply_id else "user", -1)
            if not rows or rows[-1]["id"] != anchor:
                raise ValueError("original desktop message unavailable")
            return rows

    def claim_turn(self, thread_id, operation_id, *, retry=False, expected_attempts=None,
                   now=None, _legacy_desktop=False):
        """Reserve one local attempt. Nothing in this store invokes a model.

        The normal initial caller claims only a newly accepted operation. An
        explicit UI retry supplies the displayed attempts value; retransmitting
        that same request cannot reserve a further attempt after a late failure.
        """
        if type(_legacy_desktop) is not bool:
            raise ValueError("expected a fixed desktop history policy")
        if type(retry) is not bool or (retry and (
                type(expected_attempts) is not int or not 0 <= expected_attempts <= MAX_TURN_ATTEMPTS
                )) or (not retry and expected_attempts is not None):
            raise ValueError("retry requires the displayed attempt count")
        with self._tx(True):
            moment = utc(now)
            row = self._turn_row(thread_id, operation_id, _legacy_desktop=_legacy_desktop)
            if self._mobile_turn_binding(row["id"]) is not None or self._is_native_turn(row["id"]):
                # The legacy worker can attach global memory. A future mobile
                # worker must claim through a separate, origin-scoped path.
                raise ValueError("unknown turn in this conversation")
            row = self._turn_supersede(row, moment)
            view = self._turn_view(row, moment)
            if (not view["retryable"] or (retry and row["attempts"] != expected_attempts)
                    or (not retry and view["state"] != "pending")):
                return {"turn": view, "attempt_id": None, "history": None}
            if _legacy_desktop:
                history = self._legacy_desktop_history_locked(
                    thread_id, row["user_message_id"], "user", 24)
            else:
                history = self._rows(f"""
                    SELECT id,thread_id,role,text,created_at FROM (
                        SELECT m.rowid,m.id,m.thread_id,m.role,m.text,m.created_at FROM assistant_messages m
                        WHERE m.thread_id=? AND {_NATIVE_HISTORY_FILTER} AND m.rowid <= (
                           SELECT rowid FROM assistant_messages
                           WHERE id=? AND thread_id=? AND role='user'
                        )
                        ORDER BY rowid DESC LIMIT 24
                    ) ORDER BY rowid
                """, (thread_id, row["user_message_id"], thread_id))
            if not history or history[-1]["id"] != row["user_message_id"]:
                raise ValueError("original user message unavailable")
            updated = self._reserve_turn(row, moment)
            return {"turn": self._turn_view(updated, moment), "attempt_id": updated["attempt_id"],
                    "history": history}

    def _reserve_turn(self, row, moment):
        lease = utc(datetime.fromisoformat(moment) + TURN_LEASE)
        attempt = token_urlsafe(32)
        attempts = row["attempts"] + 1
        self._db.execute("""
            UPDATE assistant_turn_operations
            SET state='running',attempts=?,attempt_id=?,lease_until=?,updated_at=? WHERE id=?
        """, (attempts, attempt, lease, moment, row["id"]))
        return {**row, "state": "running", "attempts": attempts, "attempt_id": attempt,
                "lease_until": lease, "updated_at": moment}

    def _bound_mobile_turn(self, thread_id, operation_id, origin_binding, *, _view=None):
        if type(origin_binding) is not bytes or len(origin_binding) != 32:
            raise ValueError("mobile turn access denied")
        try:
            row = self._turn_row(thread_id, operation_id, _view=_view)
        except ValueError:
            raise ValueError("mobile turn access denied") from None
        saved = self._mobile_turn_binding(row["id"], _view=_view)
        if saved is None or not compare_digest(saved, origin_binding):
            raise ValueError("mobile turn access denied")
        return row

    def _mobile_turn_ack(self, row, moment, *, _view=None):
        state = "expired" if row["expires_at"] <= moment else self._turn_state(row, moment, _view=_view)
        return {"state": state, "attempts": row["attempts"],
                "retryable": (state in ("pending", "failed", "unknown")
                              and row["attempts"] < MAX_TURN_ATTEMPTS)}

    def mobile_model_turn_ack(self, thread_id, operation_id, *, origin_binding, now=None):
        """Read a minimal acknowledgement, not original text, reply or history.

        A trusted caller must check current mobile authorization and serialize
        the read with revocation. An origin digest is not a session credential.
        """
        with self._tx():
            row = self._bound_mobile_turn(thread_id, operation_id, origin_binding)
            return self._mobile_turn_ack(row, utc(now))

    def claim_mobile_model_turn(self, thread_id, operation_id, *, origin_binding,
                                expected_attempts, now=None):
        """Explicitly reserve a bound attempt using the observed attempt count.

        Zero is the initial pending attempt. There is no automatic restart
        claim, sweep or retry. The caller must check live consent, serialize
        this short claim with revocation, and dispatch only a fresh admission
        or an explicit continuation. Do not hold that lock during a model
        call. The attempt ID is internal, not part of the acknowledgement.
        This method reads no history, memory or user/reply text.
        """
        if type(expected_attempts) is not int or not 0 <= expected_attempts <= MAX_TURN_ATTEMPTS:
            raise ValueError("mobile turn access denied")
        with self._tx(True):
            row = self._bound_mobile_turn(thread_id, operation_id, origin_binding)
            moment = utc(now)
            ack = self._mobile_turn_ack(row, moment)
            if not ack["retryable"] or row["attempts"] != expected_attempts:
                return {"attempt_id": None, "ack": ack}
            updated = self._reserve_turn(row, moment)
            return {"attempt_id": updated["attempt_id"], "ack": self._mobile_turn_ack(updated, moment)}

    def complete_mobile_model_turn(self, thread_id, operation_id, attempt_id, reply,
                                   *, origin_binding, now=None):
        """Persist only the exact bound, live attempt; return a state-only ack.

        The caller must revalidate live mobile consent and serialize this short
        transaction with revocation, never holding that lock during a model
        call. Do not fall back to legacy completion or expose reply text here.
        """
        if type(attempt_id) is not str or not PROPOSAL_ID.fullmatch(attempt_id):
            raise ValueError("mobile turn access denied")
        try:
            reply = field(reply, 16000)
        except ValueError:
            raise ValueError("mobile turn access denied") from None
        with self._tx(True):
            row = self._bound_mobile_turn(thread_id, operation_id, origin_binding)
            if not row["attempt_id"] or not compare_digest(row["attempt_id"], attempt_id):
                raise ValueError("mobile turn access denied")
            moment = utc(now)
            row = self._turn_supersede(row, moment)
            completed = self._commit_turn_attempt(row, reply, moment, require_live_lease=True)
            return self._mobile_turn_ack(completed, moment)

    @staticmethod
    def _valid_mobile_reply_scope(thread_id, operation_id, origin_binding):
        return (type(thread_id) is str and re.fullmatch(r"[0-9a-f]{32}", thread_id) is not None
                and type(operation_id) is str and TURN_ID.fullmatch(operation_id) is not None
                and type(origin_binding) is bytes and len(origin_binding) == 32)

    def _completed_mobile_reply_locked(self, row, moment, *, expected_text=None, _view=None):
        db, schema = _view or (self._db, "main")
        if (row["state"] != "complete" or not row["updated_at"] <= moment < row["expires_at"]
                or self._turn_has_newer_user(row, _view=_view)):
            return None
        # Check the actual persisted reply and its original user anchor in the
        # same snapshot as the operation, never a desktop-facing turn view.
        result = db.execute(f"""SELECT reply.text
            FROM {schema}.assistant_messages reply JOIN {schema}.assistant_messages anchor
              ON anchor.id=? AND anchor.thread_id=reply.thread_id AND anchor.role='user'
            WHERE reply.id=? AND reply.thread_id=? AND reply.role='assistant'
              AND reply.rowid > anchor.rowid AND reply.created_at=?
              AND (? IS NULL OR anchor.text=?)""",
            (row["user_message_id"], row["assistant_message_id"], row["thread_id"],
             row["updated_at"], expected_text, expected_text)).fetchone()
        # Match the model boundary's reply budget even for a DB row inserted
        # by a different trusted desktop path.
        if result is None or type(result["text"]) is not str:
            return None
        reply = field(result["text"], 16000)
        return reply if len(reply.encode("utf-8")) <= 32768 else None

    def _enrolled_turn_projection(self, db, thread, operation, binding, prompt, *, reply=False, egress=False):
        """Reuse one exact original-turn projection inside a verified attached app reservation.

        This does not take locks or authorize a route. The caller holds the
        compound enrollment/session/scope/app transaction and passes only
        its own current operation, not a browser-supplied lookup selector.
        """
        if not self._valid_mobile_reply_scope(thread, operation, binding):
            return None
        cur = db.cursor()
        cur.row_factory = sqlite3.Row
        view = (cur, "app")
        try:
            row = self._bound_mobile_turn(thread, operation, binding, _view=view)
            anchor = cur.execute("""SELECT text FROM app.assistant_messages
                WHERE id=? AND thread_id=? AND role='user'""", (row["user_message_id"], thread)).fetchone()
            if anchor is None or anchor["text"] != prompt:
                return None
            now = utc()
            ack = self._mobile_turn_ack(row, now, _view=view)
            if egress:
                return ack["state"] == "running" and row["attempts"] == 1
            text = (self._completed_mobile_reply_locked(row, now, expected_text=prompt, _view=view)
                    if reply and row["attempts"] == 1 else None)
            return ack["state"], text
        except (ValueError, TypeError, sqlite3.Error):
            return None
        finally:
            cur.close()

    def read_completed_mobile_model_reply(self, thread_id, operation_id, attempt_id,
                                          *, origin_binding, now=None):
        """Trusted only: read one exact completed reply, never a whole turn view.

        Keep a freshly revalidated mobile consent context open across this
        short read (mobile DB -> assistant DB); neither the stored binding nor
        the current attempt ID is a bearer credential. The attempt ID is kept
        inside the local coordinator/receipt resolver, never on the wire.
        This does not authorize network writes: don't hold DB locks during I/O.
        """
        if (not self._valid_mobile_reply_scope(thread_id, operation_id, origin_binding)
                or type(attempt_id) is not str or PROPOSAL_ID.fullmatch(attempt_id) is None):
            return None
        try:
            with self._tx():
                row = self._bound_mobile_turn(thread_id, operation_id, origin_binding)
                if type(row["attempt_id"]) is not str or not compare_digest(row["attempt_id"], attempt_id):
                    return None
                return self._completed_mobile_reply_locked(row, utc(now))
        except (ValueError, TypeError, sqlite3.Error):
            return None

    def read_completed_mobile_model_reply_for_count(self, thread_id, operation_id, *,
                                                    expected_attempts, expected_text,
                                                    origin_binding, now=None):
        """Resolve a displayed count to the exact current persisted attempt.

        Trusted caller only, under live consent. Count is a concurrency
        fence, not an identity or a credential: the original operation,
        thread, origin binding and exact prompt must match in one snapshot.
        The supported lifecycle retains the operation ID after expiry and
        increments count on every claim. Retention must never recycle IDs.
        No internal attempt ID, history or operation metadata is returned.
        """
        if (not self._valid_mobile_reply_scope(thread_id, operation_id, origin_binding)
                or type(expected_attempts) is not int or not 1 <= expected_attempts <= MAX_TURN_ATTEMPTS
                or type(expected_text) is not str):
            return None
        try:
            field(expected_text, 8000)
            with self._tx():
                row = self._bound_mobile_turn(thread_id, operation_id, origin_binding)
                attempt = row["attempt_id"]
                if (row["attempts"] != expected_attempts or type(attempt) is not str
                        or PROPOSAL_ID.fullmatch(attempt) is None):
                    return None
                return self._completed_mobile_reply_locked(row, utc(now), expected_text=expected_text)
        except (ValueError, TypeError, sqlite3.Error):
            return None

    def _turn_attempt(self, thread_id, operation_id, attempt_id, moment, *, _legacy_desktop=False):
        if not isinstance(attempt_id, str) or not PROPOSAL_ID.fullmatch(attempt_id):
            raise ValueError("unknown or superseded turn attempt")
        row = self._turn_row(thread_id, operation_id, _legacy_desktop=_legacy_desktop)
        if (row["attempt_id"] != attempt_id or self._mobile_turn_binding(row["id"]) is not None
                or self._is_native_turn(row["id"])):
            raise ValueError("unknown or superseded turn attempt")
        return self._turn_supersede(row, moment)

    def complete_turn(self, thread_id, operation_id, attempt_id, reply, *, now=None, _note_guard=None):
        """Append and receipt one real validated local reply (legacy local behavior)."""
        return self._complete_turn(thread_id, operation_id, attempt_id, reply,
                                   now=now, require_live_lease=False, _note_guard=_note_guard)

    def complete_turn_fenced(self, thread_id, operation_id, attempt_id, reply, *, now=None,
                             _legacy_desktop=False, _note_guard=None):
        """Opt-in completion for a worker: publish only while this attempt is live.

        Callers must not fall back to legacy completion after a lost lease.
        This store check does not substitute for a channel's authorization.
        An already committed reply stays idempotent for its original attempt.
        """
        return self._complete_turn(thread_id, operation_id, attempt_id, reply,
                                   now=now, require_live_lease=True, _legacy_desktop=_legacy_desktop,
                                   _note_guard=_note_guard)

    def _complete_turn(self, thread_id, operation_id, attempt_id, reply, *, now, require_live_lease,
                       _legacy_desktop=False, _note_guard=None):
        reply = field(reply, 16000)
        with self._tx(True):
            moment = utc(now)
            row = self._turn_attempt(thread_id, operation_id, attempt_id, moment,
                                     _legacy_desktop=_legacy_desktop)
            reply = self._reply_with_current_notes(reply, _note_guard)
            return self._turn_view(self._commit_turn_attempt(row, reply, moment,
                                                              require_live_lease=require_live_lease),
                                   moment)

    def _commit_turn_attempt(self, row, reply, moment, *, require_live_lease):
        if row["state"] in ("complete", "superseded"):
            return row
        if row["state"] != "running":
            raise ValueError("turn attempt already closed without a reply")
        if row["expires_at"] <= moment or (require_live_lease and row["lease_until"] <= moment):
            return self._update_closed_turn(row, "unknown", moment)
        message = self._insert("messages", id=new_id(), thread_id=row["thread_id"],
                               role="assistant", text=reply, created_at=moment)
        self._db.execute("""
            UPDATE assistant_turn_operations SET state='complete',lease_until=NULL,
                updated_at=?,assistant_message_id=? WHERE id=?
        """, (moment, message["id"], row["id"]))
        return {**row, "state": "complete", "lease_until": None,
                "updated_at": moment, "assistant_message_id": message["id"]}

    def _update_closed_turn(self, row, state, moment):
        self._db.execute("""
            UPDATE assistant_turn_operations SET state=?,lease_until=NULL,updated_at=? WHERE id=?
        """, (state, moment, row["id"]))
        return {**row, "state": state, "lease_until": None, "updated_at": moment}

    def _close_turn_attempt(self, row, state, moment):
        return self._turn_view(self._update_closed_turn(row, state, moment), moment)

    def fail_turn(self, thread_id, operation_id, attempt_id, *, unknown=False, now=None,
                  _legacy_desktop=False):
        """Close an attempt without appending a synthetic assistant reply/error."""
        if type(unknown) is not bool:
            raise ValueError("unknown must be boolean")
        with self._tx(True):
            moment = utc(now)
            row = self._turn_attempt(thread_id, operation_id, attempt_id, moment,
                                     _legacy_desktop=_legacy_desktop)
            if row["state"] != "running":
                return self._turn_view(row, moment)
            return self._close_turn_attempt(row, "unknown" if unknown else "failed", moment)

    def _proposal_source(self, thread_id, message_id):
        self._one("threads", thread_id)
        source = self._db.execute("""
            SELECT id, text, created_at FROM assistant_messages
            WHERE thread_id=? AND id=? AND role='user'
        """, (thread_id, field(message_id, 128))).fetchone()
        if source is None:
            raise ValueError("unknown user message in this conversation")
        return source

    @staticmethod
    def _proposal_view(row, moment):
        kind = row["kind"]
        payload = {"text": row["text"]}
        if kind == "followup":
            payload["next_step"] = row["next_step"]
        if row["due_at"] is not None:
            payload["due_at"] = row["due_at"]
        state = row["state"]
        if state == "pending" and row["expires_at"] <= moment:
            state = "expired"
        receipt = None
        if row["receipt_id"] is not None:
            confirmed = row["state"] == "confirmed"
            receipt = {"id": row["receipt_id"], "state": row["state"],
                       "decided_at": row["decided_at"],
                       "target_kind": kind if confirmed else None,
                       "target_id": ((row["target_followup_id"] if kind == "followup"
                                      else row["target_reminder_id"]) if confirmed else None),
                       "reminder_id": row["target_reminder_id"]}
        return {**{key: row[key] for key in (
                    "id", "thread_id", "message_id", "created_at", "expires_at", "preview_local_time")},
                "kind": kind, "payload": payload, "state": state, "receipt": receipt}

    def create_proposal(self, thread_id, message_id, *, tz, now=None):
        """Parse one persisted local user message; this does not create work.

        The timezone is trusted server configuration, and the optional clock
        is for local callers/tests. The incoming API must not accept these
        values or a prebuilt parser result from the client.
        """
        with self._tx(True):
            moment = utc(now)
            source = self._proposal_source(thread_id, message_id)
            previous = self._db.execute("""
                SELECT * FROM assistant_local_proposals WHERE message_id=? AND thread_id=?
            """, (message_id, thread_id)).fetchone()
            if previous is not None:
                return {"status": "proposal", "proposal": self._proposal_view(previous, moment)}
            return self._create_proposal_from_source(thread_id, source, tz=tz, moment=moment)

    def append_proposal(self, thread_id, text, *, tz, now=None):
        """Admit a new ordinary chat proposal and its user anchor together.

        Reparse the actual text at the source timestamp inside the write
        transaction. If the preflight has become invalid, or publication of
        either row fails, do not leave a message which has no proposal.
        Previously persisted sources use create_proposal() separately.
        """
        text = field(text, 32768)
        with self._tx(True):
            self._one("threads", thread_id)
            moment = utc(now)
            source = {"id": new_id(), "text": text, "created_at": moment}
            return self._create_proposal_from_source(thread_id, source, tz=tz, moment=moment,
                                                     append_source=True)

    def _create_proposal_from_source(self, thread_id, source, *, tz, moment, append_source=False):
        # Both entry points own the same write transaction and validate its
        # exact conversation. No parser result is accepted from the caller.
        from assistant_proposal import REASONS, propose

        source_at = datetime.fromisoformat(source["created_at"])
        if utc(source_at) > moment:
            raise ValueError("source message timestamp is not yet valid")
        freshness = utc(source_at + PROPOSAL_TTL)
        if freshness <= moment:
            return {"status": "abstain", "reason": "source_expired"}
        try:
            parsed = propose(source["text"], now=source_at, tz=tz)
        except ZoneInfoNotFoundError:
            raise ValueError("proposal timezone is unavailable") from None
        if parsed["status"] != "proposal":
            return parsed

        # Strict structural gate even though the parser is trusted local
        # code; new parser action types must be added here deliberately.
        kind = parsed["kind"]
        payload = parsed["payload"]
        if kind not in ("reminder", "followup") or parsed.get("requires_confirmation") is not True:
            raise ValueError("unsupported local proposal kind")
        keys = {"text", "due_at"} if kind == "reminder" else {"text", "next_step"}
        if kind == "followup" and "due_at" in payload:
            keys.add("due_at")
        if set(payload) != keys:
            raise ValueError("unexpected local proposal payload")
        text = field(payload["text"], 8192 if kind == "reminder" else 160)
        next_step = field(payload["next_step"], 2048) if kind == "followup" else None
        due, preview = None, None
        if "due_at" in payload:
            due = utc(field(payload["due_at"], 128))
            preview = field(parsed.get("preview_local_time"), 128)
            if utc(preview) != due:
                raise ValueError("preview does not match exact reminder time")
            if due <= moment:
                return {"status": "clarify", "kind": kind, "reason": "future_time_required",
                        "message": REASONS["future_time_required"]}
        elif "preview_local_time" in parsed:
            raise ValueError("untimed follow-up cannot have a time preview")
        if append_source:
            # Only a fully validated pending proposal may append this fresh
            # anchor. Any failure inserting the proposal rolls it back too.
            self._insert("messages", id=source["id"], thread_id=thread_id, role="user",
                         text=source["text"], created_at=source["created_at"])
        row = self._insert("local_proposals", id=token_urlsafe(32), thread_id=thread_id,
            message_id=source["id"], kind=kind, text=text, next_step=next_step, due_at=due,
            preview_local_time=preview, created_at=moment,
            expires_at=min(freshness, due) if due is not None else freshness,
            state="pending", receipt_id=None, decided_at=None,
            target_reminder_id=None, target_followup_id=None)
        return {"status": "proposal", "proposal": self._proposal_view(row, moment)}

    def proposals(self, thread_id, *, now=None):
        """Most recent proposals in precisely this thread; listing never executes."""
        with self._tx():
            self._one("threads", thread_id)
            moment = utc(now)
            return [self._proposal_view(row, moment) for row in self._rows("""
                SELECT * FROM assistant_local_proposals WHERE thread_id=?
                ORDER BY rowid DESC LIMIT 50
            """, (thread_id,))]

    def proposal(self, thread_id, proposal_id, *, now=None):
        """Reconcile one known proposal in its original thread without listing or deciding."""
        if not isinstance(proposal_id, str) or not PROPOSAL_ID.fullmatch(proposal_id):
            raise ValueError("expected the complete proposal ID")
        with self._tx():
            row = self._db.execute("""
                SELECT * FROM assistant_local_proposals WHERE id=? AND thread_id=?
            """, (proposal_id, thread_id)).fetchone()
            if row is None:
                raise ValueError("unknown proposal in this conversation")
            return self._proposal_view(row, utc(now))

    def decide_proposal(self, thread_id, proposal_id, approve, *, now=None):
        """The independent operator action; execute only the stored exact local effect."""
        if type(approve) is not bool:
            raise ValueError("approve must be boolean")
        if not isinstance(proposal_id, str) or not PROPOSAL_ID.fullmatch(proposal_id):
            raise ValueError("expected the complete proposal ID")
        with self._tx(True):
            moment = utc(now)
            self._one("threads", thread_id)
            row = self._db.execute("""
                SELECT * FROM assistant_local_proposals WHERE id=? AND thread_id=?
            """, (proposal_id, thread_id)).fetchone()
            if row is None:
                raise ValueError("unknown proposal in this conversation")
            if row["state"] != "pending":
                if row["state"] != "expired" and (row["state"] == "confirmed") != approve:
                    raise ValueError("proposal already decided")
                return self._proposal_view(row, moment)

            state = ("expired" if row["expires_at"] <= moment
                     else "confirmed" if approve else "rejected")
            reminder_id, followup_id = None, None
            if state == "confirmed":
                if row["kind"] == "reminder":
                    reminder_id = self._insert("reminders", id=new_id(), text=row["text"],
                        created_at=moment, due_at=row["due_at"], state="scheduled")["id"]
                else:
                    followup = self._insert_followup(row["text"], row["next_step"], row["due_at"], moment)
                    followup_id, reminder_id = followup["id"], followup["reminder_id"]

            receipt_id = token_urlsafe(32)
            self._db.execute("""
                UPDATE assistant_local_proposals
                SET state=?,receipt_id=?,decided_at=?,target_reminder_id=?,target_followup_id=?
                WHERE id=? AND thread_id=?
            """, (state, receipt_id, moment, reminder_id, followup_id, proposal_id, thread_id))
            return self._proposal_view({**dict(row), "state": state, "receipt_id": receipt_id,
                "decided_at": moment, "target_reminder_id": reminder_id,
                "target_followup_id": followup_id}, moment)

    def save_memory(self, text):
        with self._tx(True):
            return self._insert("memory", id=new_id(), text=field(text, 8192), created_at=utc())

    def _insert_manual_memory_once(self, text, *, ident):
        # Only the service's one-shot epoch admission calls this. Never accept
        # a caller-selected memory primary key on the ordinary save route.
        if type(ident) is not str or not re.fullmatch(r"[0-9a-f]{32}", ident):
            raise ValueError("记忆创建编号无效")
        text = field(text, 8192).strip()
        with self._tx(True):
            if self._db.execute("SELECT 1 FROM assistant_memory WHERE id=?", (ident,)).fetchone():
                raise ValueError("这份记忆的编号已使用，未再次保存。")
            return self._insert("memory", id=ident, text=text, created_at=utc())

    def memory_receipt(self, ident):
        """Read an exact current row, not a historical creation receipt."""
        if type(ident) is not str or not re.fullmatch(r"[0-9a-f]{32}", ident):
            raise ValueError("需要完整的记忆编号")
        with self._tx():
            row = self._one("memory", ident)
            if (row["id"] != ident or not isinstance(row["created_at"], str)
                    or utc(row["created_at"]) != row["created_at"]):
                raise ValueError("记忆回执格式不匹配")
            field(row["text"], 8192)
            return row

    def memory(self):
        with self._tx():
            return self._rows("SELECT * FROM assistant_memory ORDER BY rowid DESC")

    def _memory_for_write(self, id, if_match):
        # Always called under the same BEGIN IMMEDIATE as the write, even
        # when two desktop service processes share the same database.
        if if_match is _UNCONDITIONAL:
            return self._one("memory", id)
        if type(if_match) is not str or not re.fullmatch(r"[0-9a-f]{64}", if_match):
            raise ValueError("记忆内容校验无效，请刷新后重试。")
        row = self._db.execute("SELECT * FROM assistant_memory WHERE id=?",
                               (field(id, 128),)).fetchone()
        if row is None or not compare_digest(memory_match(id, row["text"]), if_match):
            raise ValueError(MEMORY_CHANGED)
        return dict(row)

    def edit_memory(self, id, text, *, if_match=_UNCONDITIONAL):
        text = field(text, 8192)
        with self._tx(True):
            current = self._memory_for_write(id, if_match)
            self._db.execute("UPDATE assistant_memory SET text=? WHERE id=?", (text, id))
            return {**current, "text": text}

    def delete_memory(self, id, *, if_match=_UNCONDITIONAL):
        with self._tx(True):
            if if_match is not _UNCONDITIONAL:
                self._memory_for_write(id, if_match)
            return self._db.execute("DELETE FROM assistant_memory WHERE id=?",
                                    (field(id, 128),)).rowcount == 1

    @staticmethod
    def _reminder_request_id(value):
        if type(value) is not str or not re.fullmatch(r"[0-9a-f]{32}", value):
            raise ValueError("需要完整的提醒请求编号")
        return value

    def _reminder_receipt_locked(self, ident, *, missing_ok=False):
        row = self._db.execute("""SELECT r.*,c.cancelled_at
            FROM assistant_reminders r LEFT JOIN assistant_reminder_cancellations c
            ON c.reminder_id=r.id WHERE r.id=?""", (ident,)).fetchone()
        if row is None:
            if missing_ok:
                return None
            raise ValueError("找不到原提醒记录")
        row = dict(row)
        cancelled = row["cancelled_at"]
        if (row["id"] != ident or row["state"] not in ("scheduled", "fired")
                or any(not isinstance(row[k], str) or utc(row[k]) != row[k]
                       for k in ("created_at", "due_at"))
                or (cancelled is not None and (row["state"] != "scheduled"
                    or not isinstance(cancelled, str) or utc(cancelled) != cancelled))):
            raise ValueError("提醒回执格式不匹配")
        field(row["text"], 8192)
        if cancelled is not None:
            row["state"] = "cancelled"
        return row

    def schedule(self, text, due_at, *, request_id=_NEW_REMINDER_ID):
        if not isinstance(due_at, str):
            raise ValueError("due_at must be an ISO-8601 timestamp with timezone")
        if request_id is _NEW_REMINDER_ID:
            # Compatibility: older callers deliberately create independent plans.
            with self._tx(True):
                return self._insert("reminders", id=new_id(), text=field(text, 8192), created_at=utc(),
                                    due_at=utc(due_at), state="scheduled")
        ident = self._reminder_request_id(request_id)
        text, due = field(text, 8192).strip(), utc(due_at)
        with self._tx(True):
            row = self._reminder_receipt_locked(ident, missing_ok=True)
            if row is not None:
                if (row["text"], row["due_at"]) != (text, due):
                    raise ValueError("提醒请求编号已用于其他内容或时间，未新增提醒。")
                return row
            self._insert("reminders", id=ident, text=text, created_at=utc(), due_at=due, state="scheduled")
            return self._reminder_receipt_locked(ident)

    def reminder_receipt(self, request_id):
        """Read only the exact existing plan; never tick, create, or cancel."""
        ident = self._reminder_request_id(request_id)
        with self._tx():
            return self._reminder_receipt_locked(ident)

    def _reminders_locked(self):
        return self._rows("""SELECT r.id,r.text,r.created_at,r.due_at,
                CASE WHEN c.reminder_id IS NULL THEN r.state ELSE 'cancelled' END AS state,
                c.cancelled_at FROM assistant_reminders r
                LEFT JOIN assistant_reminder_cancellations c ON c.reminder_id=r.id
                ORDER BY r.due_at,r.rowid""")

    def reminders(self):
        with self._tx():
            return self._reminders_locked()

    def cancel_reminder(self, id):
        with self._tx(True):
            current = self._one("reminders", id)
            if current["state"] != "scheduled":
                raise ValueError("提醒已触发，请在通知中标记已读")
            self._db.execute("""INSERT OR IGNORE INTO assistant_reminder_cancellations
                (reminder_id,cancelled_at) VALUES (?,?)""", (id, utc()))
            return {**current, "state": "cancelled"}

    def _recurring_exists(self):
        rows = self._db.execute("""SELECT type,sql FROM main.sqlite_schema
            WHERE name='assistant_recurring_rules' OR tbl_name='assistant_recurring_rules'
            LIMIT 2""").fetchall()
        if not rows:
            return False
        if len(rows) != 1 or tuple(rows[0]) != ("table", RECURRENCE_DDL):
            raise ValueError("周期规则资料格式不匹配")
        return True

    @staticmethod
    def _rule_spec(text, zone, minute, weekday):
        if (type(text) is not str or not text.strip() or len(text) > 160
                or not text.isprintable()
                or type(zone) is not str or len(zone) > 64
                or type(minute) is not str or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", minute)
                or (weekday is not None and (type(weekday) is not int or not 0 <= weekday <= 6))):
            raise ValueError("请填写单行提醒、时区、24 小时时刻，以及有效的星期")
        if zone == "UTC":
            tz = timezone.utc
        elif zone.startswith(("UTC+", "UTC-")):
            fixed = re.fullmatch(r"UTC([+-])([0-9]{2}):([0-9]{2})", zone)
            if not fixed:
                raise ValueError("固定偏移请按 UTC+08:00 或 UTC-03:30 的格式填写")
            sign, hours, minutes = fixed.groups()
            total = int(hours) * 60 + int(minutes)
            if int(minutes) >= 60 or total > 14 * 60 or (sign == "-" and total == 0):
                raise ValueError("固定偏移最大为正负 14:00；零时区请用 UTC 或 UTC+00:00")
            tz = timezone(timedelta(minutes=total if sign == "+" else -total))
        elif re.fullmatch(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*", zone):
            try:
                tz = ZoneInfo(zone)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError("本机不可用的地区时区；不会猜测。也可明确指定固定偏移，例如 UTC+08:00（不随夏令时变化）") from None
        else:
            raise ValueError("请填写地区时区、UTC 或明确的固定偏移，例如 UTC+08:00")
        return (text.strip(), zone, minute, weekday), tz

    @staticmethod
    def _rule_signature(row):
        return tuple(row[k] for k in ("text", "zone", "minute", "weekday", "revision"))

    def _rule_wire(self, row):
        grant = self._recurring_active.get(row["id"])
        return {**dict(row), "active": grant is not None and grant[0] == self._rule_signature(row)}

    def _recurring_status_locked(self):
        """Bounded presentation-only counts from the current store and grants."""
        try:
            rows = (self._db.execute("SELECT * FROM main.assistant_recurring_rules LIMIT 129").fetchall()
                    if self._recurring_exists() else ())
            if len(rows) > 128:
                return None
            active = 0
            for row in rows:
                # A damaged template must not be advertised as a valid plan;
                # never repair it, recreate a grant, or guess a time zone.
                if (type(row["id"]) is not str or not re.fullmatch(r"[0-9a-f]{32}", row["id"])
                        or type(row["revision"]) is not int or not 1 <= row["revision"] < 2**53
                        or (row["last_day"] is not None and (type(row["last_day"]) is not str
                            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row["last_day"])
                            or datetime.fromisoformat(row["last_day"]).date().isoformat() != row["last_day"]))):
                    return None
                spec = tuple(row[k] for k in ("text", "zone", "minute", "weekday"))
                checked, _ = self._rule_spec(*spec)
                if checked != spec:
                    return None
                active += self._rule_wire(row)["active"]
            return {"active": active, "inactive": len(rows) - active}
        except (ValueError, TypeError, OverflowError, sqlite3.Error):
            # The unrelated one-time reminder and follow-up overview remains
            # usable even if the recurring-rule catalog is unavailable.
            return None

    def recurring_rules(self):
        # No implicit activation, schema creation, scan or reminder firing.
        with self._tx():
            rows = (self._db.execute("SELECT * FROM main.assistant_recurring_rules ORDER BY id LIMIT 129")
                    if self._recurring_exists() else ())
            rules = [self._rule_wire(row) for row in rows]
            if len(rules) > 128:
                raise ValueError("周期规则数超出当前上限")
            return {"epoch": self._recurring_epoch, "rules": rules}

    def recurring_change(self, payload, *, at=None):
        # The outer lock spans the COMMIT and in-memory grant publication.
        # Thus a failed COMMIT cannot enable a rule; concurrent stop/tick
        # linearize on the same owner lock. No grant comes from a copied DB.
        if not isinstance(payload, dict) or payload.get("epoch") != self._recurring_epoch:
            raise ValueError("本次服务已改变，请重新打开规则列表")
        ident = self._reminder_request_id(payload.get("id"))
        op = payload.get("op")
        if op == "create" and set(payload) == {"op","id","epoch","text","minute","zone","weekday"}:
            spec, tz = self._rule_spec(*(payload[k] for k in ("text","zone","minute","weekday")))
        elif (op not in ("start", "stop", "delete") or set(payload) != {"op","id","epoch","revision"}
              or type(payload["revision"]) is not int or not 1 <= payload["revision"] < 2**53):
            raise ValueError("无效的周期规则操作")
        with self._lock:
            since = utc(at)
            grant = None
            with self._tx(True):
                if not self._recurring_exists():
                    if op != "create":
                        raise ValueError("未找到周期规则")
                    self._db.execute(RECURRENCE_DDL)
                query = "SELECT * FROM main.assistant_recurring_rules WHERE id=?"
                row = self._db.execute(query, (ident,)).fetchone()
                if op == "create":
                    if ident in self._recurring_deleted:
                        raise ValueError("已删除的规则不能通过旧请求重建")
                    if row is not None:
                        if self._rule_signature(row)[:4] != spec:
                            raise ValueError("请求编号已经用于其他规则")
                        # An identical delayed creation never re-enables a stopped rule.
                        return {"epoch": self._recurring_epoch, "rule": self._rule_wire(row)}
                    if self._db.execute("SELECT count(*) FROM main.assistant_recurring_rules").fetchone()[0] >= 128:
                        raise ValueError("本工作区已达 128 条周期规则上限")
                    self._db.execute("""INSERT INTO main.assistant_recurring_rules
                        (id,text,zone,minute,weekday,revision,last_day) VALUES (?,?,?,?,?,1,NULL)""",
                                     (ident, *spec))
                    grant = (spec + (1,), since, tz)
                else:
                    if row is None or row["revision"] != payload["revision"]:
                        raise ValueError("规则已变更，请重新核对")
                    if op == "delete":
                        if self._rule_wire(row)["active"]:
                            raise ValueError("请先停用，再单独确认删除")
                        if len(self._recurring_deleted) >= 4096:
                            raise ValueError("本次服务的删除回执已满，请重启后重新确认")
                        self._db.execute("DELETE FROM main.assistant_recurring_rules WHERE id=?", (ident,))
                    elif ((op == "start" and self._rule_wire(row)["active"])
                          or (op == "stop" and ident not in self._recurring_active)):
                        return {"epoch": self._recurring_epoch, "rule": self._rule_wire(row)}
                    if op == "start":
                        spec, tz = self._rule_spec(*(row[k] for k in ("text","zone","minute","weekday")))
                        grant = (spec + (row["revision"] + 1,), since, tz)
                    if op != "delete":
                        self._db.execute("UPDATE main.assistant_recurring_rules SET revision=revision+1 WHERE id=?", (ident,))
                row = self._db.execute(query, (ident,)).fetchone()
            if op == "delete":
                self._recurring_active.pop(ident, None)
                self._recurring_deleted.add(ident)
                return {"epoch": self._recurring_epoch, "deleted": ident}
            if grant is None:
                self._recurring_active.pop(ident, None)
            else:
                self._recurring_active[ident] = grant
            return {"epoch": self._recurring_epoch, "rule": self._rule_wire(row)}

    def _recurring_due(self, moment):
        if not self._recurring_active:
            return
        try:
            if not self._recurring_exists():
                self._recurring_active.clear()
                return
        except ValueError:
            # Quarantine a changed rule catalog, without killing or starving
            # the unrelated scheduler for ordinary one-time reminders.
            self._recurring_active.clear()
            return
        now = datetime.fromisoformat(moment)
        # Bounded, per-service grants only. Offline/sleep advances at most
        # the latest valid occurrence; nonexistent local times are skipped,
        # a repeated time uses its first instant. No stopped-period catch-up.
        for row in self._db.execute("SELECT * FROM main.assistant_recurring_rules LIMIT 129"):
            grant = self._recurring_active.get(row["id"])
            if not grant:
                continue
            watermark = row["last_day"]
            if (grant[0] != self._rule_signature(row)
                    or (watermark is not None and (type(watermark) is not str
                        or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", watermark)))):
                self._recurring_active.pop(row["id"], None)
                continue
            _, since, tz = grant
            today = now.astimezone(tz).date()
            for back in range(15):
                if back >= today.toordinal():
                    break
                day = today - timedelta(days=back)
                key = day.isoformat()
                if row["last_day"] is not None and key <= row["last_day"]:
                    break
                if row["weekday"] is not None and day.weekday() != row["weekday"]:
                    continue
                local = datetime.fromisoformat(key + "T" + row["minute"])
                due = local.replace(tzinfo=tz, fold=0).astimezone(timezone.utc)
                if due.astimezone(tz).replace(tzinfo=None) != local:
                    continue
                when = utc(due)
                if when < since:
                    break
                if when <= moment:
                    yield row, key, when
                    break

    def tick(self, now=None):
        moment = utc(now)
        pending = """FROM assistant_reminders
            WHERE state='scheduled' AND due_at<=? AND NOT EXISTS (
                SELECT 1 FROM assistant_reminder_cancellations c
                WHERE c.reminder_id=assistant_reminders.id)"""
        # An idle tick must not reserve the workspace's write lock. Close
        # this read before acquiring a writer, then recheck eligibility so
        # another scheduler or a cancellation can win in the gap.
        with self._tx():
            if (self._db.execute("SELECT 1 " + pending + " LIMIT 1", (moment,)).fetchone() is None
                    and next(self._recurring_due(moment), None) is None):
                return []
        with self._tx(True):
            for row, day, when in list(self._recurring_due(moment)):
                self._insert("reminders", id=new_id(), text=row["text"], created_at=moment,
                             due_at=when, state="scheduled")
                self._db.execute("UPDATE main.assistant_recurring_rules SET last_day=? WHERE id=?", (day, row["id"]))
            due = self._rows("SELECT * " + pending + " ORDER BY due_at,rowid", (moment,))
            alerts = []
            for record in due:
                alerts.append(self._insert("alerts", id=new_id(), reminder_id=record["id"],
                                           text=record["text"], due_at=record["due_at"],
                                           created_at=moment, state="unread"))
                self._db.execute("UPDATE assistant_reminders SET state='fired' WHERE id=?",
                                 (record["id"],))
            return alerts

    def _unread_reminders(self, thread_id=None):
        # target_reminder_id and message_id are UNIQUE; use the confirmed
        # binding, not the last 50 proposals, title, text or due time alone.
        # A missing or moved source leaves only the original workspace alert.
        rows = self._rows("""
            SELECT a.*,m.thread_id,m.id AS message_id
            FROM assistant_alerts a
            LEFT JOIN assistant_local_proposals p
              ON p.target_reminder_id=a.reminder_id AND p.state='confirmed'
              AND p.receipt_id IS NOT NULL AND p.due_at=a.due_at
            LEFT JOIN assistant_messages m
              ON m.id=p.message_id AND m.role='user' AND m.thread_id=p.thread_id
              AND EXISTS (SELECT 1 FROM assistant_threads t WHERE t.id=m.thread_id)
            WHERE a.state='unread' AND (? IS NULL OR m.thread_id=?)
            ORDER BY a.rowid DESC
        """, (thread_id, thread_id))
        for row in rows:
            if row["thread_id"] is None:
                del row["thread_id"], row["message_id"]
        return rows

    def thread_alerts(self, thread_id):
        """Local owner only. Read existing reminder notices without triggering work."""
        with self._tx():
            self._one("threads", thread_id)
            return self._unread_reminders(thread_id)

    def _alerts_locked(self):
        reminders = self._unread_reminders()
        tasks = self._rows("SELECT * FROM assistant_task_alerts WHERE state='unread' ORDER BY rowid DESC")
        return sorted(reminders + tasks, key=lambda row: row["created_at"], reverse=True)

    def alerts(self):
        """Return visible alerts; dismissed alerts remain durable but are excluded."""
        with self._tx():
            return self._alerts_locked()

    def notification_snapshot(self, *, include_recurring_status=False):
        """One read-only view of local notices and their plan/source rows.

        A concurrent due tick or follow-up completion can advance these rows
        together. Independent overview transactions would mix their earlier
        unread notices with later fired/completed source state. Do not tick,
        dismiss, replay or reserve a writer in this read.
        """
        with self._tx():
            snapshot = {"alerts": self._alerts_locked(), "reminders": self._reminders_locked(),
                        "followups": self._followups_locked()}
            if include_recurring_status:
                snapshot["recurring_status"] = self._recurring_status_locked()
            return snapshot

    def dismiss(self, id):
        id = field(id, 128)
        with self._tx(True):
            # IDs for task notifications have a reserved namespace. Both kinds
            # are dismissed durably, without modifying their underlying work.
            if id.startswith("task:"):
                return self._db.execute("""UPDATE assistant_task_alerts SET state='dismissed'
                    WHERE id=? AND state='unread'""", (id,)).rowcount == 1
            return self._db.execute("""UPDATE assistant_alerts SET state='dismissed'
                WHERE id=? AND state='unread'""", (id,)).rowcount == 1

    def _followups_locked(self):
        return self._rows("""SELECT * FROM assistant_followups
                ORDER BY CASE WHEN state='open' THEN 0 ELSE 1 END, rowid DESC""")

    def followups(self):
        with self._tx():
            return self._followups_locked()

    @staticmethod
    def _followup_request_id(value):
        if type(value) is not str or not re.fullmatch(r"[0-9a-f]{32}", value):
            raise ValueError("需要完整的跟进请求编号")
        return value

    def _followup_receipt_locked(self, ident, *, missing_ok=False):
        row = self._db.execute("SELECT * FROM assistant_followups WHERE id=?", (ident,)).fetchone()
        if row is None:
            if missing_ok:
                return None
            raise ValueError("找不到原跟进记录")
        row = dict(row)
        due, rid, completed = row["due_at"], row["reminder_id"], row["completed_at"]
        field(row["text"], 160)
        field(row["next_step"], 2048)
        def canonical(stamp):
            return isinstance(stamp, str) and utc(stamp) == stamp
        if (row["id"] != ident or not canonical(row["created_at"])
                or row["state"] not in ("open", "done")
                or (not canonical(completed) if row["state"] == "done" else completed is not None)
                or (due is None) != (rid is None)
                or (due is not None and not canonical(due))):
            raise ValueError("跟进回执格式不匹配")
        reminder = None
        if rid is not None:
            self._reminder_request_id(rid)
            reminder = self._reminder_receipt_locked(rid)
            if ((reminder["text"], reminder["due_at"], reminder["created_at"]) !=
                    (f"跟进：{row['text']} · {row['next_step']}", due, row["created_at"])
                    or (row["state"] == "done" and reminder["state"] == "scheduled")):
                raise ValueError("跟进关联提醒不匹配")
            if (row["state"] == "done" and self._db.execute(
                    "SELECT 1 FROM assistant_alerts WHERE reminder_id=? AND state='unread'", (rid,)
                    ).fetchone() is not None):
                raise ValueError("跟进关联通知状态不匹配")
        return {"followup": row, "reminder": reminder}

    def followup_receipt(self, request_id):
        """Read one exact existing followup and its linked plan without ticking."""
        ident = self._followup_request_id(request_id)
        with self._tx():
            return self._followup_receipt_locked(ident)

    def new_followup(self, text, next_step, due_at=None, *, request_id=_NEW_FOLLOWUP_ID):
        text = field(text, 160)
        next_step = field(next_step, 2048)
        if due_at is not None and not isinstance(due_at, str):
            raise ValueError("提醒时间必须包含时区")
        due = utc(due_at) if due_at is not None else None
        if request_id is _NEW_FOLLOWUP_ID:
            with self._tx(True):
                return self._insert_followup(text, next_step, due, utc())
        ident = self._followup_request_id(request_id)
        with self._tx(True):
            receipt = self._followup_receipt_locked(ident, missing_ok=True)
            if receipt is not None:
                row = receipt["followup"]
                if (row["text"], row["next_step"], row["due_at"]) != (text, next_step, due):
                    raise ValueError("跟进请求编号已用于其他内容或时间，未新增跟进。")
                return receipt
            self._insert_followup(text, next_step, due, utc(), ident=ident)
            return self._followup_receipt_locked(ident)

    def _insert_followup(self, text, next_step, due, created, *, ident=None):
        """Already inside the caller's write transaction."""
        reminder = None
        if due is not None:
            reminder = self._insert("reminders", id=new_id(),
                text=f"跟进：{text} · {next_step}", created_at=created,
                due_at=due, state="scheduled")["id"]
        return self._insert("followups", id=new_id() if ident is None else ident, text=text, created_at=created,
                            next_step=next_step, due_at=due, reminder_id=reminder,
                            state="open", completed_at=None)

    def complete_followup(self, id):
        with self._tx(True):
            current = self._one("followups", id)
            if current["state"] == "done":
                return current
            completed = utc()
            rid = current["reminder_id"]
            if rid is not None:
                reminder = self._one("reminders", rid)
                if reminder["state"] == "scheduled":
                    self._db.execute("""INSERT OR IGNORE INTO assistant_reminder_cancellations
                        (reminder_id,cancelled_at) VALUES (?,?)""", (rid, completed))
                else:
                    self._db.execute("""UPDATE assistant_alerts SET state='dismissed'
                        WHERE reminder_id=? AND state='unread'""", (rid,))
            self._db.execute("""UPDATE assistant_followups SET state='done',completed_at=?
                WHERE id=?""", (completed, id))
            return {**current, "state": "done", "completed_at": completed}

    @staticmethod
    def _checked_draft_receipt(ident, row):
        # Exact new receipt routes reject malformed stored timestamps/state;
        # the legacy list and decision methods are deliberately unchanged.
        stamp = row["created_at"]
        if (row["id"] != ident or row["state"] not in ("pending", "approved", "rejected")
                or not isinstance(stamp, str) or utc(stamp) != stamp):
            raise ValueError("草稿回执格式不匹配")
        field(row["text"], 65536)
        return dict(row)

    def draft(self, text, *, request_id=_NEW_DRAFT_ID):
        if request_id is _NEW_DRAFT_ID:
            # Existing trusted local callers can still create independent drafts.
            with self._tx(True):
                return self._insert("drafts", id=new_id(), text=field(text, 65536),
                                    created_at=utc(), state="pending")
        ident = _draft_request_id(request_id)
        text = field(text, 65536).strip()
        with self._tx(True):
            # Compare and insert inside one writer transaction, across service
            # instances as well as threads. The ID is the durable row identity;
            # replays never replace text, reset decisions or generate new IDs.
            row = self._db.execute("SELECT * FROM assistant_drafts WHERE id=?", (ident,)).fetchone()
            if row is not None:
                if row["text"] != text:
                    raise ValueError("草稿请求编号已用于其他内容，未创建草稿。")
                return self._checked_draft_receipt(ident, row)
            return self._insert("drafts", id=ident, text=text, created_at=utc(), state="pending")

    def draft_receipt(self, request_id, *, missing_ok=False):
        """Read an exact draft; only a genuine absent row can return None."""
        ident = _draft_request_id(request_id)
        with self._tx():
            row = self._db.execute("SELECT * FROM assistant_drafts WHERE id=?", (ident,)).fetchone()
            if row is None:
                if missing_ok:
                    return None
                raise ValueError("unknown record")
            return self._checked_draft_receipt(ident, row)

    def drafts(self):
        with self._tx():
            return self._rows("SELECT * FROM assistant_drafts ORDER BY rowid DESC")

    def decide(self, id, approve):
        if type(approve) is not bool:
            raise ValueError("approve must be boolean")
        state = "approved" if approve else "rejected"
        with self._tx(True):
            current = self._one("drafts", id)
            if current["state"] == state:
                return current
            if current["state"] != "pending":
                raise ValueError("draft already decided")
            self._db.execute("UPDATE assistant_drafts SET state=? WHERE id=?", (state, id))
            return {**current, "state": state}
