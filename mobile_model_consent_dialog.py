"""Isolated native desktop dialog for granting a selected phone model access.

Opened from the native devices panel for one exact selected conversation.
This module exposes no network route.
"""
from dataclasses import dataclass
from datetime import datetime
import re
import time
import tkinter as tk
from tkinter import messagebox, ttk
from unicodedata import category

from mobile_model_live_consent import MODEL_CONSENT_TTL_S
from mobile_model_owner_control import OwnerMobileModelControl, OwnerModelGrantView
from mobile_pairing_owner import PairedPhone

_ID = re.compile(r"[0-9a-f]{32}")
_MAX_LABEL = 80
_SCOPE_POLL_MS = 1250
_INACTIVE = "手机续聊未启用。"
_VIEW_ERROR = "暂时无法确认这项权限。"
_LIMIT_MINUTES = MODEL_CONSENT_TTL_S // 60


def _id(value):
    return type(value) is str and len(value) == 32 and _ID.fullmatch(value) is not None


def _label(value, device_id, thread_id):
    if type(value) is not str or not 1 <= len(value) <= _MAX_LABEL or not value.strip():
        return False
    if value != value.strip() or any(category(c).startswith("C") for c in value):
        return False
    return device_id not in value.lower() and thread_id not in value.lower()


@dataclass(frozen=True, repr=False)
class MobileModelDialogTarget:
    """Exact native selection and its two owner-facing, distinguishable labels.

    The shell must supply recognizable local labels from its trusted chooser,
    never generate them from internal IDs or secrets. The IDs are used only
    for calls to the local owner controller and never rendered by this dialog.
    """
    device: PairedPhone
    thread_id: str
    phone_label: str
    thread_label: str

    def __post_init__(self):
        if (type(self.device) is not PairedPhone or not _id(self.device.device_id)
                or not _id(self.thread_id)
                or not _label(self.phone_label, self.device.device_id, self.thread_id)
                or not _label(self.thread_label, self.device.device_id, self.thread_id)):
            raise ValueError("an exact native selection with local display labels is required")


def _expiry_copy(expires_at):
    if type(expires_at) is not int or not 0 < expires_at < 253402300799:
        return None
    try:
        local = datetime.fromtimestamp(expires_at).astimezone()
        offset = local.strftime("%z")
        if len(offset) != 5:
            return None
        return "到期时间：本机 " + local.strftime("%Y-%m-%d %H:%M:%S") + f"（UTC{offset[:3]}:{offset[3:]}）"
    except (ValueError, OverflowError, OSError):
        return None


class MobileModelConsentDialog(tk.Toplevel):
    """One immutable device/conversation target, no app or route wiring."""

    def __init__(self, parent, *, enabled=False, controls=None, target=None, clock=time.time,
                 selection_current=None, on_revoked=None):
        active = enabled is True
        if active and (type(controls) is not OwnerMobileModelControl
                       or type(target) is not MobileModelDialogTarget or not callable(clock)
                       or (on_revoked is not None and not callable(on_revoked))):
            raise TypeError("expected an enabled local owner control and exact selected scope")
        super().__init__(parent)
        self.withdraw()
        self.title("手机续聊权限")
        self.transient(parent)
        self.resizable(True, False)
        self.minsize(440, 1)
        self._controls = controls if active else None
        self._target = target if active else None
        self._clock = clock if active else None
        self._view = None
        self._timer = None
        self._closed = False
        self._selection_current = selection_current if active else None
        self._on_revoked = on_revoked if active else None
        self._selection_lost = False
        self._confirming = False
        self._status = tk.StringVar(self)
        self._expiry = tk.StringVar(self)
        self._notice = tk.StringVar(self)

        outer = ttk.Frame(self, padding=(20, 16))
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="手机续聊权限", font=("TkDefaultFont", 16, "bold")).pack(anchor="w")
        ttk.Label(outer, text="配对不会自动共享对话。这里仅管理续聊权限，不会连接手机或启动模型。",
                  wraplength=440, justify="left").pack(anchor="w", pady=(4, 12))
        if self._target is not None:
            selected = ttk.LabelFrame(outer, text="本次只涉及", padding=(10, 7))
            selected.pack(fill="x", pady=(0, 10))
            ttk.Label(selected, text="设备　" + self._target.phone_label, wraplength=420,
                      justify="left").pack(anchor="w", pady=(0, 4))
            ttk.Label(selected, text="对话　" + self._target.thread_label, wraplength=420,
                      justify="left").pack(anchor="w")

        ttk.Label(outer, textvariable=self._status, wraplength=440,
                  justify="left").pack(anchor="w", pady=2)
        ttk.Label(outer, textvariable=self._expiry, wraplength=440,
                  justify="left").pack(anchor="w")
        ttk.Label(outer, textvariable=self._notice, wraplength=440,
                  justify="left").pack(anchor="w", pady=(3, 8))

        actions = ttk.Frame(outer)
        actions.pack(fill="x")
        self._allow_button = ttk.Button(actions, text="允许续聊…",
                                        command=lambda: self._change("allow"))
        self._allow_button.pack(side="left")
        self._revoke_button = ttk.Button(actions, text="撤回续聊…",
                                         command=lambda: self._change("revoke"))
        self._revoke_button.pack(side="left", padx=(6, 0))
        self._close_button = ttk.Button(actions, text="关闭", command=self.destroy)
        self._close_button.pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", self._escape)
        self._refresh()
        self.deiconify()
        self._close_button.focus_set()
        if self._controls is not None:
            self._timer = self.after(_SCOPE_POLL_MS, self._tick)

    def _escape(self, _event):
        self.destroy()
        return "break"

    def _tick(self):
        self._timer = None
        if not self._closed:
            self._refresh()
            self._timer = self.after(_SCOPE_POLL_MS, self._tick)

    def _refresh(self):
        if self._closed:
            return None
        previous = self._view
        self._view = None
        self._allow_button.state(["disabled"])
        self._revoke_button.state(["disabled"])
        self._expiry.set("")
        if self._selection_lost:
            self._status.set("所选设备或对话已改变。请关闭此窗口，重新选择。")
            return None
        if self._controls is None:
            self._status.set(_INACTIVE)
            return None
        try:
            target = self._target
            view = self._controls.snapshot(target.device, target.thread_id)
            if type(view) is not OwnerModelGrantView:
                raise ValueError("invalid native view")
            if view.state == "allowed":
                label = _expiry_copy(view.expires_at)
                now = self._clock()
                if label is None or type(now) not in (int, float) or not now < view.expires_at:
                    raise ValueError("no confirmed live expiry")
                self._expiry.set(label)
                if not self._confirming:
                    self._revoke_button.state(["!disabled"])
            elif view.expires_at is not None:
                raise ValueError("no expiry without a confirmed grant")
            elif view.state == "available" and not self._confirming:
                self._allow_button.state(["!disabled"])
            self._status.set(view.status_text)
            self._view = view
        except Exception:
            self._status.set(_VIEW_ERROR)
        if previous != self._view:
            self._notice.set("")  # no stale success after expiry or disconnect
        return self._view

    def _still_selected(self):
        # Check at both action boundaries (not on every idle Tk poll). A
        # nested modal may outlive the selected chat or its readable title.
        if self._selection_current is None:
            return True
        try:
            if self._selection_current() is True:
                return True
        except Exception:
            pass
        self._selection_lost = True
        self._notice.set("未更改权限。")
        self._refresh()
        return False

    def _change(self, action):
        if self._closed or self._confirming or self._controls is None or not self._still_selected():
            return
        desired = "available" if action == "allow" else "allowed"
        start = self._refresh()
        if start is None or start.state != desired:
            return
        target = self._target
        context = f"设备：{target.phone_label}\n对话：{target.thread_label}"
        if action == "allow":
            title = "允许这台设备续聊？"
            details = (f"允许它在这段对话中发消息，本次最长 {_LIMIT_MINUTES} 分钟。"
                       "不会自动共享已有聊天、其他对话、附件、记忆或工具权限。")
        else:
            title = "撤回这台设备的续聊权限？"
            details = "撤回只影响这台设备在此对话的续聊。设备仍然配对，原有状态查看权限不变。"
        self._notice.set("")
        self._confirming = True
        self._allow_button.state(["disabled"])
        self._revoke_button.state(["disabled"])
        try:
            confirmed = messagebox.askyesno(title, context + "\n\n" + details,
                                            parent=self, default="no")
        except tk.TclError:
            confirmed = False
        finally:
            self._confirming = False
        if self._closed:
            return
        if not self._still_selected():
            return
        latest = self._refresh()  # the modal nested event loop could change scope
        if confirmed is not True:
            self._notice.set("已取消，未更改权限。")
            return
        if latest != start or self._target is not target:
            self._notice.set("权限状态已变化。请核对后再操作。")
            return

        result = None
        try:
            if action == "allow":
                response = self._controls.allow(target.device, target.thread_id, confirmed=True)
                result = type(response) is OwnerModelGrantView and response.state == "allowed"
            else:
                result = self._controls.revoke(target.device, target.thread_id, confirmed=True)
        except Exception:
            pass  # do not show raw exception text, identifiers or credentials
        current = self._refresh()
        if result is True and current is not None and (
                (action == "allow" and current.state == "allowed")
                or (action == "revoke" and current.state == "available")):
            if action == "revoke" and self._on_revoked is not None:
                try:
                    self._on_revoked(target.device.device_id, target.thread_id)
                except Exception:
                    pass  # The underlying revoke already succeeded.
            self._notice.set("已允许续聊。" if action == "allow" else "已撤回续聊权限。")
        else:
            self._notice.set("没有确认这项更改。请先核对当前状态。")

    def destroy(self):
        if self._closed:
            return
        self._closed = True
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        self._target = self._controls = self._clock = self._view = self._selection_current = None
        injected_scope = self._on_revoked is not None
        self._on_revoked = None
        self._status.set("")
        self._expiry.set("")
        self._notice.set("")
        super().destroy()
        if injected_scope:
            self._status = self._expiry = self._notice = None
