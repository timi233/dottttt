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
from threading import RLock, current_thread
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
        self._ticket = self._origin = self._held = None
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

    def _snapshot(self, *, grant=None, stamp=False):
        _check(self._enabled)
        w = self._wb
        with w.lock:
            _check(not w.db.in_transaction)
            w.db.execute("BEGIN")
            try:
                scope, inbox_scope = self._metadata(self._selected())
                # SQLite versions are invalidation hints, never identity/access. An
                # unrelated commit can conservatively retire a queued UI result.
                if stamp:
                    version = (w.db.total_changes, w.db.execute("PRAGMA data_version").fetchone()[0])
                if grant is None:
                    return (scope, (), version) if stamp else (scope, ())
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
                return (scope, originals, version) if stamp else (scope, originals)
            finally:
                w.db.rollback()

    def _cancel(self, ticket):
        if ticket is not None:
            if ticket is self._ticket:
                self._held = None
            return self._review.cancel(ticket)
        return False

    def begin(self):
        with self._lock:
            self._cancel(self._ticket)
            try:
                scope, _ = self._snapshot()
            except (ValueError, TypeError, Problem, sqlite3.Error, RecursionError):
                return None
            self._origin = current_thread()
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
            return self._cancel(ticket)

    def open_owner_dialog(self, parent, *, thread, task, on_allowed):
        """Optional private host only. One Tk dialog and one ticket; no inference on open."""
        from openqa_owner_review_dialog import OwnerReviewDialog, ReviewCard
        with self._lock:
            self._cancel(self._ticket)
            def card():
                pick = self._selected() if self._enabled else None
                _check(type(pick) is Selection and (pick.thread, pick.task) == (thread, task))
                scope, _ = self._snapshot()
                _check(self._selected() == pick)
                return ReviewCard(scope, "当前会话 · 三份演练原件", "in-process-fixture",
                                  tuple(name for name, _ in self._fixture.manifest))
            try:
                card()  # metadata only; don't offer an action for an ineligible selection
            except (ValueError, TypeError, Problem, sqlite3.Error, RecursionError):
                return None
            dlg = OwnerReviewDialog(parent, self._review, card, on_allowed=on_allowed)
            self._ticket, self._origin = dlg.ticket, current_thread()
            dlg.window.bind("<Destroy>", lambda event: self.cancel(dlg.ticket)
                            if event.widget is dlg.window else None, add="+")
            return dlg

    def run(self, ticket):
        """Synchronous owner only. Do not queue this proof for delayed display."""
        if current_thread() is not self._origin:
            return None
        return self._run(ticket, for_view=False)

    def run_for_view(self, ticket):
        """Worker entry. Pass the opaque handle, NOT proof bytes, through the GUI event queue."""
        return self._run(ticket, for_view=True)

    def _run(self, ticket, *, for_view):
        holding = False
        with self._lock:
            if ticket is None or ticket is not self._ticket or self._held is not None:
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
                final_scope, after, version = self._snapshot(grant=(ticket, False), stamp=True)
                if final_scope != scope or prior != after:
                    return None
                if self._fixture.field is None:
                    proof = verify_staged_excerpts(after, reply, sealed_manifest=self._fixture.manifest)
                else:
                    proof = verify_staged(self._fixture.field, after, reply, sealed_manifest=self._fixture.manifest)
                now, _ = self._snapshot()
                if proof is None or not self._review.still_current(ticket, now):
                    return None
                if not for_view:
                    return proof
                handle = object()
                self._held = (handle, ticket, scope, version, proof)
                holding = True
                return handle
        except Exception:
            # Provider and malformed input exceptions can contain originals or
            # proposals; do not expose their messages to the owner.
            return None
        finally:
            if not holding:
                with self._lock:
                    self._cancel(ticket)

    def present(self, handle, show):
        """Use only in the owner's synchronous UI callback; never save/requeue the proof.

        The host selection callback must return a thread-safe authoritative
        snapshot, not touch Tk from a worker. Close/reselect the host to retire
        outstanding work. This method does no body read or provider dispatch.
        """
        with self._lock:
            row = self._held
            if (row is None or row[0] is not handle or current_thread() is not self._origin
                    or not callable(show)):
                return False
            _, ticket, claimed, then, proof = row
            self._held = None  # one-shot even on refusal or presenter failure
            try:
                now, _, version = self._snapshot(stamp=True)
                if now != claimed or then != version or not self._review.still_current(ticket, now):
                    return False
                show(proof)  # trusted immediate paint on owner thread (not a transport callback)
                return True
            except Exception:
                return False
            finally:
                self._cancel(ticket)


def open_private_attachment_review(window, stage):
    """Lab adapter for the held native window; never imported by ordinary desktop packaging."""
    if type(stage) is not StagedWorkbench:
        return None
    window._retire_private_attachment_dialog()
    window.attachment_card_revision += 1  # a new attempt, even on the same batch

    def selected_card():
        i = window.attachment_choice.current()
        if (not window.chat_id or not window.attachment_history_open
                or not 0 <= i < len(window.attachment_history_rows)):
            return None
        task, state = window.attachment_history_rows[i]
        if state == "complete":
            return window.chat_id, task, window.attachment_card_revision
    selected = selected_card()
    if selected is None:
        return None
    thread, task, revision = selected
    def allowed(ticket):
        if selected_card() != selected:
            stage.cancel(ticket)
            return
        def finished(handle):
            live = window._private_attachment_dialog
            if (selected_card() != selected or live is None or live.ticket is not ticket
                    or not live.window.winfo_exists()):
                stage.cancel(ticket)
                return
            def paint(proof):
                if proof.get("kind") == "source_excerpts_only":
                    lines = ["仅列出核对过的原句；这些摘录不代表问题已有结论。"]
                    rows = (r for s in proof["slots"] for r in s["excerpts"])
                else:
                    lines = ["三份原件的指定字段一致：" + proof["value"]]
                    rows = proof["citations"]
                for row in rows:
                    lines.append(f"附件 {row['attachment']} · {row['filename']} · 第 {row['line']} 行：{row['quote']}")
                window._card_text("\n".join(lines))  # native plain-text widget; do not persist
            if not stage.present(handle, paint):
                window._card_text("这次核对未显示结果。可重新选择原任务并核对。")
            window._retire_private_attachment_dialog()  # let the owner see the actual result card
        if not window.run(("private-attachment-review", thread, task, revision), lambda: stage.run_for_view(ticket),
                        finished, on_error=lambda _: finished(None)):
            stage.cancel(ticket)
    dlg = stage.open_owner_dialog(window.root, thread=thread, task=task, on_allowed=allowed)
    window._private_attachment_dialog = dlg
    return dlg
