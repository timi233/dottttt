"""Native window for an existing enrolled conversation's metadata-only scope.

No launcher hook, listener, credential, pairing, message permission, or model.
Only the exact enrolled owner's review/grant methods can change the scope.
"""
from threading import current_thread, main_thread
from time import monotonic
import tkinter as tk
from tkinter import ttk
from unicodedata import category
from weakref import WeakKeyDictionary

from mobile_enrolled_conversation_scope import (
    EnrolledConversationGrant, EnrolledConversationReview, _EnrolledConversationOwner, _thread_id,
)
from mobile_pairing_owner import PairedPhone


_OPEN = WeakKeyDictionary()  # Main-thread window ownership, not a grant cache.
_TICK_MS = 150
_REVIEW_SECONDS = 60


def _same_selection(predicate, phone, thread):
    try:
        return predicate(phone, thread) is True
    except Exception:
        return False


def _title_is_displayable(title):
    return (type(title) is str and 1 <= len(title) <= 256 and bool(title.strip())
            and all(category(ch)[0] != "C" and (not ch.isspace() or ch == " ") for ch in title))


def _pending(owner, review):
    # Only native memory, under its existing lifetime lock; do not re-preview
    # the SQLite row here, which would supersede the comparison being shown.
    with owner._pairing._lock:
        return owner._local() and not owner._closed and owner._shown is review


def _discard(owner, review):
    # The enrolled owner has no public decline. Retire exactly this in-memory
    # comparison on the owner thread, without touching an existing grant/DB.
    with owner._pairing._lock:
        if owner._local() and owner._shown is review:
            owner._shown = None


def _current(parent, owner, review, predicate, expiry):
    try:
        return (monotonic() < expiry and parent.winfo_viewable()
                and _same_selection(predicate, review.phone, review.thread)
                and monotonic() < expiry and _pending(owner, review))
    except (tk.TclError, RuntimeError):
        return False


class _EnrolledShareWindow:
    def __init__(self, parent, owner, review, selection_current, on_result):
        self._parent, self._owner, self._review = parent, owner, review
        self._selected, self._result = selection_current, on_result
        self._expiry, self._timer = monotonic() + _REVIEW_SECONDS, None
        self.window, self.closed = None, False

    def open(self):
        win = self.window = tk.Toplevel(self._parent)
        win.withdraw()
        win.title("共享会话连接状态")
        win.transient(self._parent)
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Destroy>", self._destroyed, add="+")
        win.bind("<Unmap>", self._unmapped, add="+")
        win.bind("<Escape>", self._escape, add="+")
        self._layout()
        if self._refresh():
            win.deiconify()
            self._decline.focus_set()

    def _layout(self):
        win, review = self.window, self._review
        body = ttk.Frame(win, padding=(20, 16))
        body.pack(fill="both", expand=True)
        wrap = max(220, min(450, win.winfo_screenwidth() - 100))
        ttk.Label(body, text="共享会话连接状态？", font=("TkDefaultFont", 16, "bold")).pack(anchor="w")
        ttk.Label(body, text="配对不会自动共享会话，也不代表手机现在在线。",
                  wraplength=wrap, justify="left").pack(anchor="w", pady=(4, 10))
        fields = ttk.LabelFrame(body, text="核对这台手机和当前会话", padding=(10, 7))
        fields.pack(fill="x", pady=(0, 9))
        self._device = ttk.Label(fields, text=review.phone.label, wraplength=wrap - 20, justify="left")
        self._device.pack(anchor="w")
        self._thread_title = ttk.Label(fields, text="当前会话：" + review.title,
                                       wraplength=wrap - 20, justify="left")
        self._thread_title.pack(anchor="w", pady=(4, 0))
        ttk.Label(fields, text="会话尾号：" + review.thread[-8:]).pack(anchor="w")
        limits = ttk.LabelFrame(body, text="本次允许什么", padding=(10, 7))
        limits.pack(fill="x")
        ttk.Label(limits, text="仅共享这个会话的连接状态、编号和到期时间。最长 2 分钟。",
                  wraplength=wrap - 20, justify="left").pack(anchor="w")
        self._excluded = ttk.Label(limits,
            text="不开放：手机发消息、读取回复、聊天原文、附件、记忆和其他会话。",
            wraplength=wrap - 20, justify="left")
        self._excluded.pack(anchor="w", pady=(5, 0))
        self._remaining = ttk.Label(body)
        self._remaining.pack(anchor="w", pady=(8, 0))

        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(8, 0))
        self._decline = ttk.Button(actions, text="不共享", command=self.close, takefocus=True)
        self._approve = ttk.Button(actions, text="仅共享连接状态", command=self._approve_exact, takefocus=True)
        self._decline.pack(side="left")
        self._approve.pack(side="right")
        for button in (self._decline, self._approve):
            button.bind("<Return>", self._invoke_focused)

    @staticmethod
    def _invoke_focused(event):
        event.widget.invoke()
        return "break"

    def _escape(self, _event):
        self.close()
        return "break"

    def _unmapped(self, event):
        if event.widget is self.window:
            self.close()

    def _destroyed(self, event):
        if event.widget is self.window:
            self._finish(destroy=False)

    def _refresh(self):
        if self.closed:
            return False
        if not _current(self._parent, self._owner, self._review, self._selected, self._expiry):
            self.close()
            return False
        seconds = max(1, int(self._expiry - monotonic() + 0.999))
        self._remaining.configure(text=f"尚未共享。本次确认剩余 {seconds} 秒。")
        if self._timer is None:
            self._timer = self.window.after(_TICK_MS, self._tick)
        return True

    def _tick(self):
        self._timer = None
        self._refresh()

    def _approve_exact(self):
        self._finish(allowed=True)

    def _finish(self, *, allowed=False, destroy=True):
        if self.closed:
            return
        self.closed = True
        parent, self._parent = self._parent, None
        owner, self._owner = self._owner, None
        review, self._review = self._review, None
        selected, self._selected = self._selected, None
        result, self._result = self._result, None
        if _OPEN.get(owner) is self:
            del _OPEN[owner]
        timer, self._timer = self._timer, None
        if self.window is not None and timer is not None:
            try:
                self.window.after_cancel(timer)
            except tk.TclError:
                allowed = False
        if self.window is not None and destroy:
            try:
                self.window.destroy()
            except tk.TclError:
                allowed = False
        grant = None
        # Destruction can dispatch other Tk callbacks. Recheck after it, and
        # leave authoritative title/device/stamp/deadline checks to grant().
        if allowed is True and _current(parent, owner, review, selected, self._expiry):
            try:
                grant = owner.grant(review, confirmed=True)
            except Exception:
                grant = None
            if type(grant) is not EnrolledConversationGrant:
                grant = None
        if grant is None:
            _discard(owner, review)
        try:
            result(grant)
        except Exception:
            if grant is not None:
                owner.revoke(grant, confirmed=True)

    def close(self):
        self._finish()


def open_native_enrolled_conversation_review(*, enabled=False, parent=None, owner=None, phone=None,
                                             thread_id=None, selection_current=None, on_result=None):
    """Open one exact BOOT comparison, never grant from preview or dismissal.

    Invoke only from a deliberate native action. selection_current(phone, id)
    must be a short local check bound to the selection's revision: A→B→A is
    not the same review. The window then captures the title via the exact
    enrolled owner; callers cannot substitute a display label. on_result
    receives the temporary metadata grant or None once an opened view closes.
    It must not admit phone messages or treat the grant as a connection proof.
    """
    if enabled is not True:
        return None
    if (current_thread() is not main_thread() or type(owner) is not _EnrolledConversationOwner
            or not isinstance(parent, (tk.Tk, tk.Toplevel)) or not callable(selection_current)
            or not callable(on_result)):
        raise TypeError("expected a Tk owner and exact enrolled local conversation owner")
    if (type(phone) is not PairedPhone or not _thread_id(thread_id) or not parent.winfo_viewable()
            or _OPEN.get(owner) is not None or not _same_selection(selection_current, phone, thread_id)):
        return None
    review = owner.review(phone, thread_id)
    if (type(review) is not EnrolledConversationReview or review.phone is not phone
            or review.thread != thread_id or not _title_is_displayable(review.title)):
        if type(review) is EnrolledConversationReview:
            _discard(owner, review)
        return None
    view = _EnrolledShareWindow(parent, owner, review, selection_current, on_result)
    _OPEN[owner] = view
    try:
        view.open()
    except (tk.TclError, RuntimeError, ValueError):
        view.close()
    return None if view.closed else view
