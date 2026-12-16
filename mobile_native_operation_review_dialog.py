"""Explicit Tk owner review for one canonical, already-pending phone request.

No listener, launcher hook, new authority, dispatch, transcript, or persistence.
The trusted caller must present the real local operator and exact review.
"""
from threading import current_thread, main_thread
import tkinter as tk
from tkinter import font as tkfont, ttk
from weakref import WeakKeyDictionary

from mobile_native_operation_authority import NativeOperationReview, _Operator
from mobile_operator_review_cli import _LABELS, _visible_literal


_OPEN = WeakKeyDictionary()  # Tk main thread only, never an approval cache.
_TICK_MS = 150
_CANVAS = "#eef4ef"
_INK = "#1b372a"
_MUTED = "#456252"


def _styles(win):
    """Namespaced styles only; respect the application's chosen theme."""
    style = ttk.Style(win)
    style.configure("OperationReview.TFrame", background=_CANVAS)
    style.configure("OperationReview.TLabel", background=_CANVAS, foreground=_INK)
    style.configure("OperationReview.Quiet.TLabel", background=_CANVAS, foreground=_MUTED)
    style.configure("OperationReview.TLabelframe", background=_CANVAS, borderwidth=1)
    style.configure("OperationReview.TLabelframe.Label", background=_CANVAS, foreground=_INK)
    style.configure("OperationReview.TCheckbutton", background=_CANVAS, foreground=_INK)
    style.map("OperationReview.TCheckbutton", background=[("active", "#e4eee5")])
    style.configure("OperationReview.TButton", padding=(12, 7))
    style.configure("OperationReview.Approve.TButton", padding=(12, 7),
                    background="#28674b", foreground="#ffffff")
    style.map("OperationReview.Approve.TButton", background=[("disabled", "#dce7df"), ("active", "#20533d")],
              foreground=[("disabled", "#506459")])


def _literal(value):
    # These non-control characters render as empty glyphs; like the CLI's
    # escaped control/RTL characters, retain their exact code points visibly.
    return "".join(f"\\u{ord(ch):04x}" if ch in {"\u115f", "\u1160", "\u2800", "\u3164", "\uffa0"}
                   else ch for ch in _visible_literal(value))


def _pending(operator, review, scope_current):
    try:
        return operator.pending(review) is True and scope_current(review) is True
    except Exception:
        return False


def _notify(result, operator, review, allowed):
    try:
        # Identity, lifetime and both exact rights are rechecked atomically
        # by the canonical authority even after the latest UI-side check.
        grant = operator.confirm(review, confirmed=allowed, allow_send=allowed,
                                 allow_original_reply=allowed)
    except Exception:
        grant = None
    try:
        result(review, grant)
    except Exception:
        # A failed callback cannot leave a positive grant usable. Already
        # admitted work is the trusted caller's lifecycle responsibility.
        if grant is not None:
            operator.revoke()


class _ReviewWindow:
    def __init__(self, operator, review, scope_current, on_result):
        self._operator, self._review = operator, review
        self._scope_current, self._result = scope_current, on_result
        self._timer = None
        self.window = None
        self.closed = False

    def open(self, parent):
        win = self.window = tk.Toplevel(parent)
        win.withdraw()
        win.bind("<Destroy>", self._destroyed, add="+")
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", self._escape, add="+")
        win.title("审核手机消息")
        win.transient(parent)
        self._layout()
        if not self._refresh():
            return
        win.deiconify()
        self._cancel.focus_set()

    @staticmethod
    def _literal_box(parent, label, value, lines):
        frame = ttk.LabelFrame(parent, style="OperationReview.TLabelframe", text=label, padding=(10, 8))
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        text = tk.Text(frame, wrap="char", height=lines, width=1, borderwidth=0,
                       font="TkFixedFont", padx=8, pady=6, background="#f5f8f4",
                       foreground="#1c372b", highlightthickness=1, highlightcolor="#245c43",
                       highlightbackground="#d8e5da", exportselection=False, takefocus=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        text.insert("1.0", value)
        text.configure(state="disabled")
        return frame, text

    def _layout(self):
        win, review = self.window, self._review
        available_w, available_h = win.winfo_screenwidth(), win.winfo_screenheight()
        cap_w, cap_h = max(320, available_w - 48), max(420, available_h - 54)
        width = min(cap_w, 760)
        win.configure(background=_CANVAS)
        _styles(win)
        body = ttk.Frame(win, style="OperationReview.TFrame", padding=(20, 15))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(4, weight=1)
        wrap = max(240, width - 46)
        ttk.Label(body, style="OperationReview.Quiet.TLabel", text="个人助理  /  手机续聊").grid(row=0, column=0, sticky="w")
        self._heading_font = tkfont.nametofont("TkDefaultFont", root=win).copy()
        self._heading_font.configure(size=15, weight="bold")
        ttk.Label(body, style="OperationReview.TLabel", text="审核这条手机消息", font=self._heading_font).grid(
            row=1, column=0, sticky="w", pady=(1, 4))
        ttk.Label(body, style="OperationReview.Quiet.TLabel", text="这条消息尚未交给电脑处理。先核对范围，再决定是否允许这一次。",
                  wraplength=wrap, justify="left").grid(row=2, column=0, sticky="w", pady=(0, 9))

        scope = "\n".join(f"{label}：{_literal(review.scope[key])}" for label, key in _LABELS)
        scope += "\n请求编号：" + _literal(review.operation_id)
        scope_card, self._scope_text = self._literal_box(body, "核对设备、会话和请求编号", scope, 8)
        scope_card.grid(row=3, column=0, sticky="ew")
        prompt_card, self._prompt_text = self._literal_box(
            body, "完整原文（引号和转义只用于显示）", _literal(review.prompt), 9)
        prompt_card.grid(row=4, column=0, sticky="nsew", pady=(9, 7))

        ttk.Label(body, style="OperationReview.Quiet.TLabel", text="不共享其他聊天、附件或记忆。转发服务仍可读取这条消息和对应回复。",
                  wraplength=wrap, justify="left").grid(row=5, column=0, sticky="w", pady=(0, 5))
        self._send = tk.BooleanVar(win, False)
        self._read = tk.BooleanVar(win, False)
        self._send_check = ttk.Checkbutton(body, style="OperationReview.TCheckbutton", text="允许把这条消息交给选定电脑",
                                         variable=self._send, command=self._refresh, takefocus=True)
        self._read_check = ttk.Checkbutton(body, style="OperationReview.TCheckbutton", text="允许手机读取这条消息对应的回复",
                                         variable=self._read, command=self._refresh, takefocus=True)
        self._send_check.grid(row=6, column=0, sticky="w")
        self._read_check.grid(row=7, column=0, sticky="w")
        footer = ttk.Frame(body, style="OperationReview.TFrame")
        footer.grid(row=8, column=0, sticky="ew", pady=(9, 0))
        footer.columnconfigure(1, weight=1)
        self._cancel = ttk.Button(footer, style="OperationReview.TButton", text="取消", command=self.close, takefocus=True)
        self._cancel.grid(row=0, column=0, sticky="w")
        ttk.Label(footer, style="OperationReview.Quiet.TLabel", text="超时自动取消").grid(row=0, column=1, sticky="w", padx=(10, 0))
        self._approve = ttk.Button(footer, style="OperationReview.Approve.TButton", text="批准这条消息",
                                   command=self._confirm, takefocus=True)
        self._approve.grid(row=0, column=2, sticky="e")
        self._approve.state(["disabled"])
        for button in (self._cancel, self._approve):
            button.bind("<Return>", self._invoke_focused)
        win.update_idletasks()
        height = min(cap_h, max(590, body.winfo_reqheight()))
        win.minsize(width, height)
        win.geometry(f"{width}x{height}")

    @staticmethod
    def _invoke_focused(event):
        event.widget.invoke()
        return "break"

    def _escape(self, _event):
        self.close()
        return "break"

    def _refresh(self):
        if self.closed:
            return False
        if not _pending(self._operator, self._review, self._scope_current):
            self.close()
            return False
        try:
            self._approve.state(["!disabled" if self._send.get() and self._read.get() else "disabled"])
            if self._timer is None:
                self._timer = self.window.after(_TICK_MS, self._tick)
        except tk.TclError:
            self.close()
            return False
        return True

    def _tick(self):
        self._timer = None
        self._refresh()

    def _confirm(self):
        if not self._refresh():
            return
        if self._send.get() and self._read.get():
            self._finish(True)

    def _destroyed(self, event):
        if event.widget is self.window:
            self._finish(False, destroy=False)

    def _finish(self, allowed, *, destroy=True):
        if self.closed:
            return
        self.closed = True
        operator, self._operator = self._operator, None
        review, self._review = self._review, None
        callback, self._result = self._result, None
        current, self._scope_current = self._scope_current, None
        if _OPEN.get(operator) is self:
            del _OPEN[operator]
        timer, self._timer = self._timer, None
        if self.window is not None:
            if timer is not None:
                try:
                    self.window.after_cancel(timer)
                except tk.TclError:
                    pass
            if destroy:
                try:
                    self.window.destroy()
                except tk.TclError:
                    allowed = False
        _notify(callback, operator, review, allowed is True and _pending(operator, review, current))

    def close(self):
        """Decline this exact review and clear the visible original."""
        self._finish(False)


def open_native_operation_review(*, enabled=False, parent=None, operator=None, review=None,
                                 scope_current=None, on_result=None):
    """Open a reusable Tk review; explicit owner action and main thread only.

    scope_current(review) is a short, local, non-reentrant check of the exact
    currently selected request and scope. on_result(review, grant_or_none)
    is called once when an opened decision closes, on the Tk owner thread.
    The caller can then use the grant in its independently checked workflow;
    the window itself never admits, transfers, reads or executes a request.
    """
    if enabled is not True:
        return None
    if (current_thread() is not main_thread() or not isinstance(parent, (tk.Tk, tk.Toplevel))
            or type(operator) is not _Operator or type(review) is not NativeOperationReview
            or not callable(scope_current) or not callable(on_result)):
        return None
    if operator in _OPEN or operator.pending(review) is not True:
        return None
    dialog = _ReviewWindow(operator, review, scope_current, on_result)
    _OPEN[operator] = dialog
    try:
        if not parent.winfo_viewable() or not _pending(operator, review, scope_current):
            dialog.close()
            return None
        dialog.open(parent)
    except Exception:
        # If the native surface cannot present the exact text, retire instead
        # of losing the default-deny decision or logging the review.
        dialog.close()
        return None
    return None if dialog.closed else dialog
