"""Isolated Tk review surface; not linked from the default launcher or server."""
from dataclasses import dataclass
import re
import unicodedata

from openqa_owner_review import OwnerReview, OwnerScope, ReviewStatus


def _plain(text, limit):
    return (type(text) is str and 0 < len(text) <= limit and text == text.strip()
            and not any(unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in text))


@dataclass(frozen=True, repr=False)
class ReviewCard:
    """Metadata from the owner's current selection, never an attachment body.

    The caller must prove these labels correspond to its three pins, and
    validate a genuinely local config. They must not come from a model reply.
    """
    scope: OwnerScope
    task_label: str
    model_label: str
    filenames: tuple

    def __post_init__(self):
        if (type(self.scope) is not OwnerScope or not _plain(self.task_label, 96)
            or not _plain(self.model_label, 96)
            or re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]*(/[a-zA-Z0-9][a-zA-Z0-9_.:-]*)?",
                            self.model_label, flags=re.ASCII) is None
            or type(self.filenames) is not tuple or len(self.filenames) != 3
            or any(not _plain(n, 100) or "/" in n or "\\" in n or not n.lower().endswith(".txt")
                   for n in self.filenames)):
            raise ValueError("invalid local review display metadata")


class OwnerReviewDialog:
    """No model callbacks. Host rechecks its own snapshot before reading files.

    'snapshot' is a metadata-only callable; if access is lost or metadata no
    longer matches, explicit consent is refused. Keep the window open to retain
    the review; Escape/WM close/parent destruction cancels even after consent.
    """
    def __init__(self, parent, review, snapshot, *, on_allowed=None):
        import tkinter as tk
        from tkinter import ttk

        if type(review) is not OwnerReview or not callable(snapshot) or (on_allowed is not None and not callable(on_allowed)):
            raise TypeError("expected a local owner review and metadata-only snapshot")
        self._review, self._snapshot = review, snapshot
        self._on_allowed = on_allowed
        self._card = self._read_card()
        self.ticket = None
        if self._card is None:
            # Invalid new selection also retires any prior pending review.
            try:
                review.begin(None)
            except ValueError:
                pass
        else:
            self.ticket = review.begin(self._card.scope)
        self.window = tk.Toplevel(parent)
        self.window.title("核对这一次附件")
        self.window.transient(parent)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", self._escape)
        self.window.bind("<Destroy>", self._destroyed)
        body = ttk.Frame(self.window, padding=16)
        body.pack(fill="both", expand=True)
        def line(text):
            w = ttk.Label(body, text=text, wraplength=440, justify="left")
            w.pack(fill="x", anchor="w", pady=(0, 4))
        line("当前任务仍未给出结论")
        line("这是一项本机私有核对。只允许候选处理读取下面的原文一次、收到候选后复核同批原件再读一次。不会上传附件、下载模型、自动重试或把候选文字写回对话。此版本未接入真实模型。")
        if self._card is not None:
            c = self._card
            line("任务：" + c.task_label)
            line("本机配置：" + c.model_label + "  ·  " + c.scope.model_generation[:12])
            for i, name in enumerate(c.filenames, 1):
                line(f"原件 {i}：" + name)
            line("批次：" + c.scope.batch_binding[:12] + "   原始引用：" + c.scope.original_reference[:12])
        self.detail = tk.StringVar(self.window)
        ttk.Label(body, textvariable=self.detail, justify="left", wraplength=440).pack(fill="x", pady=(8, 6))
        self.allow_button = ttk.Button(body, text="仅允许此次核对", command=self.allow)
        self.allow_button.pack(side="right")
        self.cancel_button = ttk.Button(body, text="取消许可", command=self.cancel)
        self.cancel_button.pack(side="left")
        self._render()
        self.cancel_button.focus_set()

    def _read_card(self):
        try:
            value = self._snapshot()
            return value if type(value) is ReviewCard else None
        except Exception:
            return None  # Never show exception, address, path, or candidate text.

    def _current(self):
        card = self._read_card()
        if card is None or self._card is None:
            return None
        # A changed exact pin gets a concrete reason; a changed display with
        # *unchanged* pins means we cannot prove metadata/authority at all.
        return card.scope if card == self._card or card.scope != self._card.scope else None

    def _render(self):
        status = self._review.status_for(self.ticket) if self.ticket is not None else ReviewStatus.CHANGED
        self.detail.set(self._review.explanation_for(self.ticket) if self.ticket is not None else status.text)
        self.allow_button.configure(state="normal" if status is ReviewStatus.REVIEW else "disabled")
        live = status in (ReviewStatus.REVIEW, ReviewStatus.ALLOWED, ReviewStatus.USED, ReviewStatus.RECHECKED)
        self.cancel_button.configure(state="normal" if live else "disabled")

    def refresh(self):
        """Host calls when selection/config changes; never initiates a read."""
        if self.ticket is not None:
            self._review.observe(self.ticket, self._current())
        self._render()

    def allow(self):
        granted = self.ticket is not None and self._review.allow_once(self.ticket, self._current())
        self._render()
        if granted and self._on_allowed is not None:
            try:
                self._on_allowed(self.ticket)  # only tells the trusted host to schedule; no data or 2nd ticket
            except Exception:
                self.cancel()  # never echo host/provider exceptions into Tk


    def cancel(self):
        self._review.cancel(self.ticket)
        self._render()

    def _destroyed(self, event):
        if event.widget is self.window:
            self._review.cancel(self.ticket)
            self._on_allowed = None  # drop any host/UI closure on its owning Tk thread

    def _escape(self, _event):
        self.close()
        return "break"

    def close(self):
        self._review.cancel(self.ticket)
        self.window.destroy()
