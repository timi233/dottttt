"""SQLite run history, notification log and owner approvals.

Ideas borrowed from feat/dot-benchmark (assistant_store.py / approved_action.py):
one private local database, explicit state machines, and approvals bound to the
exact content the owner saw (sha256), executed at most once.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import sqlite3
from threading import RLock
from uuid import uuid4

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
  id TEXT PRIMARY KEY, job TEXT, bot TEXT, kind TEXT NOT NULL, trigger TEXT NOT NULL,
  scheduled_for TEXT, started_at TEXT NOT NULL, finished_at TEXT,
  status TEXT NOT NULL CHECK(status IN ('running','ok','attention','error','skipped')),
  level TEXT CHECK(level IN ('ok','warn','fail') OR level IS NULL),
  verdict TEXT, summary TEXT NOT NULL DEFAULT '', precheck_output TEXT NOT NULL DEFAULT '',
  steps TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS runs_job ON runs(job, started_at);
CREATE INDEX IF NOT EXISTS runs_started ON runs(started_at);
CREATE TABLE IF NOT EXISTS notifications(
  id TEXT PRIMARY KEY, run_id TEXT, dedupe_key TEXT NOT NULL, title TEXT NOT NULL,
  body TEXT NOT NULL, created_at TEXT NOT NULL, delivered INTEGER NOT NULL,
  channel TEXT NOT NULL, error TEXT);
CREATE INDEX IF NOT EXISTS notif_key ON notifications(dedupe_key, created_at);
CREATE TABLE IF NOT EXISTS approvals(
  id TEXT PRIMARY KEY, run_id TEXT, kind TEXT NOT NULL CHECK(kind IN ('job_action','memory_apply')),
  target TEXT NOT NULL, title TEXT NOT NULL, payload TEXT NOT NULL, binding TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('pending','approved','rejected','done','failed')),
  created_at TEXT NOT NULL, decided_at TEXT, result TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS approval_once ON approvals(binding);
"""


def now_utc():
    return datetime.now(timezone.utc)


def iso(value=None):
    return (value or now_utc()).astimezone(timezone.utc).isoformat(timespec="seconds")


def binding_of(kind, target, payload):
    raw = json.dumps([kind, target, payload], ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class Store:
    def __init__(self, path):
        self._lock = RLock()
        self._db = sqlite3.connect(str(path), timeout=20, isolation_level=None,
                                   check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        # A crash leaves runs marked running forever; close them on startup.
        self._db.execute("UPDATE runs SET status='error', finished_at=?, summary="
                         "CASE WHEN summary='' THEN '守护进程重启，运行中断' ELSE summary END "
                         "WHERE status='running'", (iso(),))

    def close(self):
        with self._lock:
            self._db.close()

    @contextmanager
    def tx(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    # ---- runs -------------------------------------------------------------
    def start_run(self, *, job, bot, kind, trigger, scheduled_for=None):
        run_id = uuid4().hex
        with self.tx() as db:
            db.execute("INSERT INTO runs(id,job,bot,kind,trigger,scheduled_for,started_at,status)"
                       " VALUES(?,?,?,?,?,?,?, 'running')",
                       (run_id, job, bot, kind, trigger,
                        iso(scheduled_for) if scheduled_for else None, iso()))
        return run_id

    def finish_run(self, run_id, *, status, level=None, verdict=None, summary="",
                   precheck_output="", steps=()):
        with self.tx() as db:
            db.execute("UPDATE runs SET status=?, level=?, verdict=?, summary=?, precheck_output=?,"
                       " steps=?, finished_at=? WHERE id=?",
                       (status, level, verdict, summary, precheck_output,
                        json.dumps(list(steps), ensure_ascii=False), iso(), run_id))

    def record_skip(self, *, job, bot, trigger, reason, scheduled_for=None):
        run_id = self.start_run(job=job, bot=bot, kind="check", trigger=trigger,
                                scheduled_for=scheduled_for)
        self.finish_run(run_id, status="skipped", summary=reason)
        return run_id

    def run(self, run_id):
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return self._run_dict(row) if row else None

    def runs(self, *, job=None, bot=None, limit=50):
        sql, args = "SELECT * FROM runs", []
        where = []
        if job:
            where.append("job=?")
            args.append(job)
        if bot:
            where.append("bot=?")
            args.append(bot)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC, rowid DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._run_dict(r) for r in rows]

    def last_run(self, job):
        found = self.runs(job=job, limit=1)
        return found[0] if found else None

    def last_scheduled(self, job):
        with self._lock:
            row = self._db.execute(
                "SELECT MAX(scheduled_for) AS s FROM runs WHERE job=? AND scheduled_for IS NOT NULL",
                (job,)).fetchone()
        return datetime.fromisoformat(row["s"]) if row and row["s"] else None

    @staticmethod
    def _run_dict(row):
        d = dict(row)
        d["steps"] = json.loads(d["steps"] or "[]")
        return d

    # ---- notifications ------------------------------------------------------
    def recently_notified(self, dedupe_key, cooldown_minutes):
        since = iso(now_utc() - timedelta(minutes=cooldown_minutes))
        with self._lock:
            row = self._db.execute("SELECT 1 FROM notifications WHERE dedupe_key=? AND delivered=1"
                                   " AND created_at>=? LIMIT 1", (dedupe_key, since)).fetchone()
        return row is not None

    def log_notification(self, *, run_id, dedupe_key, title, body, delivered, channel, error=None):
        with self.tx() as db:
            db.execute("INSERT INTO notifications VALUES(?,?,?,?,?,?,?,?,?)",
                       (uuid4().hex, run_id, dedupe_key, title, body, iso(),
                        1 if delivered else 0, channel, error))

    def notifications(self, limit=30):
        with self._lock:
            rows = self._db.execute("SELECT * FROM notifications ORDER BY created_at DESC, rowid DESC"
                                    " LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ---- approvals ----------------------------------------------------------
    def propose(self, *, run_id, kind, target, title, payload):
        binding = binding_of(kind, target, payload)
        with self.tx() as db:
            existing = db.execute("SELECT id FROM approvals WHERE binding=?", (binding,)).fetchone()
            if existing:
                return existing["id"]
            approval_id = uuid4().hex
            db.execute("INSERT INTO approvals(id,run_id,kind,target,title,payload,binding,state,created_at)"
                       " VALUES(?,?,?,?,?,?,?, 'pending', ?)",
                       (approval_id, run_id, kind, target, title,
                        json.dumps(payload, ensure_ascii=False), binding, iso()))
        return approval_id

    def approval(self, approval_id):
        with self._lock:
            row = self._db.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        return self._approval_dict(row) if row else None

    def approvals(self, state=None, limit=50):
        sql, args = "SELECT * FROM approvals", []
        if state:
            sql += " WHERE state=?"
            args.append(state)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._approval_dict(r) for r in rows]

    def decide(self, approval_id, *, approve, binding):
        """pending -> approved/rejected, only if the owner saw this exact binding.

        Returns the approval dict when this call made the transition, else None.
        """
        new_state = "approved" if approve else "rejected"
        with self.tx() as db:
            cur = db.execute("UPDATE approvals SET state=?, decided_at=? WHERE id=? AND state='pending'"
                             " AND binding=?", (new_state, iso(), approval_id, binding))
            if cur.rowcount != 1:
                return None
        return self.approval(approval_id)

    def complete(self, approval_id, *, ok, result):
        with self.tx() as db:
            db.execute("UPDATE approvals SET state=?, result=? WHERE id=? AND state='approved'",
                       ("done" if ok else "failed", result, approval_id))

    @staticmethod
    def _approval_dict(row):
        d = dict(row)
        d["payload"] = json.loads(d["payload"])
        return d
