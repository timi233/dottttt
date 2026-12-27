"""Native one-use consent for a Workbench-owned inline attachment task (no model I/O).

`current_selection` must read the desktop's synchronized selection mirror, NOT
a Tk widget. It supplies the currently enabled model and changes generation on
each switch, including A -> B -> A. Only the trusted desktop owns this object.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import sqlite3
from threading import RLock, current_thread, main_thread
from time import monotonic
import unicodedata
from weakref import WeakKeyDictionary

from desktop_local_model_settings import preview_model_setting
from inbox import _scope_key
from native_attachment_review import Receipt, check, snapshot, unique


@dataclass(frozen=True, repr=False)
class DesktopSelection:
    thread_id: str
    task_id: str
    selection_generation: int
    model: str
    port: int
    model_generation: str
    grammar: bool = False


@dataclass(frozen=True, repr=False)
class Review(DesktopSelection):
    question: str = ""
    sources: tuple = ()
    prior_status: str | None = None


class Permit:
    """Identity-only; constructing or copying this object grants nothing."""


@dataclass(frozen=True, repr=False)
class PreparedProof:
    request: object
    claim_send: object


_TABLE = "native_attachment_model_attempt_v1"
_TERMINAL = frozenset(("received", "incomplete", "deadline", "invalid_response", "unavailable", "withheld"))
_DDL = (f"CREATE TABLE {_TABLE}(task TEXT PRIMARY KEY NOT NULL REFERENCES workbench_chat_batch_requests(batch_id),"
        "registration TEXT NOT NULL,status TEXT NOT NULL CHECK(status IN "
        "('attempted','received','incomplete','deadline','invalid_response','unavailable','withheld'))) WITHOUT ROWID")
_ID = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")
_ERRORS = (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, sqlite3.Error)


def _schema(db, *, create=False):
    found = db.execute("SELECT type,sql FROM sqlite_master WHERE name=?", (_TABLE,)).fetchone()
    if found is None:
        if create:
            db.execute(_DDL)
        return create
    check(tuple(found) == ("table", _DDL))
    check(not db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (_TABLE,)).fetchone())
    return True


def _prior(db, rec):
    if not _schema(db):
        return None
    row = db.execute(f"SELECT registration,status FROM {_TABLE} WHERE task=?", (rec.task,)).fetchone()
    if row is None:
        return None
    check(row[0] == rec.request and (row[1] == "attempted" or row[1] in _TERMINAL))
    return row[1]


def _bounded_label(value):
    return (type(value) is str and 1 <= len(value) <= 128
            and not any(unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in value))


def _selection(s):
    check(type(s) is DesktopSelection and type(s.thread_id) is str and _ID.fullmatch(s.thread_id)
          and type(s.task_id) is str and _ID.fullmatch(s.task_id)
          and type(s.selection_generation) is int and s.selection_generation >= 0
          and _bounded_label(s.model_generation) and type(s.grammar) is bool and type(s.port) is int)
    preview_model_setting(enabled=True, name=s.model, port=str(s.port), assistant_port=0)
    return s


class _Unsupported(ValueError):
    """Intact and owned but outside the supported file or byte budget."""


# Raw original budgets, not limits on extracted text. For mixed/Office batches
# the trusted request builder must validate all layouts and the *shared* literal
# budget after grant; extensions/lengths alone never prove a readable source.
_TEXT_BYTES = 8192
_TEXT_BATCH_BYTES = 16384
_OFFICE_BYTES = 256 * 1024
_MIXED_BATCH_BYTES = 1024 * 1024


def _raw_limit(name):
    suffix = name.lower()
    if suffix.endswith(".txt"):
        return _TEXT_BYTES
    if suffix.endswith((".docx", ".xlsx")):
        return _OFFICE_BYTES
    return 0


def _raw_budget(pins):
    limits = tuple(_raw_limit(n) for n, _, _ in pins)
    cap = _MIXED_BATCH_BYTES if _OFFICE_BYTES in limits else _TEXT_BATCH_BYTES
    if (not 1 <= len(pins) <= 8 or sum(size for _, size, _ in pins) > cap
            or any(not 1 <= size <= limit for (_, size, _), limit in zip(pins, limits))):
        raise _Unsupported()


def _inspect_sources(wb, thread, task, *, processing=False):
    check(type(processing) is bool)
    db = wb.db
    # The ordinary Workbench registration, its thread link, the sealed outbox,
    # and every physical slot must all describe the same complete batch.
    # Select only metadata: SQLite obtains length(BLOB) without loading the BLOB.
    row = db.execute("""SELECT w.thread,b.scope,b.instruction,r.request_id,r.expected,
                    r.manifest,r.instruction_sha256,o.payload
             FROM workbench_chat_batch_requests r
             JOIN workbench_chat_task_links l ON l.task_id=r.batch_id AND l.assistant_thread_id=r.assistant_thread_id
             JOIN assistant_threads t ON t.id=r.assistant_thread_id
             JOIN workbench_tasks w ON w.id=r.batch_id JOIN batches b ON b.id=w.id
             JOIN outbox o ON o.batch_id=b.id
             WHERE r.batch_id=? AND r.assistant_thread_id=? AND typeof(r.expected)='integer'
               AND r.expected BETWEEN 1 AND 8 AND b.expected=r.expected AND b.state='queued'
               AND w.outcome=? AND w.error IS NULL
               AND ((? AND w.result IS NULL) OR (NOT ? AND w.result IS NOT NULL))
               AND NOT EXISTS(SELECT 1 FROM workbench_feishu_jobs f WHERE f.id=w.id)
               AND NOT EXISTS(SELECT 1 FROM native_attachment_reservations n WHERE n.batch_id=w.id)
               AND typeof(r.manifest)='text' AND length(CAST(r.manifest AS BLOB)) BETWEEN 2 AND 8192
               AND typeof(o.payload)='text' AND length(CAST(o.payload AS BLOB)) BETWEEN 2 AND 16384
               AND typeof(b.instruction)='text' AND length(CAST(b.instruction AS BLOB)) BETWEEN 1 AND 4096""",
             (task, thread, "running" if processing else "complete", processing, processing)).fetchone()
    check(row is not None)
    owner,scope,q,rid,expected,manifest,qsha,payload = tuple(row)
    check(type(owner) is str and _ID.fullmatch(owner) and type(rid) is str and _ID.fullmatch(rid)
          and scope == _scope_key(wb.scope(owner)) and q.strip() and sha256(q.encode()).hexdigest() == qsha)
    actual = db.execute("""SELECT scope,event_id,filename,digest,
               CASE WHEN typeof(content)='blob' THEN length(content) END AS size
             FROM files WHERE batch_id=? ORDER BY seq LIMIT ?""", (task, expected + 1)).fetchall()
    check(len(actual) == expected)
    pins = []
    for index, (file_scope,event_id,name,d,length) in enumerate(actual):
        check(file_scope == scope and event_id == f"{rid}:{index}" and _bounded_label(name)
              and len(name) <= 100 and name == name.strip()
              and "/" not in name and "\\" not in name and type(d) is str and _SHA.fullmatch(d)
              and type(length) is int and length >= 0)
        pins.append((name,length,d))
    files = [{"filename":n, "sha256":d} for n,_,d in pins]
    sealed = [dict(f, event_id=f"{rid}:{i}") for i,f in enumerate(files)]
    check(json.loads(manifest, object_pairs_hook=unique) == files and
          json.loads(payload, object_pairs_hook=unique) == {"batch_id":task,"instruction":q,"files":sealed})
    _raw_budget(pins)
    return rid, q, tuple(pins)


class _ReceiptNotStarted(ValueError):
    """Only an already claimed receipt's write reservation could not start."""


@contextmanager
def _receipt_transaction(db):
    # The workbench lock is already held, SQLite busy_timeout is zero. Only
    # failed admission BEFORE the transaction is eligible for a bounded wait.
    # Never replay an UPDATE, COMMIT, failed integrity check or uncertain write.
    check(not db.in_transaction)
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        if (type(code) is int and (code & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                and not db.in_transaction):
            raise _ReceiptNotStarted() from exc
        raise
    try:
        yield db
        db.commit()
    finally:
        db.rollback()


@contextmanager
def _workbench_snapshot(w, *, write=False, terminal=False):
    check(not w.stop.is_set())
    if terminal:
        check(write)
        if not w.lock.acquire(blocking=False):
            raise _ReceiptNotStarted()
    else:
        check(w.lock.acquire(timeout=0.025))
    try:
        db = w.db
        old = db.execute("PRAGMA busy_timeout").fetchone()[0]
        try:
            db.execute("PRAGMA busy_timeout=0")
            with (_receipt_transaction(db) if terminal else snapshot(w, write=write)):
                yield db
        finally:
            db.execute(f"PRAGMA busy_timeout={int(old)}")
    finally:
        w.lock.release()


def source_eligibility(wb, thread, task, revision):
    """Check sealed metadata only, not readability. Never issue/revoke a lease."""
    try:
        check(type(thread) is str and _ID.fullmatch(thread) and type(task) is str and _ID.fullmatch(task)
              and type(revision) is int and revision >= 0)
        with _workbench_snapshot(wb):
            _inspect_sources(wb, thread, task)
        return "eligible"
    except _Unsupported:
        return "unsupported"
    except _ERRORS:
        return "unavailable"


def _field_receipt(wb, thread, task, revision):
    """Sealed first-party registration only. Exact-field lookup is local."""
    check(type(thread) is str and _ID.fullmatch(thread) and type(task) is str and _ID.fullmatch(task)
          and type(revision) is int and revision >= 0)
    rid, question, pins = _inspect_sources(wb, thread, task)
    formats = {name.lower().rsplit(".", 1)[-1] for name, _, _ in pins}
    # Single-sheet column filtering is a different operation. Never widen
    # same-format text/Word handling or silently take the first workbook.
    check(len(formats) > 1 or (formats == {"xlsx"} and 2 <= len(pins) <= 8))
    return Receipt(thread, task, rid, revision, question, tuple((n,h) for n,_,h in pins), "field/read")


def native_field_preview(wb, thread, task, revision):
    with _workbench_snapshot(wb):
        return _field_receipt(wb, thread, task, revision)


def native_field_material(wb, observed):
    with _workbench_snapshot(wb) as db:
        check(_field_receipt(wb, observed.thread, observed.task, observed.revision) == observed)
        return originals(wb, observed), _version(db)


def native_field_unchanged(wb, observed, stamp):
    with _workbench_snapshot(wb) as db:
        return (_version(db) == stamp and
                _field_receipt(wb, observed.thread, observed.task, observed.revision) == observed)


def _metadata(wb, s):
    rid, q, pins = _inspect_sources(wb, s.thread_id, s.task_id)
    return (Receipt(s.thread_id,s.task_id,rid,s.selection_generation,q,tuple((n,d) for n,_,d in pins),
                    s.model_generation), pins)


def originals(wb, rec):
    # Called only after consent, in the same snapshot as the complete metadata
    # check. Never truncate a larger batch to an apparent authorized prefix.
    return _registered_originals(wb, rec.task, rec.slots)


def _registered_originals(wb, task, slots):
    # Shared bounded local BLOB/hash reader. No provider entitlement. Caller
    # must check independent registered metadata in the SAME snapshot.
    count = len(slots)
    check(1 <= count <= 8)
    # _exact has already bounded the complete batch inside this snapshot.
    # Apply a second per-name guard inside SQLite before returning any BLOB.
    # Names are SQL parameters; repeated names retain every physical slot.
    limits = {name: _raw_limit(name) for name, _ in slots}
    limit_sql = "CASE filename " + "WHEN ? THEN ? " * len(limits) + "ELSE 0 END"
    params = tuple(v for pair in limits.items() for v in pair)
    rows = tuple(tuple(r) for r in wb.db.execute(f"""SELECT filename,
        CASE WHEN typeof(content)='blob' AND length(content) BETWEEN 1 AND ({limit_sql}) THEN content END,digest
        FROM files WHERE batch_id=? ORDER BY seq LIMIT ?""", (*params, task, count + 1)))
    check(len(rows) == count and all(type(body) is bytes and (n,d) == pin and sha256(body).hexdigest() == d
          for (n,body,d),pin in zip(rows,slots,strict=True)))
    _raw_budget(tuple((n, len(b), d) for n, b, d in rows))
    return rows


def _version(db):
    return (db.total_changes, db.execute("PRAGMA data_version").fetchone()[0])


def _bound(intent, review):
    return (intent is not None and intent.model == review.model and type(intent.port) is int
            and intent.port == review.port and intent.grammar is review.grammar
            and intent.question_sha256 == sha256(review.question.encode("utf-8")).hexdigest()
            and intent.sources == review.sources and type(intent.request_sha256) is str
            and _SHA.fullmatch(intent.request_sha256))


class AttachmentModelOwner:
    def __init__(self, wb, current_selection):
        self._wb, self._selection = wb, current_selection
        self._lock = RLock()
        self._closed = False
        # Only live claimed permits can finalize a durable status, even if
        # their window was since closed. Never retain an original or a reply.
        self._claims = WeakKeyDictionary()
        self._clear()

    def _clear(self):
        self._review = self._rec = self._scope = self._permit = self._stamp = None
        self._phase = "idle"

    def _snapshot(self, *, write=False):
        return _workbench_snapshot(self._wb, write=write)

    def _live(self, r):
        check(not self._closed and r is not None and r is self._review)
        if self._selection() != self._scope:
            self._clear()
            check(False)

    def _exact(self, r):
        self._live(r)
        rec, pins = _metadata(self._wb, self._scope)
        if (rec, pins) != (self._rec, r.sources):
            self._clear()
            check(False)
        self._live(r)
        return rec

    def begin(self):
        """Metadata only; returns None for unsupported/unowned/not-ready tasks."""
        with self._lock:
            self._clear()
            try:
                check(not self._closed)
                s = _selection(self._selection())
                with self._snapshot() as db:
                    rec, pins = _metadata(self._wb, s)
                    prior = _prior(db, rec)
                    check(self._selection() == s)
                r = Review(**vars(s), question=rec.question, sources=pins, prior_status=prior)
                self._scope, self._rec, self._review, self._phase = s, rec, r, "review"
                return r
            except _ERRORS:
                return None

    def current(self, review):
        with self._lock:
            try:
                self._live(review)
                with self._snapshot():
                    self._exact(review)
                return True
            except _ERRORS:
                return False

    def allow(self, review, *, confirmed=False):
        with self._lock:
            try:
                check(confirmed is True and self._phase == "review" and review is self._review)
                with self._snapshot() as db:
                    rec = self._exact(review)
                    check(review.prior_status is None and _prior(db, rec) is None)
                self._permit, self._phase = Permit(), "allowed"
                return self._permit
            except _ERRORS:
                return None

    def prepare(self, permit, builder):
        """One approved read; the trusted builder prepares bytes but does not send."""
        try:
            with self._lock:
                check(permit is not None and self._permit is permit and self._phase == "allowed")
                self._phase, r = "reading", self._review
                with self._snapshot() as db:
                    rec = self._exact(r)
                    check(_prior(db, rec) is None)
                    docs, stamp = originals(self._wb, rec), _version(db)
                self._live(r)
            request = builder(r, r.question, docs)
            intent = request.intent
            check(_bound(intent, r))
            body_hash = intent.request_sha256
            with self._lock:
                check(self._permit is permit and self._phase == "reading")
                with self._snapshot() as db:
                    self._exact(r)
                    check(_version(db) == stamp)
                self._phase, self._stamp = "prepared", stamp
            def claim_send(candidate):
                return self._claim(permit, r, intent, candidate, body_hash)
            return PreparedProof(request, claim_send)
        except _ERRORS:
            return None

    def _claim(self, permit, r, intent, candidate, body_hash):
        with self._lock:
            try:
                check(permit is self._permit and self._phase == "prepared" and candidate is intent
                      and _bound(intent, r) and intent.request_sha256 == body_hash)
                with self._snapshot(write=True) as db:
                    rec = self._exact(r)
                    check(_version(db) == self._stamp and _prior(db, rec) is None)
                    _schema(db, create=True)
                    db.execute(f"INSERT INTO {_TABLE}(task,registration,status) VALUES(?,?,'attempted')",
                               (rec.task,rec.request))
                    self._live(r)
                # The transaction COMMITTED before transport receives True.
                self._claims[permit] = (rec.task,rec.request)
                self._phase = "claimed"
                return True
            except _ERRORS:
                return False

    def verify(self, permit, verifier):
        """One post-claim re-read; return only the trusted verifier's projection."""
        try:
            with self._lock:
                check(permit is not None and permit is self._permit and self._phase == "claimed")
                self._phase, r = "verifying", self._review
                with self._snapshot() as db:
                    rec = self._exact(r)
                    check(_prior(db, rec) == "attempted")
                    docs, stamp = originals(self._wb, rec), _version(db)
                self._live(r)
            projection = verifier(r, r.question, docs)
            with self._lock:
                check(permit is self._permit and self._phase == "verifying")
                with self._snapshot() as db:
                    self._exact(r)
                    check(_version(db) == stamp)
                self._phase = "verified"
            return projection
        except _ERRORS:
            return None

    def finish(self, permit, outcome):
        """Writes only a fixed status on an already claimed task, never contents."""
        # No timer/thread is left behind. The sending worker can briefly yield
        # to another local writer before its exact receipt transaction starts.
        # Never sleep while holding either lock or wait on behalf of the UI.
        until = monotonic() + 0.25 if current_thread() is not main_thread() else 0
        while True:
            with self._lock:
                try:
                    check(type(outcome) is str and outcome in _TERMINAL and permit in self._claims)
                    key = self._claims[permit]
                    with _workbench_snapshot(self._wb, write=True, terminal=True) as db:
                        # Once BEGIN succeeds this capability cannot be used
                        # again, even if validation, UPDATE or COMMIT fails.
                        del self._claims[permit]
                        check(_schema(db))
                        n = db.execute(f"UPDATE {_TABLE} SET status=? WHERE task=? AND registration=? "
                                       "AND status='attempted'", (outcome,*key)).rowcount
                        check(n == 1)
                    if self._permit is permit:
                        self._phase = "finished"
                    return True
                except _ReceiptNotStarted:
                    pass
                except _ERRORS:
                    return False
            remaining = until - monotonic()
            if remaining <= 0 or self._wb.stop.wait(min(0.015, remaining)):
                return False

    def revoke(self, target=None):
        with self._lock:
            if target is not None and target is not self._permit and target is not self._review:
                return False
            self._clear()
            return True

    def close(self):
        with self._lock:
            self._closed = True
            self._clear()
