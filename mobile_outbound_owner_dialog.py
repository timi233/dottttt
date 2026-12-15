"""Native consent for one independently verified outbound phone session.

No listener, pairing, user-data read, credential or model call is available
from this window. The native shell supplies the exact current-selection
predicate and a desktop runtime with bounded, local owner operations.
"""
from math import ceil, isfinite
import re
from threading import current_thread, main_thread
from time import monotonic
import tkinter as tk
from tkinter import ttk
from unicodedata import category

from mobile_outbound_owner import DesktopOutboundPeer, valid_outbound_model


_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_THREAD = re.compile(r"[0-9a-f]{32}")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_TICK_MS = 150


def _matches(value, pattern, limit):
    return type(value) is str and len(value) <= limit and pattern.fullmatch(value) is not None


def _hostname(value):
    if type(value) is not str or not 1 <= len(value) <= 259:
        return False
    host, separator, port = value.partition(":")
    return (1 <= len(host) <= 253
            and all(_HOST_LABEL.fullmatch(part) for part in host.split("."))
            and (not separator or (re.fullmatch(r"[1-9][0-9]{0,4}", port)
                                    and int(port) <= 65535)))


def _title(value):
    # Titles are for orientation only, not authority. Show the complete
    # exact ID separately even when the title must be sanitized/truncated.
    if type(value) is not str:
        return "未命名会话"
    return "".join(ch for ch in value[:80]
                   if ch.isprintable() and category(ch)[0] != "C").strip() or "未命名会话"


def _current(predicate, review):
    try:
        return predicate(review) is True
    except Exception:
        return False


def _revoke(runtime, review):
    # A stale target may already be retired; never replace it with a fresh
    # selection. Only the runtime makes the actual authorization decision.
    try:
        runtime.revoke(review)
    except Exception:
        pass


def _valid_review(review, review_type, thread_id):
    return (type(review) is review_type and _matches(review.thread_id, _THREAD, 32)
            and review.thread_id == thread_id and type(review.peer) is DesktopOutboundPeer
            and all(_matches(item, _ID, 80) for item in (review.workspace, review.peer.desktop,
                                                        review.peer.device, review.generation))
            and _hostname(review.coordinator)
            and valid_outbound_model(review.model_name, review.model_port)
            and type(review.expires) is float and isfinite(review.expires)
            and monotonic() < review.expires)


class _OutboundReviewWindow:
    def __init__(self, parent, runtime, review, scope_current):
        self._runtime, self._review, self._scope_current = runtime, review, scope_current
        self._timer, self._phase = None, "pending"
        self.closed = False
        win = self.window = tk.Toplevel(parent)
        # If widget construction fails, public entry retires the pending
        # review. Also attach teardown before adding widgets.
        win.withdraw()
        try:
            win.bind("<Destroy>", self._destroyed, add="+")
            self._layout(parent)
            if self._refresh():
                win.deiconify()
                self._decline.focus_set()  # Return/Space must not approve by default.
        except (tk.TclError, ValueError):
            self.close()

    def _layout(self, parent):
        win, review = self.window, self._review
        win.title("确认手机续聊")
        win.transient(parent)
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", self._escape)
        body = ttk.Frame(win, padding=(18, 15))
        body.pack(fill="both", expand=True)
        self._heading = ttk.Label(body, text="允许这台手机接着聊？",
                                  font=("TkDefaultFont", 15, "bold"))
        self._heading.pack(anchor="w")
        ttk.Label(body, text="只允许这台手机在下方会话发送新消息，并接收对应回复。",
                  wraplength=450, justify="left").pack(anchor="w", pady=(4, 8))
        fields = ttk.LabelFrame(body, text="请核对设备和会话", padding=(8, 6))
        fields.pack(fill="x")
        for label, value in (
            ("手机设备", review.peer.device),
            ("桌面端", review.peer.desktop),
            ("工作区", review.workspace),
            ("会话", _title(review.thread_label)),
            ("会话编号", review.thread_id),
            ("本机模型", review.model_name),
            ("模型地址", f"127.0.0.1:{review.model_port}"),
            ("转发服务", review.coordinator),
        ):
            ttk.Label(fields, text=f"{label}：{value}", wraplength=430,
                      justify="left").pack(anchor="w", pady=1)
        ttk.Label(body, text="由本机模型处理，不共享历史消息、附件或记忆。转发服务可以看到这些新消息和回复，不是端到端加密。",
                  wraplength=450, justify="left").pack(anchor="w", pady=(8, 6))
        self._status = ttk.Label(body, wraplength=450, justify="left")
        self._status.pack(anchor="w")
        footer = ttk.Frame(body)
        footer.pack(fill="x", pady=(9, 0))
        self._decline = ttk.Button(footer, text="不允许", command=self.close, takefocus=True)
        self._approve = ttk.Button(footer, text="允许本次续聊", command=self._confirm, takefocus=True)
        self._revoke_button = ttk.Button(footer, text="撤销续聊", command=self.close, takefocus=True)
        self._decline.pack(side="left")
        self._approve.pack(side="right")
        for control in (self._decline, self._approve, self._revoke_button):
            control.bind("<Return>", self._invoke_focused)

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
        review, runtime = self._review, self._runtime
        try:
            live = (_current(self._scope_current, review)
                    and runtime.state(review) == self._phase)
            deadline = runtime.deadline(review) if live else None
            if (type(deadline) is not float or not isfinite(deadline)
                    or deadline <= monotonic()):
                self.close()
                return False
            seconds = max(1, ceil(deadline - monotonic()))
            if self._phase == "pending":
                status = f"默认未授权；{seconds} 秒内有效，超时取消。"
            else:
                status = f"已允许本次续聊，剩余 {seconds} 秒。切换会话或关闭此窗口即撤销。"
            if self._status.cget("text") != status:
                self._status.configure(text=status)
            if self._timer is None:
                self._timer = self.window.after(_TICK_MS, self._tick)
            return True
        except Exception:
            self.close()
            return False

    def _tick(self):
        self._timer = None
        self._refresh()

    def _confirm(self):
        if self._phase != "pending" or not self._refresh():
            return
        try:
            if self._runtime.approve(self._review, confirmed=True) is not True:
                self.close()
                return
            self._phase = "active"
            if not self._refresh():
                return
            self._heading.configure(text="手机续聊已授权")
            self._approve.pack_forget()
            self._decline.pack_forget()
            self._approve.state(["disabled"])
            self._decline.state(["disabled"])
            self._revoke_button.pack(side="left")
            self._revoke_button.focus_set()
        except Exception:
            self.close()

    def _retire(self):
        if self.closed:
            return False
        self.closed = True
        review, self._review = self._review, None
        runtime, self._runtime = self._runtime, None
        self._scope_current = None
        _revoke(runtime, review)
        timer, self._timer = self._timer, None
        if timer is not None:
            try:
                self.window.after_cancel(timer)
            except tk.TclError:
                pass
        return True

    def _destroyed(self, event):
        if event.widget is self.window:
            self._retire()

    def close(self):
        """Withdraw this exact pending/active grant, not future selections."""
        if self._retire():
            try:
                self.window.destroy()
            except tk.TclError:
                pass


def open_native_outbound_review(*, enabled=False, parent=None, runtime=None,
                                thread_id=None, scope_current=None):
    """Create a native review, never approve implicitly or start a worker.

    Call from a deliberate owner action on the Tk main thread. The runtime
    must be bound to the same local workspace and a separately verified peer.
    scope_current(review) is a short, local-only predicate which checks the
    captured selection generation, workspace and runtime identity, not a
    user-visible label. The runtime remains authoritative and must independently
    revalidate the same immutable review on approve and on each operation.
    """
    if enabled is not True:
        return None
    if (current_thread() is not main_thread() or not isinstance(parent, (tk.Tk, tk.Toplevel))
            or not callable(scope_current)):
        raise TypeError("native owner review requires a Tk parent and local scope predicate")
    # Delay importing the opt-in transport composition until explicitly used.
    from mobile_outbound_runtime import DesktopOutboundReview
    if not _matches(thread_id, _THREAD, 32) or not parent.winfo_viewable():
        return None
    try:
        review = runtime.prepare_review(thread_id)
    except (TypeError, ValueError, tk.TclError):
        return None
    if review is None:
        return None
    try:
        if (_valid_review(review, DesktopOutboundReview, thread_id)
                and _current(scope_current, review)):
            dialog = _OutboundReviewWindow(parent, runtime, review, scope_current)
            return None if dialog.closed else dialog
    except (ValueError, tk.TclError):
        # An unavailable/incomplete native dialog cannot leave a pending grant.
        _revoke(runtime, review)
        return None
    _revoke(runtime, review)
    return None
