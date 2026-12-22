"""Default-off, owner-bound Linux attachment review.

The installer keeps one bounded runtime unit for compatibility with existing
fixed-release managers. No bundled synthetic peer, sample data, inference,
URL, work-queue HTTP endpoint, private results API or automatic enrollment.
"""
from dataclasses import dataclass
from enum import Enum
import re
from threading import Lock
from hashlib import sha256
import json
from contextlib import contextmanager
from inbox import _scope_key
from attachment_answer_verifier import verify_answer
from threading import RLock, current_thread, main_thread
from weakref import ref
from threading import current_thread, main_thread
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
from threading import Lock, current_thread, main_thread
from uuid import uuid4


# Shared one-use scope and consent state

_PIN = re.compile("[0-9a-f]{64}", re.ASCII)


@dataclass(frozen=True, repr=False)
class OwnerScope:
    """Three canonical SHA-256 pins, not identity/authentication credentials.

    batch_binding: owner, session/task, ordered original IDs and digests.
    model_generation: a non-reused config epoch + validated local model config.
    original_reference: immutable question/original reply seal. Change away
    and back requires a new epoch. On revoked access pass None, not an old pin.
    """
    batch_binding: str
    model_generation: str
    original_reference: str

    def __post_init__(self):
        if not all(type(s) is str and _PIN.fullmatch(s) for s in (
                self.batch_binding, self.model_generation, self.original_reference)):
            raise ValueError("expected three canonical scope pins")


class ReviewStatus(str, Enum):
    WITHHELD = "withheld"
    REVIEW = "review"
    ALLOWED = "allowed_once"
    USED = "consumed"
    RECHECKED = "verification_consumed"
    CANCELED = "canceled"
    CHANGED = "scope_changed"
    EXPIRED = "expired"

    @property
    def text(self):
        return _STATUS_TEXT[self]


_STATUS_TEXT = {
    ReviewStatus.WITHHELD: "默认不读取附件做这项试验，原任务仍未给出结论。",
    ReviewStatus.REVIEW: "尚未同意。只有你选择允许，才可为这一次私有核对读取原文。",
    ReviewStatus.ALLOWED: "已允许本次候选处理读取原文一次、核对候选时重读原件一次。尚未使用许可。",
    ReviewStatus.USED: "首次读取许可已使用，只余一次同批原件复核许可。不会再次派发。",
    ReviewStatus.RECHECKED: "原件复核许可也已使用。不能再读或重试；这不表示候选已通过核验。",
    ReviewStatus.CANCELED: "已取消。此许可不能再用于读取或查看候选结果。",
    ReviewStatus.CHANGED: "任务、附件、原始答复、模型设置或访问权限已变化或无法核对。旧许可已失效。",
    ReviewStatus.EXPIRED: "这次核对已失效。没有沿用其他核对的许可。",
}


class OwnerReview:
    """One review per local owner instance, no serialization or background work.

    Tickets are opaque object identities; a stale dialog cannot cancel a newer
    review. Granting is separate from consuming. Only consume permits the first
    body read. Only consume_verification permits one same-scope body reread
    for verification, never provider dispatch. still_current checks metadata,
    never another body read. Caller must synchronize the final check with
    display, and re-read authoritative metadata at each boundary.
    """
    def __init__(self):
        self._lock = Lock()
        self._ticket = self._scope = None
        self._status = ReviewStatus.WITHHELD
        self._reason = None

    @property
    def status(self):
        with self._lock:
            return self._status

    def status_for(self, ticket):
        with self._lock:
            return self._status if ticket is not None and ticket is self._ticket else ReviewStatus.EXPIRED

    def explanation_for(self, ticket):
        with self._lock:
            if ticket is None or ticket is not self._ticket:
                return ReviewStatus.EXPIRED.text
            return self._reason or self._status.text

    def begin(self, scope):
        with self._lock:
            self._scope, self._ticket, self._reason = None, None, None
            if type(scope) is not OwnerScope:
                self._status = ReviewStatus.CHANGED
                raise ValueError("current review scope is unavailable")
            self._scope, self._ticket = scope, object()
            self._status = ReviewStatus.REVIEW
            return self._ticket

    def _matches(self, ticket, current):
        if ticket is None or ticket is not self._ticket or self._scope is None:
            return False
        if type(current) is not OwnerScope or current != self._scope:
            if type(current) is not OwnerScope:
                self._reason = "无法再核对当前选择或访问权限。旧许可已失效。"
            else:
                changes = [label for label, key in (("任务或附件批次", "batch_binding"),
                           ("本机模型设置", "model_generation"), ("原始请求或答复", "original_reference"))
                           if getattr(current, key) != getattr(self._scope, key)]
                self._reason = "、".join(changes) + "已变更。旧许可已失效。"
            self._scope, self._status = None, ReviewStatus.CHANGED
            return False
        return True

    def observe(self, ticket, current_scope):
        """Refresh scope only; never grant or consume a read."""
        with self._lock:
            self._matches(ticket, current_scope)
            return self._status if ticket is not None and ticket is self._ticket else ReviewStatus.EXPIRED

    def allow_once(self, ticket, current_scope):
        with self._lock:
            if not self._matches(ticket, current_scope) or self._status is not ReviewStatus.REVIEW:
                return False
            self._status = ReviewStatus.ALLOWED
            return True

    def consume(self, ticket, current_scope):
        with self._lock:
            if not self._matches(ticket, current_scope) or self._status is not ReviewStatus.ALLOWED:
                return False
            self._status = ReviewStatus.USED
            return True

    def consume_verification(self, ticket, current_scope):
        with self._lock:
            if not self._matches(ticket, current_scope) or self._status is not ReviewStatus.USED:
                return False
            self._status = ReviewStatus.RECHECKED
            return True

    def still_current(self, ticket, current_scope):
        with self._lock:
            return self._matches(ticket, current_scope) and self._status in (ReviewStatus.USED, ReviewStatus.RECHECKED)

    def cancel(self, ticket):
        with self._lock:
            if ticket is None or ticket is not self._ticket or self._scope is None:
                return False
            self._scope, self._status = None, ReviewStatus.CANCELED
            return True


# Authoritative registration and original-source locators

# Transport signals only for an already submitted request with no timely,
# complete HTTP response. No text or bytes from the peer are public reasons.
class SubmittedResponseDeadline(TimeoutError):
    pass


class SubmittedResponseIncomplete(OSError):
    pass


class Unavailable(ValueError):
    pass


def check(ok):
    if not ok:
        raise Unavailable("原任务、授权或原件无法核对。")


def digest(raw):
    return sha256(raw).hexdigest()


def unique(pairs):
    d = dict(pairs)
    check(len(d) == len(pairs))
    return d


@dataclass(frozen=True, repr=False)
class Receipt:
    thread: str
    task: str
    request: str
    revision: int
    question: str
    slots: tuple
    generation: str


@dataclass(frozen=True, repr=False)
class CandidateInput:
    field: str
    question: str
    originals: tuple
    claim_send: object = None


def question_for(field):
    check(type(field) is str and field.strip() == field and re.fullmatch(r"[\w -]{1,32}", field))
    return f"请在这三份演练材料中核实「{field}」：只有原文完全一致时才告诉我该值，并把三处原句给我。"


@contextmanager
def snapshot(wb, *, write=False):
    with wb.lock:
        check(not wb.db.in_transaction)
        wb.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield wb.db
            if write:
                wb.db.commit()
        finally:
            wb.db.rollback()


def receipt(wb, thread, task, revision, gen, field, manifest, *, frozen_question=None):
    # Caller holds one snapshot. Resolve original registration, never derive
    # authorization from filenames, task title, HTTP origin, or caller's request id.
    check(type(thread) is str and re.fullmatch("[a-f0-9]{32}",thread) and type(task) is str and
          re.fullmatch("[a-f0-9]{32}",task) and type(revision) is int and revision>=0)
    r=wb.db.execute("""SELECT w.thread,b.scope,b.instruction,r.request_id,r.manifest,r.instruction_sha256,o.payload
        FROM workbench_chat_batch_requests r
        JOIN workbench_chat_task_links l ON l.task_id=r.batch_id AND l.assistant_thread_id=r.assistant_thread_id
        JOIN assistant_threads t ON t.id=r.assistant_thread_id
        JOIN workbench_tasks w ON w.id=r.batch_id JOIN batches b ON b.id=w.id
        JOIN outbox o ON o.batch_id=b.id
        WHERE r.batch_id=? AND r.assistant_thread_id=? AND r.expected=3 AND b.expected=3 AND b.state='queued'
          AND w.outcome='complete' AND w.error IS NULL AND w.result IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM workbench_feishu_jobs f WHERE f.id=w.id)
          AND length(CAST(r.manifest AS BLOB)) BETWEEN 2 AND 8192
          AND length(CAST(o.payload AS BLOB)) BETWEEN 2 AND 16384
          AND length(CAST(b.instruction AS BLOB)) BETWEEN 1 AND ?""",(task,thread,4096 if frozen_question is not None else 512)).fetchone()
    check(r is not None and wb.core._reservation_row(wb.db, task) is None)
    rid, q = r["request_id"],question_for(field) if frozen_question is None else frozen_question
    check(type(rid) is str and re.fullmatch("[a-f0-9]{32}",rid) and r["instruction"]==q and
          r["instruction_sha256"]==digest(q.encode()) and r["scope"]==_scope_key(wb.scope(r["thread"])))
    files=[{"filename":n,"sha256":d} for n,d in manifest]
    sealed=[dict(event_id=f"{rid}:{i}",**f) for i,f in enumerate(files)]
    check(json.loads(r["manifest"],object_pairs_hook=unique)==files and
          json.loads(r["payload"],object_pairs_hook=unique)=={"batch_id":task,"instruction":q,"files":sealed})
    actual=wb.db.execute("""SELECT scope,event_id,filename,digest FROM files WHERE batch_id=?
                            ORDER BY seq LIMIT 4""",(task,)).fetchall()
    check(len(actual)==3 and all(tuple(a)==(r["scope"],s["event_id"],s["filename"],s["sha256"])
                                for a,s in zip(actual,sealed,strict=True)))
    return Receipt(thread,task,rid,revision,q,manifest,gen)


def originals(wb, rec):
    rows=tuple(tuple(i) for i in wb.db.execute("""SELECT filename,
        CASE WHEN typeof(content)='blob' AND length(content) BETWEEN 1 AND 32768 THEN content END,digest
        FROM files WHERE batch_id=? ORDER BY seq LIMIT 4""",(rec.task,)))
    check(len(rows)==3 and all(type(b) is bytes and digest(b)==d and (name,d)==pin
                               for (name,b,d),pin in zip(rows,rec.slots,strict=True)))
    return rows


def prove(field, docs, raw):
    check(type(raw) is bytes and 0<len(raw)<=32768)
    obj=json.loads(raw.decode("utf-8"),object_pairs_hook=unique)
    check(type(obj) is dict and set(obj)=={"value","citations"} and type(obj["citations"]) is list and
          len(obj["citations"])==3)
    refs=[]
    for i,r in enumerate(obj["citations"],1):
        check(type(r) is dict and set(r)=={"attachment","line","quote"} and type(r["attachment"]) is int
              and r["attachment"]==i and type(r["line"]) is int and type(r["quote"]) is str)
        refs.append({"attachment":i,"line":r["line"]})
    out=verify_answer(field,docs,{"value":obj["value"],"citations":refs},expected=3)
    check(out["status"]=="verified")
    for (_,body,_), src, claimed in zip(docs,out["citations"],obj["citations"],strict=True):
        check(body[src["byte_start"]:src["byte_end"]]==src["quote"].encode() and src["quote"]==claimed["quote"])
    return {"value":out["value"],"citations":out["citations"]}


_TABLE="native_review_original_locators"
_DDL=f"CREATE TABLE {_TABLE}(task TEXT PRIMARY KEY, binding TEXT NOT NULL, locators TEXT NOT NULL)"


def _binding(r):
    return digest(json.dumps((r.thread,r.task,r.request,r.question,r.slots),separators=(",",":"),
                             ensure_ascii=False).encode())


_TERMINAL_TABLE = "native_review_terminal_receipts"
_TERMINAL_DDL = ("CREATE TABLE native_review_terminal_receipts(task TEXT PRIMARY KEY, "
                 "binding TEXT NOT NULL, reason TEXT NOT NULL)")
_NO_ANSWER = {
    "deadline": "本次核对超时，未取得完整答复。没有可显示的答案，也不会自动重试。",
    "incomplete": "本次核对未取得可核对的完整答复。没有可显示的答案，也不会自动重试。",
}


def _terminal_schema(db):
    found = db.execute("SELECT type,sql FROM sqlite_schema WHERE tbl_name=? AND type!='index'",
                       (_TERMINAL_TABLE,)).fetchall()
    if not found:
        return False
    check(len(found) == 1 and tuple(found[0]) == ("table", _TERMINAL_DDL))
    return True


def _terminal_reason(db, r):
    if not _terminal_schema(db):
        return None
    row = db.execute("SELECT binding,reason FROM native_review_terminal_receipts WHERE task=?", (r.task,)).fetchone()
    if row is None:
        return None
    check(row[0] == _binding(r) and type(row[1]) is str and row[1] in _NO_ANSWER)
    return row[1]


def _save_terminal(db, r, reason):
    check(reason in _NO_ANSWER and _terminal_reason(db,r) is None)
    if not _terminal_schema(db):
        db.execute(_TERMINAL_DDL)
    db.execute("INSERT INTO native_review_terminal_receipts VALUES (?,?,?)", (r.task, _binding(r), reason))


@dataclass(frozen=True, repr=False)
class _NoAnswer:
    reason: str
    version: tuple


class _TerminalView:
    """An already-consented status only, not a source or transport lease."""
    def __init__(self, host, r):
        self.host, self.r = host, r

    def current(self):
        return self.host is not None and self.host._inspect() == self.r

    def close(self):
        self.host = None


def _schema(db):
    rows=db.execute("SELECT type,sql FROM sqlite_schema WHERE tbl_name=? AND type!='index'",(_TABLE,)).fetchall()
    if len(rows)==0:
        return False
    check(len(rows)==1 and tuple(rows[0])==("table",_DDL))
    return True


def saved(db,r):
    if not _schema(db):
        return None
    out=db.execute(f"SELECT binding, CASE WHEN length(locators)<=2048 THEN locators END FROM {_TABLE} WHERE task=?",
                   (r.task,)).fetchone()
    if out is None:
        return None
    check(out[0]==_binding(r) and type(out[1]) is str)
    rows=json.loads(out[1],object_pairs_hook=unique)
    check(type(rows) is list and len(rows)==3 and all(type(a) is list and len(a)==2 and
          type(a[0]) is int and 1<=a[0]<=32768 and type(a[1]) is str and
          re.fullmatch("[a-f0-9]{64}",a[1]) for a in rows))
    return rows


def store(db,r,proof):
    check(saved(db,r) is None)
    if not _schema(db):
        db.execute(_DDL)
    locators=[[s["line"],digest(s["quote"].encode())] for s in proof["citations"]]
    db.execute(f"INSERT INTO {_TABLE} VALUES(?,?,?)",(r.task,_binding(r),json.dumps(locators,separators=(",",":"))))


def recover(field,docs,locators):
    # Rebuild references only from physical lines; never ask a provider or trust an old answer.
    proposals=[]
    for slot,((_,raw,_),(line,quote_pin)) in enumerate(zip(docs,locators,strict=True),1):
        lines=raw.decode("utf-8-sig").split("\n")
        check(line<=len(lines))
        quote=lines[line-1].removesuffix("\r")
        check(digest(quote.encode())==quote_pin)
        proposals.append({"attachment":slot,"line":line,"quote":quote})
    # The same product parser must confirm literal agreement across every file.
    from attachment_answer_verifier import _candidate
    candidate=_candidate(field,docs)
    check(type(candidate) is dict and type(candidate.get("value")) is str)
    raw=json.dumps({"value":candidate["value"],"citations":proposals},ensure_ascii=False).encode()
    return prove(field,docs,raw)


# Native owner consent surface

_TITLE = "当前会话选定的三份 TXT 原件"
_MODEL = "本机隔离演练 · 无真实模型"
_NEW = ("候选处理会读取所列原件一次，收到候选后为核对原件再读一次。只在这个独立本地演练工作区"
        "保存原任务的核对位置（附件序号、行号和校验摘要）。不保存模型原话，不写入普通对话，不发送外网。")
_READ = ("仅读取并核对这批原件一次，用已保存的序号、行号和校验摘要查看原位置。"
         "不调用模型，不产生新核对，不重写记录或普通对话，不发送外网。")
_RESTART = "重启后须重新选中原批次并明确同意只读复核；不会继承本次授权，也不会重复推理。"


def _valid(r):
    import unicodedata
    return (type(r) is Receipt and all(type(x) is str and re.fullmatch("[0-9a-f]{32}",x)
              for x in (r.thread,r.task,r.request))
            and type(r.revision) is int and r.revision >= 0
            and type(r.generation) is str and bool(re.fullmatch("[0-9a-f]{32}|[0-9a-f]{64}",r.generation))
            and type(r.question) is str and 0 < len(r.question.encode("utf-8")) <= 4096
            and type(r.slots) is tuple and len(r.slots) == 3
            and all(type(x) is tuple and len(x) == 2 and type(x[0]) is str
                    and 0 < len(x[0]) <= 100 and x[0] == x[0].strip() and x[0].lower().endswith(".txt")
                    and "/" not in x[0] and "\\" not in x[0]
                    and not any(unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in x[0])
                    and type(x[1]) is str and re.fullmatch("[0-9a-f]{64}",x[1]) for x in r.slots))


def _pin(*v):
    return sha256(json.dumps(v,ensure_ascii=True,separators=(",",":")).encode("ascii")).hexdigest()


class _Lease:
    def __init__(self, owner, receipt, readback):
        self._owner, self._receipt, self._readback = owner, receipt, readback
        self._show_suggestions = False
        self._scope = OwnerScope(_pin(receipt.thread,receipt.task,receipt.request,receipt.slots),
                                 _pin(receipt.generation,receipt.revision,readback),
                                 _pin(receipt.request,receipt.question,receipt.slots))
        self._ticket = self._window = self._allow_button = None

    def close(self):
        """Idempotent. A stale panel cannot revoke its successor."""
        self._owner._close_lease(self)

    def current(self):
        """Metadata only; on the native UI thread, never a permit to read."""
        return self._owner._current(self)


class NativeAttachmentConsent:
    def __init__(self, app, inspect):
        import tkinter as tk
        from assistant_desktop import AssistantWindow
        if (current_thread() is not main_thread() or not isinstance(app,AssistantWindow)
                or type(app.root) is not tk.Tk or not callable(inspect)):
            raise ValueError("需要当前本机窗口。")
        # Do not infer authorization from this type check, the HTTP port, an
        # origin string or a caller-provided Receipt. The composition root's
        # read-only inspect is already bound to this exact view/service.
        self._app, self._inspect = ref(app), inspect
        self._thread, self._lock = current_thread(), RLock()
        self._active, self._review, self._closed = None, OwnerReview(), False

    def _live(self):
        if current_thread() is not self._thread or self._closed:
            return None
        try:
            app = self._app()
            if app is None or not app.root.winfo_viewable():
                return None
            r = self._inspect()
            return r if _valid(r) else None
        except Exception:
            return None

    def _current(self, lease):
        if current_thread() is not self._thread:
            return False
        r = self._live()
        with self._lock:
            if self._active is not lease or self._closed:
                return False
            if r != lease._receipt:
                self._review.observe(lease._ticket,None)
                return False
            return self._review.status_for(lease._ticket) in (
                ReviewStatus.REVIEW,ReviewStatus.ALLOWED,ReviewStatus.USED,ReviewStatus.RECHECKED)

    def open(self, receipt, on_allowed, *, readback=False, heldout=False):
        """Open a no-action-by-default native panel. Caller does not receive a grant."""
        import tkinter as tk
        from tkinter import ttk
        if current_thread() is not self._thread:
            return None
        if self._active is not None:
            self._active.close()
        r = self._live()
        if r is None or type(receipt) is not Receipt or r != receipt or not callable(on_allowed) or type(readback) is not bool or type(heldout) is not bool or (readback and heldout):
            return None
        lease = _Lease(self,r,readback)
        with self._lock:
            self._active = lease
            lease._ticket = self._review.begin(lease._scope)
        try:
            parent = self._app().root
            w = lease._window = tk.Toplevel(parent)
            w.title("只读复核原件位置" if readback else "核对这一批原件")
            w.transient(parent)
            panel = ttk.Frame(w,padding=16)
            panel.pack(fill="both",expand=True)
            def line(s):
                ttk.Label(panel,text=s,wraplength=440,justify="left").pack(fill="x",pady=(0,5))
            line(_TITLE)
            line("隔离评测 · 本机 Qwen3-4B Q4_K_M（须另行批准模型运行）" if heldout else _MODEL)
            for i,(name,sha) in enumerate(r.slots,1):
                line(f"原件 {i}：{name}" + (f" · SHA-256 {sha[:16]}" if heldout else ""))
            suggestion_var = suggestion_choice = None
            if heldout:
                line("本题：" + r.question)
                line("允许后只读这三份原件一次，向本次独立批准的本机评测模型发送此题和三份原文一次。收到候选后再读原件核对。")
                line("候选原文仅交给私有离线评分器；默认只显示核对过的原句。可选看模型建议，供你对照原文判断。不会写入普通聊天或导出。关闭后不能恢复建议，也不会重试。")
                suggestion_var = tk.BooleanVar(w, value=False)
                suggestion_choice = ttk.Checkbutton(panel, text="同时查看待核对的模型建议", variable=suggestion_var)
                suggestion_choice.pack(anchor="w")
                line("请求已发送但未取得完整答复时，只在这个隔离工作区保存本批次的失败状态。重开此批可查看，不再读取原文或重新发送。")
                line("发送前取消可阻止发送；发送后无法收回已传给本机模型的原件。已记录的私有评测不会因关闭卡片而删除。")
            else:
                line(_READ if readback else _NEW)
                line(_RESTART)
            detail = tk.StringVar(w,value="尚未授权。")
            ttk.Label(panel,textvariable=detail,wraplength=440).pack(fill="x",pady=4)
            actions=ttk.Frame(panel)
            actions.pack(fill="x")
            cancel = ttk.Button(actions,text="取消",command=lease.close)
            cancel.pack(side="left")
            def allowed():
                # The ticket is issued to the callback only *after* a fresh
                # authoritative snapshot and only on this native UI thread.
                if not self._current(lease) or not self._review.allow_once(lease._ticket,lease._scope):
                    detail.set("无法再核对原批次或设置，本次未授权。")
                    return
                # This grants a presentation choice, never another read or request.
                if suggestion_choice is not None:
                    lease._show_suggestions = suggestion_var.get() is True
                    suggestion_choice.state(["disabled"])
                lease._allow_button.state(["disabled"])
                detail.set("已允许本次只读复核。" if readback else "已允许本批次的一次处理和一次复核。")
                try:
                    on_allowed(lease._ticket)
                except Exception:
                    lease.close()
            lease._allow_button = ttk.Button(actions,text="允许本题本机推理一次" if heldout else "只读复核一次" if readback else "仅允许本次核对",command=allowed)
            lease._allow_button.pack(side="right")
            w.protocol("WM_DELETE_WINDOW",lease.close)
            w.bind("<Escape>",lambda _: (lease.close(),"break")[-1])
            # Destroy/withdraw the panel or withdraw its transient parent: no
            # delayed worker can retain a lease for a hidden/destroyed review.
            w.bind("<Destroy>",lambda e:self._retire(lease) if e.widget is w else None)
            w.bind("<Unmap>",lambda e:self._retire(lease) if e.widget is w else None)
            cancel.focus_set()
            return lease
        except Exception:
            lease.close()
            return None

    def _retire(self,lease):
        with self._lock:
            if self._active is not lease:
                return
            self._review.cancel(lease._ticket)
        # A Tk owner withdrawal must erase the matching already-painted card
        # before the button/window callback returns. Never erase a newer lease.
        if current_thread() is self._thread:
            entry = getattr(self._app(), "_native_attachment_review_entry", None)
            if entry is not None:
                entry.revoke(lease)

    def _close_lease(self,lease):
        self._retire(lease)
        if current_thread() is not self._thread:
            return  # revocation is immediate; only the UI thread touches Tcl
        with self._lock:
            if self._active is lease:
                self._active=None
        w,lease._window=lease._window,None
        lease._allow_button=None
        if w is not None:
            from tkinter import TclError
            try:
                if w.winfo_exists():
                    w.destroy()
            except TclError:
                pass

    def _advance(self, ticket, receipt, method, *, readback):
        # Workers cannot read widgets. Their host separately checks the
        # authoritative DB receipt inside the source-read transaction. Host
        # selection/config invalidation must retire the lease synchronously.
        with self._lock:
            lease=self._active
            if (self._closed or not lease or ticket is None or ticket is not lease._ticket
                    or readback is not lease._readback):
                return False
            if type(receipt) is not Receipt or receipt != lease._receipt:
                self._review.observe(ticket,None)
                return False
            return method(ticket,lease._scope)

    def consume(self,ticket,receipt):
        return self._advance(ticket,receipt,self._review.consume,readback=False)

    def _suggestions_allowed(self, ticket):
        # Only on the Tk thread at final display, under the existing scope checks.
        if current_thread() is not self._thread:
            return False
        with self._lock:
            return (self._active is not None and ticket is self._active._ticket and
                    self._active._show_suggestions is True and
                    self._review.status_for(ticket) is ReviewStatus.RECHECKED)

    def _dispatch_current(self,ticket,receipt):
        # Worker-side metadata check only. The host serializes the unique
        # commitment at the already verified transport's last pre-POST edge.
        with self._lock:
            lease=self._active
            return (not self._closed and lease is not None and not lease._readback
                    and ticket is lease._ticket and type(receipt) is Receipt and receipt==lease._receipt
                    and self._review.status_for(ticket) is ReviewStatus.USED
                    and self._review.still_current(ticket,lease._scope))

    def consume_verification(self,ticket,receipt):
        return self._advance(ticket,receipt,self._review.consume_verification,readback=False)

    def consume_readback(self,ticket,receipt):
        return self._advance(ticket,receipt,self._review.consume,readback=True)

    def still_current(self,ticket,receipt):
        """Only authorize final native display, after all required reads."""
        if current_thread() is not self._thread:
            return False
        lease=self._active
        if lease is None or ticket is not lease._ticket or not self._current(lease):
            return False
        with self._lock:
            if self._review.status_for(ticket) is not (ReviewStatus.USED if lease._readback else ReviewStatus.RECHECKED):
                return False
            return self._advance(ticket,receipt,self._review.still_current,readback=lease._readback)

    def close(self):
        # Must be called on the Tk thread when the host closes, before worker
        # teardown. After this no new ticket can be opened in the same owner.
        with self._lock:
            self._closed=True
            lease=self._active
        if lease is not None:
            lease.close()
        if current_thread() is self._thread:
            self._inspect=None


# Ordinary attachment-card entry and invalidation

def install_entry(app, host):
    """Attach to this window once. Never acquire authority from a port or URL."""
    from assistant_desktop import AssistantWindow
    if (current_thread() is not main_thread() or not isinstance(app, AssistantWindow)
            or getattr(app, "_native_attachment_review_entry", None) is not None
            or getattr(app, "_attachment_card_invalidation", None) is not None
            or host is None or not callable(getattr(host, "owns", None))
            or not callable(getattr(host, "open", None))):
        return None
    try:
        if host.owns(app) is not True or not app.root.winfo_exists():
            return None
    except Exception:
        return None
    entry = _CardEntry(app, host)
    app._native_attachment_review_entry = entry
    return entry


class _CardEntry:
    def __init__(self, app, host):
        self._app, self._host = app, host
        self._lease = self._scope = self._timer = None
        self._closed = self._opening = False
        from tkinter import ttk
        self.button = ttk.Button(app.attachment_picker_bar, text="核对本批原件…", command=self._invoke)
        # The ordinary responsive picker uses rows 0 and 1. Never displace
        # the user's selector or their normal 查看结果 action on a narrow view.
        app._attachment_card_invalidation = self._card_will_change
        self._bindings = (
            (app.root, "<Unmap>", app.root.bind("<Unmap>", self._unmapped, add="+")),
            (app.tabs, "<<NotebookTabChanged>>", app.tabs.bind("<<NotebookTabChanged>>", self._selection_event, add="+")),
            (app.root, "<Destroy>", app.root.bind("<Destroy>", self._destroyed, add="+")),
            (app.attachment_tray, "<Unmap>", app.attachment_tray.bind("<Unmap>", self._unmapped, add="+")),
            (app.attachment_choice, "<<ComboboxSelected>>",
             app.attachment_choice.bind("<<ComboboxSelected>>", self._selection_event, add="+")),
        )
        self._refresh()
        self._timer = app.root.after(150, self._tick)

    def _selected(self):
        app = self._app
        if (not app.attachment_history_open or app.attachment_history_phase != "ready"
                or not app.chat_id):
            return None
        i = app.attachment_choice.current()
        if 0 <= i < len(app.attachment_history_rows):
            task, state = app.attachment_history_rows[i]
            if state == "complete":
                return (app.chat_id, task, app.attachment_card_revision, app._attachment_selection_revision)
        return None

    def _visible(self):
        app = self._app
        return str(app.tabs.select()) == str(app.chat_tab) and app.attachment_picker_bar.winfo_viewable()

    def _owns(self):
        try:
            return self._host.owns(self._app) is True
        except Exception:
            return False

    def _retire(self, *, clear=True):
        lease, self._lease = self._lease, None
        old, self._scope = self._scope, None
        if lease is not None:
            try:
                lease.close()  # exact ticket only; not a global host shutdown
            except Exception:
                pass  # never show host diagnostics or leave text on a failed close
            finally:
                if clear and old is not None and self._selected() == old:
                    self._app.reset_attachment_card()

    def revoke(self, lease=None):
        """UI-wide withdrawal or exact lease notification, always on the Tk thread."""
        if (not self._closed and current_thread() is main_thread()
                and (lease is None or self._lease is lease)):
            self._retire()
            self._refresh()

    def _refresh(self):
        if self._closed:
            return
        app = self._app
        selected = self._selected()
        visible = self._visible()
        if self._lease is not None:
            try:
                live = visible and selected == self._scope and self._lease.current() is True
            except Exception:
                live = False
            if not live:
                self._retire()
                selected = self._selected()
        if visible and selected is not None:
            if not self.button.winfo_manager():
                self.button.grid(row=2, column=0, columnspan=2, sticky="w", pady=(3, 0))
            text = "结束本次核对" if self._lease is not None else "核对本批原件…"
            if self.button.cget("text") != text:
                self.button.configure(text=text)
        elif self.button.winfo_manager():
            self.button.grid_remove()

    def _tick(self):
        self._timer = None
        self._refresh()
        if not self._closed:
            self._timer = self._app.root.after(150, self._tick)

    def _invoke(self):
        if self._closed or self._opening:
            return
        if self._lease is not None:
            self.revoke()
            return  # never turn a withdrawal into another request
        app = self._app
        if not self._visible() or not self.button.winfo_viewable() or self._selected() is None or not self._owns():
            return
        # Invalidate older ordinary asynchronous reads before presenting this
        # new decision, even when two visits select the same thread and batch.
        app.reset_attachment_card()
        selected = self._selected()
        if selected is None:
            return
        self._opening = True
        try:
            lease = self._host.open(app, *selected[:3])
        except Exception:
            lease = None
        finally:
            self._opening = False
        if (self._closed or selected != self._selected() or not self._visible() or not self.button.winfo_viewable()
                or not self._owns()):
            if lease is not None:
                lease.close()
            return
        if lease is None:
            app.status.set("本次未能打开核对，请重新确认当前所选批次。")
        else:
            self._scope, self._lease = selected, lease
        self._refresh()

    def _selection_event(self, _event):
        if not self._closed and self._opening and not self._visible():
            self._app.reset_attachment_card()
        self._refresh()

    def _unmapped(self, event):
        if not self._closed and event.widget in (self._app.attachment_tray, self._app.root):
            if self._opening:
                self._app.reset_attachment_card()
            self._retire()

    def _card_will_change(self):
        if not self._closed:
            self._retire(clear=False)  # the ordinary caller immediately repaints

    def _destroyed(self, event):
        if not self._closed and event.widget is self._app.root:
            self._close(destroying=True)

    def close(self):
        if not self._closed and current_thread() is main_thread():
            self._close(destroying=False)

    def _close(self, *, destroying):
        self._closed = True
        self._retire(clear=not destroying)
        app = self._app
        if self._timer is not None:
            app.root.after_cancel(self._timer)
            self._timer = None
        if not destroying:
            for widget, name, token in self._bindings:
                widget.unbind(name, token)
            self.button.destroy()
        if getattr(app, "_native_attachment_review_entry", None) is self:
            app._native_attachment_review_entry = None
        if getattr(app, "_attachment_card_invalidation", None) == self._card_will_change:
            app._attachment_card_invalidation = None
        self._bindings = ()
        self._app = self._host = self.button = None


# Isolated owned-service evaluation host

def isolated(parent_fd=None):
    try:
        if sys.platform!="linux" or {line.partition(":")[0].strip() for line in
                Path("/proc/net/dev").read_text().splitlines()[2:]}!={"lo"}:
            return False
        if parent_fd is None:
            return os.readlink("/proc/self/ns/net")!=os.readlink("/proc/1/ns/net")
        import fcntl
        # Kernel nsfs NS_GET_NSTYPE: a regular file, pipe or other namespace cannot substitute.
        if type(parent_fd) is not int or fcntl.ioctl(parent_fd,0xb703,0)!=0x40000000:
            return False
        old,here=os.fstat(parent_fd),os.stat("/proc/self/ns/net")
        return (old.st_dev,old.st_ino)!=(here.st_dev,here.st_ino)
    except (OSError,ValueError):
        return False


def identity(p, *, directory=False):
    st=p.lstat()
    check((stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink==1)
          and st.st_uid==os.geteuid() and not st.st_mode&0o077 and p==p.resolve(strict=True))
    return st.st_dev,st.st_ino


def _literal_excerpt(quote, value):
    """Copy a complete literal span from *this* source; don't invent or repair a value."""
    # Avoid extracting an ASCII identifier/number fragment such as 20 from
    # 120, A7 from A7b or 5 from -5/5.4. The full line remains available
    # when this conservative check rejects a legitimate span. A word-boundary
    # check cannot establish relevance, truth, completeness, or agreement.
    import unicodedata
    def joined(ch):
        return ch.isascii() and (ch.isalnum() or ch == "_")
    def adjacent(s, i):
        return s[i] if 0 <= i < len(s) else ""
    for m in re.finditer(re.escape(value),quote):
        start,end=m.span()
        left,right=adjacent(quote,start-1),adjacent(quote,end)
        if (left and ((joined(left) and joined(value[0])) or
                      (value[0].isdigit() and (left in "+-−" or
                        left in ".," and adjacent(quote,start-2).isdigit())))):
            continue
        if right and ((joined(right) and joined(value[-1])) or
                      (value[-1].isdigit() and right in ".," and adjacent(quote,end+1).isdigit())):
            continue
        if any(unicodedata.category(c).startswith("M") for c in (right,) if c):
            continue
        return quote[start:end]
    return None


def _suggestion_header(raw, lines, *, missing):
    """Only for a separately chosen *non-authoritative* candidate presentation.
    The supervisor checked the complete ordered source set, strict response
    grammar and locators. Re-bind every proposed value to the independently
    reopened source lines in the current receipt. No I/O, model, or actions.
    Never present a model-selected value as independently answering the question.
    """
    plain=("source_lines_only" if lines else "withheld",None)
    try:
        doc=json.loads(raw.decode("utf-8","strict"),object_pairs_hook=unique)
        check(type(doc) is dict and doc.keys()=={"status","claims"})
        status,claims=doc["status"],doc["claims"]
        if missing and not lines and status=="missing" and claims==[]:
            return "candidate_insufficient",("模型未能给出有出处的答案。\n"
                "这不证明三份材料里没有答案。可以查看原件，或把问题限定到具体对象、日期或字段。")
        check(lines and status in ("answer","conflict") and type(claims) is list and
              (2 if status=="conflict" else 1)<=len(claims)<=8)
        by_ref={(slot,line):quote for slot,line,_name,_sha,quote in lines}
        used=set()
        suggestions=[]
        values=set()
        for claim in claims:
            check(type(claim) is dict and claim.keys()=={"value","citations"})
            value,refs=claim["value"],claim["citations"]
            check(type(value) is str and 0<len(value.encode())<=256 and value==value.strip() and
                  value.isprintable() and value not in values and type(refs) is list and 1<=len(refs)<=8)
            values.add(value)
            locations=[]; found=None
            for ref in refs:
                check(type(ref) is dict and ref.keys()=={"slot","line"})
                key=(ref["slot"],ref["line"])
                check(all(type(x) is int for x in key) and key in by_ref and key not in locations)
                locations.append(key)
                literal=_literal_excerpt(by_ref[key],value)
                if literal is not None:
                    found=literal
            check(found is not None)
            used.update(locations)
            source="、".join(f"附件 {slot} 第 {line} 行" for slot,line in locations)
            suggestions.append(f"「{found}」 · {source}")
        check(used==set(by_ref))
        intro=("模型建议（待核对）" if status=="answer" else
               "模型列出不同的候选值（未确认是同一对象的冲突，未代选）")
        return ("candidate_answer" if status=="answer" else "candidate_conflict",
                "\n".join([intro,*suggestions,
                "已核对引文和候选值的原文位置，未核实模型是否答对或引全。请对照上下文："]))
    except (ValueError,TypeError,KeyError,IndexError,RecursionError):
        return plain


@dataclass(frozen=True, repr=False)
class EvaluationObservation:
    """Private supervisor result only. Never serialized by ordinary chat or export."""
    registration: Receipt
    raw: bytes
    projected: tuple
    card: str
    display_kind: str


class OwnedEvaluation:
    """New private workspace only. The trusted QA process may restart its own service here.
    No arbitrary DB path, env var, user-supplied endpoint, or package/provider auto-selection.
    """
    def __init__(self, field, manifest, exchange, *, parent_netns_fd=None):
        check(isolated(parent_netns_fd) and current_thread() is main_thread())
        question_for(field)
        check(type(manifest) is tuple and len(manifest)==3 and all(type(s) is tuple and len(s)==2 and
              type(s[0]) is str and re.fullmatch(r"[^/\\\x00-\x1f\x7f]{1,96}\.txt",s[0],re.I)
              and type(s[1]) is str and re.fullmatch("[a-f0-9]{64}",s[1]) for s in manifest) and callable(exchange))
        self._parent=None if parent_netns_fd is None else os.dup(parent_netns_fd)
        self._tmp=tempfile.TemporaryDirectory(prefix="owned-review-")
        root=Path(self._tmp.name).resolve()
        self._dir=identity(root,directory=True)
        self.database=root/"assistant.sqlite"
        self._db_id=None
        self._field,self._manifest,self._exchange=field,manifest,exchange
        self._question=self._project=self._observation=None
        self._spent=False
        self._host=None
        self._ended=False
        self._started=False

    @classmethod
    def _from_heldout(cls, question, manifest, originals, exchange, project, *, parent_netns_fd):
        # Trusted same-process composition only. No ordinary setting, endpoint,
        # CLI plugin/import, provider discovery, or caller-selectable database.
        # The evidence supervisor also binds a separately approved live process
        # and frozen requests. This private method is not a Python sandbox.
        check(type(question) is str and question==question.strip() and
              0<len(question.encode("utf-8"))<=4096 and question.isprintable() and
              type(parent_netns_fd) is int and callable(project))
        check(type(originals) is tuple and len(originals)==3 and all(type(body) is bytes and
              0<len(body)<=8192 and digest(body)==pin[1] for body,pin in zip(originals,manifest,strict=True)))
        instance=cls("heldout",manifest,exchange,parent_netns_fd=parent_netns_fd)
        instance._fixture=originals
        instance._question,instance._project=question,project
        return instance

    def take_observation(self):
        # The invocation owner, not the HTTP service, receives this once.
        check(self._question is not None and current_thread() is main_thread())
        value,self._observation=self._observation,None
        return value

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self._ended=True
        if self._host:
            self._host.close()
        self._observation=None
        self._tmp.cleanup()
        if self._parent is not None:
            os.close(self._parent)
            self._parent=None

    def admit(self, db):
        check(isolated(self._parent) and current_thread() is main_thread() and not self._ended and self._host is None and
              db==self.database and identity(db.parent,directory=True)==self._dir)
        if self._db_id is None:
            check(not self._started and not any(db.parent.iterdir()))
        else:
            check(identity(db)==self._db_id)
        self._started=True

    def mount(self, backend, app):
        check(self._started and self._host is None and backend.server is not None and not backend.finished.is_set())
        stamp=identity(self.database)
        check(self._db_id in (None,stamp))
        self._db_id=stamp
        self._host=host=_Host(self,backend,app)
        return host


class _Host:
    def __init__(self,approval,backend,app):
        self._launch,self._backend,self._app=approval,backend,app
        self._server=backend.server
        self._wb=self._server.workbench
        self._epoch=uuid4().hex
        self._closed=False
        self._pending=None
        self._lock=Lock()
        check(self._wb.db_path==approval.database and self._wb.model is None and
              self._server.server_address[0]=="127.0.0.1" and self._server.server_port==app.api.port
              and not hasattr(self._server,"desktop_outbound_owner"))
        self._owner=NativeAttachmentConsent(app,self._inspect)
        self._seed_button=None
        if approval._question is not None:
            from tkinter import ttk
            self._seed_button=ttk.Button(app.attachment_bar,text="载入本题草稿（3 份）",command=self._seed)
            self._seed_button.pack(side="left",padx=4)

    def _seed(self):
        # This only stages the already frozen, public synthetic question and
        # bytes. File selection, registration, send and native model consent
        # stay separate. Do not replace anyone's existing draft.
        from assistant_desktop import BASE, ChatAttachment, row_id
        a=self._app
        if not self.owns(a) or self._launch._spent or a.active or a.compose.get("1.0","end-1c").strip():
            return
        def fill():
            if (not self.owns(a) or not a.chat_id or a.attachment_drafts.get(a.chat_id)
                    or a.compose.get("1.0","end-1c").strip()):return
            a.attachment_drafts[a.chat_id]=tuple(ChatAttachment(f"frozen-slot:{i}",name,body,sha)
                for i,((name,sha),body) in enumerate(zip(self._launch._manifest,self._launch._fixture,strict=True),1))
            a.compose.insert("1.0",self._launch._question)
            a._paint_chat_attachments()
            a.status.set("本题原件已加入草稿，尚未发送。发送后请打开本会话附件记录，另行批准本机评测。")
            self._seed_button.state(["disabled"])
        if a.chat_id:
            fill()
        else:
            def created(doc):
                if not self.owns(a) or a.chat_id:return
                a.activate(row_id(doc.get("thread",doc)))
                fill()
                a.refresh()
            a.run("create",lambda:a.api.request(BASE+"/threads",{"title":"隔离附件评测"}),created)


    def _alive(self):
        try:
            return (not self._closed and not self._launch._ended and self._backend.worker.is_alive() and
                    not self._backend.finished.is_set() and self._backend.server is self._server and
                    self._server.workbench is self._wb and self._wb.db_path==self._launch.database and
                    identity(self._launch.database)==self._launch._db_id and
                    identity(self._launch.database.parent,directory=True)==self._launch._dir and isolated(self._launch._parent))
        except (OSError,ValueError):
            return False

    def owns(self,app):
        return (current_thread() is main_thread() and app is self._app and self._alive()
                and self._server.server_port==app.api.port)

    def _expected(self,thread,task,revision):
        return receipt(self._wb,thread,task,revision,self._epoch,self._launch._field,self._launch._manifest,
                       frozen_question=self._launch._question)

    def _inspect(self):
        app=self._app
        if not self.owns(app):
            return None
        try:
            i=app.attachment_choice.current()
            if not (app.chat_id and app.attachment_history_open and 0<=i<len(app.attachment_history_rows)):
                return None
            t,state=app.attachment_history_rows[i]
            if state!="complete":
                return None
            with self._immediate(write=False):
                return self._expected(app.chat_id,t,app.attachment_card_revision)
        except (ValueError,sqlite3.Error,KeyError,TypeError,RecursionError):
            return None

    def _require(self,r):
        check(self._alive() and self._expected(r.thread,r.task,r.revision)==r)

    def _version(self):
        db=self._wb.db
        return db.total_changes,db.execute("PRAGMA data_version").fetchone()[0]

    def _prepare(self,ticket,r,readback):
        try:
            w, owner, launch=self._wb,self._owner,self._launch
            with snapshot(w):
                self._require(r)
                loc=saved(w.db,r)
                check((loc is not None)==readback)
                allow=owner.consume_readback if readback else owner.consume
                check(allow(ticket,r))
                docs=originals(w,r)
                version=self._version()
            if launch._question is not None:
                check(not readback)
                with self._lock:
                    check(self._active is ticket and not launch._spent and not self._closed)
                    launch._spent=True  # one provider attempt even on exception, withdrawal or restart
                sent=False
                retired=False
                def claim_send():
                    nonlocal sent
                    try:
                        # Native cancellation can happen while process/peer
                        # identification is still running; do not release any
                        # HTTP body until this one-use commitment succeeds.
                        with snapshot(w):
                            self._require(r)
                            check(self._version()==version)  # no intervening source writes since approved read
                            with self._lock:
                                if (retired or sent or self._active is not ticket or
                                        not owner._dispatch_current(ticket,r)):return False
                                sent=True
                                return True
                    except (ValueError,sqlite3.Error,TypeError,KeyError):
                        return False
                try:
                    raw=launch._exchange(CandidateInput("",r.question,docs,claim_send))
                except (SubmittedResponseDeadline, SubmittedResponseIncomplete) as exc:
                    # A disconnected worker or generic clock outside the send
                    # boundary is not evidence of a post-send model timeout.
                    check(sent)
                    return _NoAnswer("deadline" if type(exc) is SubmittedResponseDeadline else "incomplete",version)
                finally:
                    with self._lock:
                        retired=True
                check(sent)
                # Keep exact valid UTF-8 bytes even for malformed JSON/incorrect answers.
                check(type(raw) is bytes and len(raw)<=16384)
                text=raw.decode("utf-8","strict")
                with snapshot(w):
                    self._require(r)
                    check(owner.consume_verification(ticket,r))
                    after=originals(w,r)
                    check(docs==after and saved(w.db,r) is None)
                    version=self._version()
                try:
                    proposed=launch._project(r,after,text)
                    # A bad/unrenderable projection does not erase the private
                    # raw reply; these are two distinct observations.
                    missing = proposed is None  # verified originals + explicit no-citation response only
                    if missing:
                        proposed = ()
                    check(type(proposed) is tuple and len(proposed)<=32)
                    locations=[]; rendered=[]
                    for item in proposed:
                        check(type(item) is tuple and len(item)==2)
                        slot,line=item
                        check(type(slot) is int and 1<=slot<=3 and type(line) is int and line>=1)
                        name,body,sha=after[slot-1]
                        lines=body.decode("utf-8","strict").removesuffix("\n").split("\n")
                        check(line<=len(lines))
                        excerpt=lines[line-1]
                        check(excerpt and len(excerpt.encode())<=1024 and excerpt.isprintable() and item not in locations)
                        locations.append(item); rendered.append((slot,line,name,sha,excerpt))
                    proof=(raw,tuple(rendered),missing)
                except (ValueError,TypeError,KeyError,IndexError,RecursionError):
                    proof=(raw,(),False)  # do not publish even a valid partial prefix
            elif readback:
                proof=recover(launch._field,docs,loc)
            else:
                raw=launch._exchange(CandidateInput(launch._field,r.question,docs))
                with snapshot(w):
                    self._require(r)
                    check(owner.consume_verification(ticket,r))
                    after=originals(w,r)
                    check(docs==after and saved(w.db,r) is None)
                    proof=prove(launch._field,after,raw)
                    version=self._version()
            handle=object()
            with self._lock:
                check(self._alive() and self._active is ticket)
                self._pending=(handle,ticket,r,proof,version,readback)
            return handle  # never enqueue original/proposal/result bytes in GUI callback
        except Exception:
            return None

    @contextmanager
    def _immediate(self, *, write=True):
        # UI must never wait behind a workbench worker or a SQLite writer.
        # The shared connection's exact original timeout is restored under
        # its existing connection lock on every path; no journal/config change.
        w=self._wb
        check(w.lock.acquire(blocking=False))
        try:
            prior=w.db.execute("PRAGMA busy_timeout").fetchone()[0]
            try:
                w.db.execute("PRAGMA busy_timeout=0")
                with snapshot(w,write=write):
                    yield
            finally:
                w.db.execute(f"PRAGMA busy_timeout={int(prior)}")
        finally:
            w.lock.release()

    def _deliver(self,handle,ticket,r):
        with self._lock:
            row=self._pending
            if row is None or row[0] is not handle or row[1] is not ticket:
                return False
            self._pending=None
        try:
            _,_,_,proof,version,readback=row
            check(self._inspect()==r and self._owner.still_current(ticket,r))
            if self._launch._question is not None:
                # No private candidate, score or excerpt is written to the DB.
                with self._immediate(write=False):
                    self._require(r)
                    check(self._version()==version)
                check(self._inspect()==r and self._owner.still_current(ticket,r))
                raw,lines,missing=proof
                card=("只核实了以下原件行的位置；未核实模型结论、完整性或是否存在冲突。" if lines else
                      "未显示模型结论：没有可独立核实并展示的原件引用。")
                kind="source_lines_only" if lines else "withheld"
                if self._owner._suggestions_allowed(ticket):
                    kind,prefix=_suggestion_header(raw,lines,missing=missing)
                    if prefix is not None:
                        card=prefix
                card+="".join(f"\n附件 {slot} · {name} · 第 {line} 行：{quote}"
                              for slot,line,name,_sha,quote in lines)
                check(self._app.attachment_card.winfo_viewable())
                self._app._card_text(card)
                shown=self._app.attachment_card.get("1.0","end-1c")
                check(shown==card and self._app.attachment_card.winfo_viewable())
                self._launch._observation=EvaluationObservation(r,raw,lines,shown,kind)
                return True
            with self._immediate(write=not readback):
                self._require(r)
                check(self._version()==version)
                loc=saved(self._wb.db,r)
                check((loc is not None)==readback)
                if not readback:
                    store(self._wb.db,r,proof)
            check(self._inspect()==r and self._owner.still_current(ticket,r))
            first="已核对保存的原文位置" if readback else "已核对三份原文并保存位置"
            lines=[f"{first} · {self._launch._field}：{proof['value']}"]
            for c in proof["citations"]:
                lines.append(f"附件 {c['attachment']} · {c['filename']} · 第 {c['line']} 行：{c['quote']}")
            self._app._card_text("\n".join(lines))
            return True
        except (ValueError,sqlite3.Error,KeyError,TypeError,RecursionError):
            return False

    def _finish_no_answer(self, ticket, r, terminal):
        # UI thread: commit a fixed failure code only while the original
        # selection AND the original consent (USED, not RECHECKED) are live.
        # No new access to the source bodies and no successful observation.
        try:
            check(self._inspect()==r and self._owner._dispatch_current(ticket,r))
            with self._immediate(write=True):
                self._require(r)
                check(self._version()==terminal.version and self._owner._dispatch_current(ticket,r))
                check(saved(self._wb.db,r) is None)
                _save_terminal(self._wb.db,r,terminal.reason)
            check(self._inspect()==r and self._owner._dispatch_current(ticket,r))
            self._app._card_text(_NO_ANSWER[terminal.reason])
            self._app.status.set("本批核对已结束，可重开查看本次状态。")
            return True
        except (ValueError,sqlite3.Error,KeyError,TypeError,RecursionError):
            return False

    def open(self,app,thread,task,revision):
        if not self.owns(app):
            return None
        r=self._inspect()
        if r is None or (r.thread,r.task,r.revision)!=(thread,task,revision):
            return None
        try:
            with self._immediate(write=False):
                self._require(r)
                reason=_terminal_reason(self._wb.db,r) if self._launch._question is not None else None
                readback=saved(self._wb.db,r) is not None
            if reason is not None:
                check(not readback and self._inspect()==r)
                app._card_text(_NO_ANSWER[reason])
                app.status.set("显示本批上次核对的状态；未重读原文或重试。")
                return _TerminalView(self,r)
            if self._launch._question is not None and self._launch._spent:
                return None
        except (ValueError,sqlite3.Error,KeyError,TypeError,RecursionError):
            return None
        with self._lock:
            self._pending=self._active=None
        def allowed(ticket):
            if self._inspect()!=r:
                lease.close()
                return
            with self._lock:
                self._active=ticket
            def finish(handle):
                if type(handle) is _NoAnswer:
                    if not self._finish_no_answer(ticket,r,handle) and lease.current() and self._inspect()==r:
                        app.status.set("本次未取得可核对的结果或状态回执，未重试。")
                    return
                if self._deliver(handle,ticket,r):
                    app.status.set("已记录私有评测，未发布模型判断。关闭本窗口可继续下一题。"
                                   if self._launch._question is not None else "已从原会话核对三份附件。")
                elif lease.current() and self._inspect()==r:
                    app.status.set("本次未能核对结果，未显示答案或重试。")
            if not app.run(("owned-attachment-review",thread,task,revision),lambda:self._prepare(ticket,r,readback),
                           finish,on_error=lambda _:finish(None)):
                lease.close()
        lease=self._owner.open(r,allowed,readback=readback,heldout=self._launch._question is not None)
        return lease

    def close(self):
        if self._closed:
            return
        self._closed=True
        self._owner.close()
        if self._seed_button is not None:
            self._seed_button.destroy()
            self._seed_button=None
        with self._lock:
            self._pending=self._active=None
        self._launch._host=None
