"""Native desktop-only controls for one already configured loopback batch."""
from dataclasses import dataclass
from datetime import datetime
import re
import tkinter as tk
from tkinter import messagebox, ttk
from unicodedata import category

from mobile_first_party_attachments import AttachmentOwnerStatus, ATTACHMENT_GRANT_SECONDS
from mobile_first_party_host import _LoopbackAttachmentOwner
from mobile_pairing_owner import PairedPhone


_POLL_MS = 1000
_OPAQUE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{16,}(?![0-9a-fA-F])")
_ACTIONS = {
    "grant": ("允许发送附件…", "允许这台设备发送本批附件？",
              f"只接收本批次指定数量的 UTF-8 文本附件。授权最长 {ATTACHMENT_GRANT_SECONDS // 60} 分钟。"
              "允许发送不会共享处理结果，也不会允许续聊。", "已允许发送本批附件。"),
    "revoke": ("撤回接收权限…", "撤回这台设备的附件接收权限？",
               "手机将不能继续发送本批附件，已授权的本批结果也会关闭。电脑已收到的附件和结果不会删除。",
               "已撤回本批接收权限和对应的手机结果访问。"),
    "grant_result": ("共享字段结果…", "允许这台设备查看本批字段结果？",
                     "手机只会看到允许显示的字段值和来源位置（附件序号、行号），看不到原文、文件名或路径。"
                     "只共享这一批，不共享聊天或其他任务。", "已允许这台设备查看本批字段结果。"),
    "revoke_result": ("撤回结果共享…", "撤回这台设备的本批结果共享？",
                      "本批结果将不再在手机上可查。附件接收权限和电脑上的结果不变。",
                      "已撤回本批结果共享。"),
}
_RECEIVE = {
    "available": "等待允许发送",
    "receiving": "已允许发送本批附件",
    "received": "附件已收齐，授权仍有效",
    "ended": "本批接收授权已结束",
}
_RESULTS = {
    "waiting": "收齐附件后才会处理",
    "processing": "电脑正在处理，暂不可共享",
    "failed": "任务未完成，不能共享结果",
    "unavailable": "没有可供手机查看的结果",
    "ready": "处理完成，尚未共享给手机",
    "shared": "已共享字段结果",
    "ended": "手机访问授权已结束",
}


def _title_copy(value):
    if type(value) is not str:
        return "当前对话"
    visible = "".join(ch for ch in value[:88] if ch.isprintable() and not category(ch).startswith("C"))
    return _OPAQUE.sub("…", visible).strip() or "当前对话"


@dataclass(frozen=True, repr=False)
class AttachmentDialogTarget:
    controls: _LoopbackAttachmentOwner
    phone: PairedPhone
    title: str
    selection_generation: int

    def __post_init__(self):
        if (type(self.controls) is not _LoopbackAttachmentOwner or type(self.phone) is not PairedPhone
                or type(self.selection_generation) is not int or self.selection_generation < 0):
            raise TypeError("exact selected native attachment owner is required")
        object.__setattr__(self, "title", _title_copy(self.title))


class AttachmentOwnerDialog(tk.Toplevel):
    """Only a native fixed-batch owner handle may enable any action."""

    def __init__(self, parent, target, current_selection, *, view=None):
        if type(target) is not AttachmentDialogTarget or not callable(current_selection):
            raise TypeError("expected a native attachment owner target")
        super().__init__(parent)
        self.withdraw()
        self.title("本批附件权限")
        self.transient(parent)
        self.minsize(430, 1)
        self.resizable(True, False)
        self._target, self._current_selection = target, current_selection
        self._timer = self._view = None
        self._closed = self._confirming = self._stale = False
        self._summary, self._receive, self._result, self._notice = (tk.StringVar(self) for _ in range(4))

        outer = ttk.Frame(self, padding=(19, 15))
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="本批附件权限", font=("TkDefaultFont", 16, "bold")).pack(anchor="w")
        self._summary_label = ttk.Label(outer, textvariable=self._summary, wraplength=420, justify="left")
        self._summary_label.pack(anchor="w", pady=(4, 10))
        self._buttons = {}
        for title, status, actions in (("附件接收", self._receive, ("grant", "revoke")),
                                       ("结果共享", self._result, ("grant_result", "revoke_result"))):
            section = ttk.LabelFrame(outer, text=title, padding=(10, 8))
            section.pack(fill="x", pady=(0, 8))
            ttk.Label(section, textvariable=status, wraplength=396, justify="left").pack(anchor="w", pady=(0, 4))
            for action in actions:
                button = ttk.Button(section, text=_ACTIONS[action][0], command=lambda key=action: self._change(key))
                self._buttons[action] = button
                button.pack(side="left", padx=(0, 5))
        ttk.Label(outer, textvariable=self._notice, wraplength=418, justify="left").pack(anchor="w")
        close = ttk.Button(outer, text="关闭", command=self.destroy)
        close.pack(anchor="e", pady=(5, 0))
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _event: self.destroy())
        self._render(view if self._still_selected() else None)
        self.deiconify()
        close.focus_set()
        self._timer = self.after(_POLL_MS, self._tick)

    def _still_selected(self):
        if self._closed or self._stale:
            return False
        try:
            if self._current_selection() == self._target:
                return True
        except Exception:
            pass
        self._stale = True
        self._notice.set("当前设备或对话已改变。请关闭此窗口后重新选择。")
        return False

    def _render(self, view):
        if self._closed:
            return
        if type(view) is not AttachmentOwnerStatus:
            view = None
        if view != self._view and not self._stale and not self._confirming:
            self._notice.set("")
        self._view = view
        for action, button in self._buttons.items():
            button.state(["!disabled"] if view and view.permits(action) and not self._confirming
                         else ["disabled"])
        if view is None:
            self._summary.set("无法确认选定的附件批次。")
            self._receive.set("暂不可操作。")
            self._result.set("暂无法核对结果访问。")
            return
        self._summary.set(f"设备列表中的第 {view.device_number} 台设备\n对话：{self._target.title}\n"
                          f"电脑已收到 {view.received} / {view.expected} 份附件")
        receive = _RECEIVE.get(view.receive, "暂不可操作")
        if view.expires_at is not None:
            try:
                receive += " · 本机 " + datetime.fromtimestamp(view.expires_at).strftime("%H:%M:%S") + " 到期"
            except (ValueError, OverflowError, OSError):
                pass
        self._receive.set(receive)
        self._result.set(_RESULTS.get(view.result, "暂不可操作"))

    def refresh_scope(self):
        if self._closed:
            return None
        if not self._still_selected():
            self._render(None)
            return None
        try:
            view = self._target.controls.snapshot(self._target.phone)
        except Exception:
            view = None
        self._render(view)
        return self._view

    def _tick(self):
        self._timer = None
        self.refresh_scope()
        if not self._closed and not self._stale:
            self._timer = self.after(_POLL_MS, self._tick)

    def _change(self, action):
        if self._closed or self._confirming or action not in _ACTIONS:
            return
        shown = self.refresh_scope()
        if shown is None or not shown.permits(action):
            return
        target = self._target
        _, title, copy, success = _ACTIONS[action]
        prompt = (f"设备列表中的第 {shown.device_number} 台设备\n对话：{target.title}\n"
                  f"本批附件：{shown.expected} 份\n\n{copy}")
        self._confirming = True
        self._notice.set("")
        self._render(shown)
        try:
            confirmed = messagebox.askyesno(title, prompt, parent=self, default="no")
        except tk.TclError:
            confirmed = False
        finally:
            self._confirming = False
        if self._closed or not self._still_selected():
            return
        latest = self.refresh_scope()
        if confirmed is not True:
            self._notice.set("已取消，没有改变权限。")
            return
        if latest != shown:
            self._notice.set("状态已改变，没有应用刚才的确认。请重新核对。")
            return
        try:
            done = getattr(target.controls, action)(target.phone, confirmed=True, _shown=shown)
        except Exception:
            done = None
        checked = self.refresh_scope()
        if self._closed or self._stale:
            return
        applied = checked is not None and {
            "grant": checked.receive in ("receiving", "received"),
            "revoke": checked.receive in ("available", "ended") and checked.result != "shared",
            "grant_result": checked.result == "shared",
            "revoke_result": checked.result == "ready",
        }[action]
        self._notice.set(success if done is True and applied else "未能确认更改。请重新核对当前权限。")

    def destroy(self):
        if self._closed:
            return
        self._closed = True
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        self._view = self._target = self._current_selection = None
        super().destroy()
        # Drop the Tk objects here, not when a later service-thread GC
        # pass collects a closed dialog (e.g. after switching devices).
        self._summary = self._receive = self._result = self._notice = None
        self._summary_label = None
        self._buttons.clear()
