"""Single-user local assistant state. No network, providers or executable actions."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import RLock
from secrets import token_urlsafe
import re
import sqlite3
from uuid import uuid4
from zoneinfo import ZoneInfoNotFoundError


PROPOSAL_TTL = timedelta(minutes=15)
PROPOSAL_ID = re.compile(r"[A-Za-z0-9_-]{43}\Z")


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


def new_id():
    return uuid4().hex


class AssistantStore:
    """Thread-safe managed connection to a private, trusted local workspace."""
    def __init__(self, db_path):
        self._lock = RLock()
        self._db = sqlite3.connect(db_path, timeout=20, isolation_level=None,
                                   check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute(TASK_ALERT_SCHEMA)
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS assistant_threads(
              id TEXT PRIMARY KEY,title TEXT NOT NULL,created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS assistant_messages(
              id TEXT PRIMARY KEY,thread_id TEXT NOT NULL REFERENCES assistant_threads(id),
              role TEXT NOT NULL,text TEXT NOT NULL,created_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS thread_history ON assistant_messages(thread_id);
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
        """)

    def close(self):
        with self._lock:
            self._db.close()

    @contextmanager
    def _tx(self, write=False):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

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

    def history(self, thread_id):
        with self._tx():
            self._one("threads", thread_id)
            return self._rows("SELECT * FROM assistant_messages WHERE thread_id=? ORDER BY rowid",
                              (thread_id,))

    def append(self, thread_id, role, text):
        if role not in ("user", "assistant"):
            raise ValueError("role must be user or assistant")
        with self._tx(True):
            self._one("threads", thread_id)
            return self._insert("messages", id=new_id(), thread_id=thread_id, role=role,
                                text=field(text, 32768), created_at=utc())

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
        from assistant_proposal import REASONS, propose

        with self._tx(True):
            moment = utc(now)
            source = self._proposal_source(thread_id, message_id)
            previous = self._db.execute("""
                SELECT * FROM assistant_local_proposals WHERE message_id=? AND thread_id=?
            """, (message_id, thread_id)).fetchone()
            if previous is not None:
                return {"status": "proposal", "proposal": self._proposal_view(previous, moment)}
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
            row = self._insert("local_proposals", id=token_urlsafe(32), thread_id=thread_id,
                message_id=message_id, kind=kind, text=text, next_step=next_step, due_at=due,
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

    def memory(self):
        with self._tx():
            return self._rows("SELECT * FROM assistant_memory ORDER BY rowid DESC")

    def edit_memory(self, id, text):
        text = field(text, 8192)
        with self._tx(True):
            current = self._one("memory", id)
            self._db.execute("UPDATE assistant_memory SET text=? WHERE id=?", (text, id))
            return {**current, "text": text}

    def delete_memory(self, id):
        with self._tx(True):
            return self._db.execute("DELETE FROM assistant_memory WHERE id=?",
                                    (field(id, 128),)).rowcount == 1

    def schedule(self, text, due_at):
        if not isinstance(due_at, str):
            raise ValueError("due_at must be an ISO-8601 timestamp with timezone")
        with self._tx(True):
            return self._insert("reminders", id=new_id(), text=field(text, 8192), created_at=utc(),
                                due_at=utc(due_at), state="scheduled")

    def reminders(self):
        with self._tx():
            return self._rows("""SELECT r.id,r.text,r.created_at,r.due_at,
                CASE WHEN c.reminder_id IS NULL THEN r.state ELSE 'cancelled' END AS state,
                c.cancelled_at FROM assistant_reminders r
                LEFT JOIN assistant_reminder_cancellations c ON c.reminder_id=r.id
                ORDER BY r.due_at,r.rowid""")

    def cancel_reminder(self, id):
        with self._tx(True):
            current = self._one("reminders", id)
            if current["state"] != "scheduled":
                raise ValueError("提醒已触发，请在通知中标记已读")
            self._db.execute("""INSERT OR IGNORE INTO assistant_reminder_cancellations
                (reminder_id,cancelled_at) VALUES (?,?)""", (id, utc()))
            return {**current, "state": "cancelled"}

    def tick(self, now=None):
        moment = utc(now)
        with self._tx(True):
            due = self._rows("""SELECT * FROM assistant_reminders
                WHERE state='scheduled' AND due_at<=? AND NOT EXISTS (
                    SELECT 1 FROM assistant_reminder_cancellations c
                    WHERE c.reminder_id=assistant_reminders.id)
                ORDER BY due_at,rowid""", (moment,))
            alerts = []
            for record in due:
                alerts.append(self._insert("alerts", id=new_id(), reminder_id=record["id"],
                                           text=record["text"], due_at=record["due_at"],
                                           created_at=moment, state="unread"))
                self._db.execute("UPDATE assistant_reminders SET state='fired' WHERE id=?",
                                 (record["id"],))
            return alerts

    def alerts(self):
        """Return visible alerts; dismissed alerts remain durable but are excluded."""
        with self._tx():
            reminders = self._rows("SELECT * FROM assistant_alerts WHERE state='unread' ORDER BY rowid DESC")
            tasks = self._rows("SELECT * FROM assistant_task_alerts WHERE state='unread' ORDER BY rowid DESC")
            return sorted(reminders + tasks, key=lambda row: row["created_at"], reverse=True)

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

    def followups(self):
        with self._tx():
            return self._rows("""SELECT * FROM assistant_followups
                ORDER BY CASE WHEN state='open' THEN 0 ELSE 1 END, rowid DESC""")

    def new_followup(self, text, next_step, due_at=None):
        text = field(text, 160)
        next_step = field(next_step, 2048)
        if due_at is not None and not isinstance(due_at, str):
            raise ValueError("提醒时间必须包含时区")
        due = utc(due_at) if due_at is not None else None
        with self._tx(True):
            return self._insert_followup(text, next_step, due, utc())

    def _insert_followup(self, text, next_step, due, created):
        """Already inside the caller's write transaction."""
        reminder = None
        if due is not None:
            reminder = self._insert("reminders", id=new_id(),
                text=f"跟进：{text} · {next_step}", created_at=created,
                due_at=due, state="scheduled")["id"]
        return self._insert("followups", id=new_id(), text=text, created_at=created,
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

    def draft(self, text):
        with self._tx(True):
            return self._insert("drafts", id=new_id(), text=field(text, 65536),
                                created_at=utc(), state="pending")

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
