"""Trusted in-process Tk review for one first-party phone history decision.

Install only on the native Tk main thread, with a fast local scope predicate.
The host callback runs on a worker and never calls Tcl; a bounded mailbox is
pumped by Tk. No default app wiring, browser endpoint, data lookup or writes.
"""
from dataclasses import dataclass, field, replace
from math import ceil, isfinite
from threading import Event, Lock, current_thread, main_thread
from time import monotonic
import tkinter as tk
from tkinter import ttk
from unicodedata import category

from mobile_first_party_context import (
    NATIVE_HISTORY_REVIEW_SECONDS, NativeHistoryCandidate, NativeHistoryDecision,
    NativeHistoryReview, _NativeHistoryRejected,
)
from mobile_model_context import (
    MAX_CONTEXT_BYTES, MAX_CONTEXT_CHARS, MAX_PRIOR, SelectedPriorUserText,
    _exact_bytes, _valid,
)


_POLL_MS = 40
_DISPATCH_RESERVE_SECONDS = .15
_CANCEL = object()
_OPEN = object()


def _finite(value):
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def _preview_valid(review):
    if (type(review) is not NativeHistoryReview or not _valid(review.selection)
            or review.selection.prior_user_texts or type(review.candidates) is not tuple
            or not 1 <= len(review.candidates) <= MAX_PRIOR):
        return False
    sources = []
    for item in review.candidates:
        if type(item) is not NativeHistoryCandidate or type(item.source) is not SelectedPriorUserText:
            return False
        sources.append(item.source)
    if not _valid(replace(review.selection, prior_user_texts=tuple(sources))):
        return False
    try:
        current = _exact_bytes(review.current_text, review.selection.current_text_sha256)
        if current is None:
            return False
        chars, octets = len(review.current_text), len(current)
        for item in review.candidates:
            encoded = _exact_bytes(item.text, item.source.text_sha256)
            if encoded is None or item.source.text_sha256 == review.selection.current_text_sha256:
                return False
            chars += len(item.text)
            octets += len(encoded)
        return chars <= MAX_CONTEXT_CHARS and octets <= MAX_CONTEXT_BYTES
    except UnicodeError:
        return False


def _visibly_reviewable(text):
    # Normal exact text stays untouched. Using history is not offered when
    # invisible control/format characters could misrepresent the raw text.
    return all(c in "\n\t" or category(c) not in ("Cc", "Cf") for c in text)


@dataclass(repr=False, eq=False)
class _PendingReview:
    review: NativeHistoryReview
    deadline: float
    done: Event = field(default_factory=Event)
    outcome: object = _OPEN


def _text_box(parent, raw, *, height):
    block = ttk.Frame(parent)
    block.pack(fill="both", expand=True)
    body = tk.Text(block, height=height, width=28, wrap="word", padx=7, pady=6,
                   exportselection=False, takefocus=True, undo=False,
                   font="TkDefaultFont")
    scroll = ttk.Scrollbar(block, orient="vertical", command=body.yview)
    body.configure(yscrollcommand=scroll.set)
    body.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    body.insert("1.0", raw)
    exact = body.get("1.0", "end-1c") == raw
    body.configure(state="disabled")
    return body, exact


class _HistoryWindow(tk.Toplevel):
    def __init__(self, parent, job, decide, cancel):
        super().__init__(parent)
        self.withdraw()
        self.title("这次要带上之前的消息吗？")
        self.transient(parent)
        self.geometry("640x570")
        self.minsize(470, 380)
        self.protocol("WM_DELETE_WINDOW", cancel)
        self.bind("<Escape>", lambda _event: (cancel(), "break")[1])
        review = job.review
        self._choices = []
        self._text_widgets = []

        outer = ttk.Frame(self, padding=(20, 14))
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="这次要带上之前的消息吗？", font=("TkDefaultFont", 16, "bold")).pack(anchor="w")
        ttk.Label(outer, text="只用于这次手机回复。默认不带任何旧消息；不会加入助手回复、附件或记忆。",
                  wraplength=430, justify="left").pack(anchor="w", pady=(5, 9))

        current = ttk.LabelFrame(outer, text="手机刚发来的这条消息", padding=(7, 5))
        current.pack(fill="x", pady=(0, 8))
        self._current_text, exact = _text_box(current, review.current_text, height=3)

        self._time = ttk.Label(outer)
        self._time.pack(anchor="w", pady=(0, 4))
        selection = ttk.LabelFrame(outer, text="可带入的旧消息 · 默认均不选", padding=(8, 6))
        selection.pack(fill="both", expand=True)
        canvas = tk.Canvas(selection, highlightthickness=0, borderwidth=0, height=160, width=1,
                           background=outer.winfo_toplevel().cget("background"))
        scroll = ttk.Scrollbar(selection, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        listing = ttk.Frame(canvas)
        area = canvas.create_window(0, 0, window=listing, anchor="nw")
        listing.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(area, width=event.width))

        for index, item in enumerate(review.candidates, 1):
            card = ttk.Frame(listing, padding=(4, 5))
            card.pack(fill="x")
            # Tcl variables have no Python destructor that could run on a
            # worker when GC collects a closed widget tree.
            choice = f"{self._w}.history_checked_{index}"
            self.tk.globalsetvar(choice, 0)
            button = ttk.Checkbutton(card, text=f"带入旧消息 {index} 的完整原文",
                                     variable=choice, command=self._sync_confirm)
            button.pack(anchor="w")
            self._choices.append((item.source, choice, button))
            box, matches = _text_box(card, item.text, height=3)
            self._text_widgets.append(box)
            exact = exact and matches
        self._can_confirm = exact and _visibly_reviewable(review.current_text) and all(
            _visibly_reviewable(item.text) for item in review.candidates)
        if not self._can_confirm:
            for _source, _choice, button in self._choices:
                button.state(["disabled"])
            ttk.Label(outer, text="原文含不可见字符或无法完整显示，这次不能带入旧消息。",
                      wraplength=430, justify="left").pack(anchor="w", pady=(4, 0))

        footer = ttk.Frame(outer)
        footer.pack(fill="x", pady=(12, 0))
        self._decline = ttk.Button(footer, text="只发当前消息", command=lambda: decide(None))
        self._decline.pack(side="left")
        self._cancel = ttk.Button(footer, text="取消这次请求", command=cancel)
        self._cancel.pack(side="left", padx=(6, 0))
        self._approve = ttk.Button(footer, text="确认带上所选原文",
                                   command=lambda: self._confirm(decide))
        self._approve.pack(side="right")
        self._sync_confirm()
        self.deiconify()
        self._decline.focus_set()

    def _selected(self):
        return tuple(source for source, choice, _button in self._choices
                     if self.tk.getboolean(self.tk.globalgetvar(choice)))

    def _sync_confirm(self):
        allowed = self._can_confirm and bool(self._selected())
        self._approve.state(["!disabled" if allowed else "disabled"])

    def _confirm(self, decide):
        selected = self._selected()
        if self._can_confirm and selected:
            decide(selected)

    def set_remaining(self, seconds):
        self._time.configure(text=f"请在 {max(0, ceil(seconds))} 秒内确认。超时会取消这次请求。")

    def destroy(self):
        choices, self._choices = self._choices, []
        super().destroy()
        for _source, var, _button in choices:
            try:
                self.tk.globalunsetvar(var)
            except tk.TclError:
                pass
        # Release native widgets on the thread that created them.
        self._text_widgets.clear()
        self._current_text = self._time = self._decline = self._cancel = self._approve = None


class _NativeHistoryTkReview:
    def __init__(self, parent, scope_current):
        self._parent, self._scope_current = parent, scope_current
        self._mutex = Lock()
        self._pending = None
        self._closed = False
        self._dialog, self._window_job = None, None
        self._timer = None
        self._destroy_binding = parent.bind("<Destroy>", self._parent_gone, add="+")
        self._schedule()

    def __call__(self, review):
        """Host-worker entry. Never open Tk, block its main thread or use a store."""
        if (current_thread() is main_thread() or not _preview_valid(review) or not _finite(review.deadline)):
            raise _NativeHistoryRejected
        started = monotonic()
        limit = min(review.deadline, started + NATIVE_HISTORY_REVIEW_SECONDS) - _DISPATCH_RESERVE_SECONDS
        if limit <= started:
            raise _NativeHistoryRejected
        job = _PendingReview(review, limit)
        with self._mutex:
            if self._closed or self._pending is not None:
                raise _NativeHistoryRejected
            self._pending = job
        if not job.done.wait(max(0, limit - monotonic())):
            self._finish(job, _CANCEL)
        with self._mutex:
            outcome = job.outcome
        if outcome is _CANCEL or outcome is _OPEN or monotonic() >= limit:
            raise _NativeHistoryRejected
        return outcome

    def _end_locked(self, job, outcome):
        self._pending = None
        job.outcome = outcome
        job.done.set()

    def _finish(self, job, outcome):
        with self._mutex:
            if self._pending is job:
                if self._closed or monotonic() >= job.deadline:
                    outcome = _CANCEL
                self._end_locked(job, outcome)

    def cancel(self):
        """Revoke/cancel the pending dialog; safe to call without Tk from any thread."""
        with self._mutex:
            if self._pending is not None:
                self._end_locked(self._pending, _CANCEL)

    def cancel_scope(self, device_id, thread_id):
        """Cancel just the exact native device/thread, without accessing Tk."""
        if type(device_id) is not str or type(thread_id) is not str:
            return False
        with self._mutex:
            pending = self._pending
            if (pending is None or pending.review._device_id != device_id
                    or pending.review.selection.thread_id != thread_id):
                return False
            self._end_locked(pending, _CANCEL)
            return True

    def close(self):
        """Stop all reviews permanently. Next Tk tick removes the popup and timer."""
        with self._mutex:
            self._closed = True
            if self._pending is not None:
                self._end_locked(self._pending, _CANCEL)

    def _live(self, job):
        with self._mutex:
            waiting = not self._closed and self._pending is job and monotonic() < job.deadline
        if not waiting:
            return False
        try:
            return self._scope_current(job.review) is True
        except Exception:
            return False

    def _schedule(self):
        self._timer = self._parent.after(_POLL_MS, self._pump)

    def _pump(self):
        self._timer = None
        with self._mutex:
            pending, closed = self._pending, self._closed
        if closed:
            self._detach()
            return
        try:
            if self._dialog is not None and self._window_job is not pending:
                self._retire()
            if pending is not None:
                if not self._parent.winfo_viewable() or not self._live(pending):
                    self._finish(pending, _CANCEL)
                    self._retire()
                elif self._dialog is None:
                    self._show(pending)
                if self._dialog is not None:
                    self._dialog.set_remaining(pending.deadline - monotonic())
            self._schedule()
        except tk.TclError:
            self.close()
            self._detach()

    def _show(self, job):
        popup = _HistoryWindow(self._parent, job, lambda selected: self._decide(job, selected),
                               lambda: self._abort(job))
        self._dialog, self._window_job = popup, job
        popup.bind("<Destroy>", lambda event: self._finish(job, _CANCEL) if event.widget is popup else None,
                   add="+")
        # Rendering a bounded but large message cannot extend the hard cutoff.
        if not self._live(job):
            self._abort(job)

    def _decide(self, job, selected):
        if self._window_job is not job:
            return
        if not self._live(job):
            self._abort(job)
            return
        outcome = None if selected is None else NativeHistoryDecision(job.review, selected, confirmed=True)
        self._finish(job, outcome)
        self._retire()

    def _abort(self, job):
        self._finish(job, _CANCEL)
        if self._window_job is job:
            self._retire()

    def _retire(self):
        popup, self._dialog = self._dialog, None
        self._window_job = None
        if popup is not None:
            try:
                popup.destroy()
            except tk.TclError:
                pass

    def _detach(self):
        self._retire()
        timer, self._timer = self._timer, None
        destroy_hook, self._destroy_binding = self._destroy_binding, None
        parent, self._parent = self._parent, None
        self._scope_current = None
        if parent is None:
            return
        for identifier, cleanup in ((timer, parent.after_cancel),
                                    (destroy_hook, lambda key: parent.unbind("<Destroy>", key))):
            if identifier is not None:
                try:
                    cleanup(identifier)
                except tk.TclError:
                    pass

    def _parent_gone(self, event):
        if event.widget is self._parent:
            self.close()
            self._detach()


def open_native_history_review(*, enabled=False, parent=None, scope_current=None):
    """Return a native review callback or an inert None.

    scope_current(review) is a trusted, nonblocking, native-only liveness
    predicate (host/activity/revocation/selection), evaluated only on Tk.
    A composed shell also calls callback.cancel() on revoke or selection
    change, and callback.close() on host shutdown. The existing controller
    still revalidates the exact device, generation and attempt after review
    and before disclosure. Never pass this callback to a request parser.
    """
    if enabled is not True:
        return None
    if current_thread() is not main_thread() or not isinstance(parent, (tk.Tk, tk.Toplevel)):
        raise TypeError("native review must be assembled on its Tk main thread")
    if not callable(scope_current):
        raise TypeError("a trusted local review liveness predicate is required")
    return _NativeHistoryTkReview(parent, scope_current)
