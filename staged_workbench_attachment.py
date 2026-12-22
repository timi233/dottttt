"""Opt-in, in-process laboratory view for first-party, sealed synthetic TXT tasks only.

No product startup imports this module. No model configuration, HTTP route, DB
writes, filesystem reads, provider lookup, or global approvals. The host must
supply a trusted fake callback, private owner selection (including its session/
selection + config generation), and a fixture authored independently of the DB.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import sqlite3
from threading import RLock
from uuid import uuid4

from inbox import _scope_key
from openqa_owner_review import OwnerReview, OwnerScope
from openqa_publication import withhold_attachment_draft
from server import Problem
from staged_attachment_proof import verify_staged, verify_staged_excerpts


class Ineligible(ValueError):
    pass


def _check(ok):
    if not ok:
        raise Ineligible("当前选择、原件或授权无法核对。")


def _hash(data):
    return sha256(data).hexdigest()


def _key(*parts):
    return _hash(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode())


def _unique(pairs):
    doc = {}
    for k, v in pairs:
        _check(k not in doc)
        doc[k] = v
    return doc


def question_for(field):
    _check(type(field) is str and re.fullmatch(r"[\w一-龥 -]{1,32}", field) and field == field.strip())
    return f"请在这三份演练材料中核实「{field}」：只有原文完全一致时才告诉我该值，并把三处原句给我。"


@dataclass(frozen=True, repr=False)
class Selection:
    # Trusted native owner state, never populated from a provider or HTTP request.
    # 'generation' changes on every owner/session/selection/config transition.
    thread: str
    request: str
    task: str
    generation: str


@dataclass(frozen=True, repr=False)
class Fixture:
    field: str | None
    manifest: tuple
    question: str

    @classmethod
    def from_authored_txt(cls, field, originals):
        return cls(field, cls._pin(originals), question_for(field))

    @classmethod
    def for_source_excerpts(cls, question, originals):
        _check(type(question) is str and 1 <= len(question.encode()) <= 512 and question.strip() == question and question)
        return cls(None, cls._pin(originals), question)

    @staticmethod
    def _pin(originals):
        _check(type(originals) is tuple and len(originals) == 3)
        rows = []
        for name, body in originals:
            _check(type(name) is str and name.lower().endswith(".txt") and
                   type(body) is bytes and 0 < len(body) <= 32768)
            rows.append((name, _hash(body)))
        return tuple(rows)


@dataclass(frozen=True, repr=False)
class CandidateInput:
    # Physical slot is the tuple position starting at one. No task ID or
    # owner capability, app session, database, rubric or outputs are passed.
    field: str | None
    question: str
    originals: tuple


class StagedWorkbench:
    def __init__(self, wb, *, enabled=False, fixture=None, selection=None, fake_provider=None):
        self._wb = wb
        self._enabled = enabled is True
        self._fixture, self._selected, self._fake = fixture, selection, fake_provider
        self._review, self._lock = OwnerReview(), RLock()
        self._session = uuid4().hex
        self._ticket = None
        if self._enabled:
            _check(type(fixture) is Fixture and type(fixture.manifest) is tuple and
                   len(fixture.manifest) == 3 and callable(selection) and callable(fake_provider))
            _check(type(fixture.question) is str and 1 <= len(fixture.question.encode()) <= 512 and
                   (fixture.field is None or fixture.question == question_for(fixture.field)))

    def _metadata(self, pick):
        _check(type(pick) is Selection and all(type(x) is str and re.fullmatch(r"[0-9a-f]{32}", x)
              for x in (pick.thread, pick.request, pick.task)) and type(pick.generation) is str
              and re.fullmatch(r"[0-9a-f]{64}", pick.generation))
        w, task = self._wb, pick.task
        row = w.db.execute("""
            SELECT w.thread AS owner,w.result,b.scope,b.instruction,r.instruction_sha256,
                   r.manifest,o.payload
            FROM workbench_chat_batch_requests r
            JOIN workbench_chat_task_links l ON l.task_id=r.batch_id AND l.assistant_thread_id=r.assistant_thread_id
            JOIN assistant_threads t ON t.id=r.assistant_thread_id
            JOIN workbench_tasks w ON w.id=r.batch_id
            JOIN batches b ON b.id=w.id
            JOIN outbox o ON o.batch_id=b.id
            WHERE r.batch_id=? AND r.request_id=? AND r.assistant_thread_id=?
              AND r.expected=3 AND b.expected=3 AND b.state='queued'
              AND w.outcome='complete' AND w.error IS NULL
              AND NOT EXISTS(SELECT 1 FROM workbench_feishu_jobs f WHERE f.id=w.id)
              AND length(CAST(o.payload AS BLOB)) BETWEEN 2 AND 16384
              AND length(CAST(r.manifest AS BLOB)) BETWEEN 2 AND 8192
              AND length(CAST(w.result AS BLOB)) BETWEEN 2 AND 16384
              AND length(CAST(b.instruction AS BLOB)) BETWEEN 1 AND 512
            """, (task, pick.request, pick.thread)).fetchone()
        _check(row is not None and w.core._reservation_row(w.db, task) is None)
        expected = self._fixture.manifest
        files = [{"filename": n, "sha256": d} for n, d in expected]
        instruction = self._fixture.question
        _check(row["instruction"] == instruction and row["instruction_sha256"] == _hash(instruction.encode()))
        _check(row["scope"] == _scope_key(w.scope(row["owner"])) and
               json.loads(row["manifest"], object_pairs_hook=_unique) == files and
               json.loads(row["result"], object_pairs_hook=_unique) == withhold_attachment_draft(files))
        slots = [{"event_id": f"{pick.request}:{i}", **f} for i, f in enumerate(files)]
        _check(json.loads(row["payload"], object_pairs_hook=_unique) ==
               {"batch_id": task, "instruction": instruction, "files": slots})
        actual = w.db.execute("""SELECT scope,event_id,filename,digest FROM files
                                  WHERE batch_id=? ORDER BY seq LIMIT 4""", (task,)).fetchall()
        _check(len(actual) == 3 and all(x["scope"] == row["scope"] and
               (x["event_id"], x["filename"], x["digest"]) ==
               (slot["event_id"], slot["filename"], slot["sha256"]) for x, slot in zip(actual, slots)))
        scope = OwnerScope(_key(self._session, pick.generation, pick.thread, pick.request, task, row["owner"]),
                           _key(self._session, "injected-test-provider", pick.generation),
                           _key(instruction, row["manifest"], row["payload"]))
        return scope, row["scope"]

    def _snapshot(self, *, grant=None):
        _check(self._enabled)
        w = self._wb
        with w.lock:
            _check(not w.db.in_transaction)
            w.db.execute("BEGIN")
            try:
                scope, inbox_scope = self._metadata(self._selected())
                if grant is None:
                    return scope, ()
                ticket, consume = grant
                check = self._review.consume if consume else self._review.consume_verification
                _check(check(ticket, scope))  # no SELECT of source BLOBs before this point
                selected = self._selected()
                _check(self._metadata(selected)[0] == scope)
                rows = w.db.execute("""SELECT filename,CASE WHEN typeof(content)='blob' AND
                    length(content) BETWEEN 1 AND 32768 THEN content END AS original,digest
                    FROM files WHERE batch_id=? AND scope=? ORDER BY seq LIMIT 4""",
                    (selected.task, inbox_scope)).fetchall()
                _check(len(rows) == 3)
                originals = tuple(tuple(r) for r in rows)
                _check(all(type(raw) is bytes and _hash(raw)==digest for _,raw,digest in originals))
                return scope, originals
            finally:
                w.db.rollback()

    def _cancel(self, ticket):
        if ticket is not None:
            self._review.cancel(ticket)

    def begin(self):
        with self._lock:
            self._cancel(self._ticket)
            try:
                scope, _ = self._snapshot()
            except (ValueError, TypeError, Problem, sqlite3.Error, RecursionError):
                return None
            self._ticket = self._review.begin(scope)
            return self._ticket

    def allow_once(self, ticket):
        """Call only from the explicit local owner's Allow once action."""
        with self._lock:
            if ticket is None or ticket is not self._ticket:
                return False
            try:
                scope, _ = self._snapshot()
                return self._review.allow_once(ticket, scope)
            except (ValueError, TypeError, Problem, sqlite3.Error, RecursionError):
                self._cancel(ticket)
                return False

    def cancel(self, ticket):
        with self._lock:
            return self._review.cancel(ticket) if ticket is not None else False

    def run(self, ticket):
        """Return verified read-only view data to the initiating owner only; never commit it."""
        with self._lock:
            if ticket is None or ticket is not self._ticket:
                return None
            try:
                scope, prior = self._snapshot(grant=(ticket, True))
            except (ValueError, TypeError, Problem, sqlite3.Error, RecursionError):
                self._cancel(ticket)
                return None
        try:
            reply = self._fake(CandidateInput(self._fixture.field, self._fixture.question, prior))
            if type(reply) is not bytes or len(reply) > 32768:
                return None
            with self._lock:
                final_scope, after = self._snapshot(grant=(ticket, False))
                if final_scope != scope or prior != after:
                    return None
                if self._fixture.field is None:
                    proof = verify_staged_excerpts(after, reply, sealed_manifest=self._fixture.manifest)
                else:
                    proof = verify_staged(self._fixture.field, after, reply, sealed_manifest=self._fixture.manifest)
                now, _ = self._snapshot()
                return proof if self._review.still_current(ticket, now) else None
        except Exception:
            # Provider and malformed input exceptions can contain originals or
            # proposals; do not expose their messages to the owner.
            return None
        finally:
            with self._lock:
                self._cancel(ticket)
