"""Native presentation for one independently provisioned enrolled handset.

No browser authority, listener startup, credential enrollment, conversation
share, text permission, or settings/CLI opt-in is provided by this window.
"""
from dataclasses import dataclass, field
import re
from threading import current_thread, main_thread
from time import monotonic
import tkinter as tk
from tkinter import ttk

from mobile_enrolled_conversation_scope import _EnrolledConversationOwner
from mobile_enrolled_pairing import _Candidate
from mobile_enrolled_pairing_listener import _EnrolledPairingListener
from mobile_enrolled_phone_joined import _REFUSED
from mobile_pairing_owner import OwnerComparison, OwnerInvitation, PairedPhone


_CODE = re.compile(r"[0-9]{6}")
_DELAY_MS = 500


@dataclass(frozen=True, slots=True)
class _PairingView:
    state: str
    pairing_page: str | None = field(default=None, repr=False, kw_only=True)
    comparison: OwnerComparison | None = field(default=None, repr=False)
    phone: PairedPhone | None = None
    abandonment: _Candidate | None = field(default=None, repr=False)


_UNAVAILABLE = _PairingView("unavailable")


def checked_pairing_listener(owner, listener):
    if (type(owner) is not _EnrolledConversationOwner or not owner._local()
            or type(listener) is not _EnrolledPairingListener or listener is not owner._host
            or listener._pairing is not owner._pairing or owner._pairing._transport is not listener
            or owner._pairing._scope_owner is not owner or not owner._current()):
        raise ValueError("手机与设备需要同一本机试点的已登记私有连接。")
    return listener


def _read_view(owner, listener):
    pairing = owner._pairing
    if not pairing._lock.acquire(False):
        return _UNAVAILABLE
    try:
        checked_pairing_listener(owner, listener)
        with pairing._tx(app=owner, read_fence=True) as (db, now):
            candidate = owner._phone(db, now)
            if candidate is not None:
                # Use the same durable CONFIRM proof as conversation sharing.
                # A successful REDEEM or six-digit approval isn't enough.
                view = _PairingView("paired", phone=PairedPhone(candidate.device))
            elif pairing._candidate is not None:
                held = pairing._candidate
                pending = pairing._candidate_state(db, held)
                provisional = pending == held.pending_until and pairing._activation is None
                if provisional and now < pending and monotonic() < held.local_deadline:
                    view = _PairingView("waiting", abandonment=held)
                else:
                    view = _PairingView("ended", abandonment=held if provisional else None)
            elif pairing._pending(now):
                view = (_PairingView("waiting") if pairing._approved else
                        _PairingView("comparison", comparison=pairing._shown))
            elif not pairing._recovery_available(db):
                view = _PairingView("budget_exhausted")
            else:
                view = _PairingView("idle", pairing_page=listener.pairing_page())
        return view
    except _REFUSED:
        return _UNAVAILABLE
    finally:
        pairing._lock.release()


class _EnrolledPairingDialog(tk.Toplevel):
    def __init__(self, parent, owner, listener):
        super().__init__(parent)
        self.withdraw()
        self.title("手机与设备")
        self.transient(parent)
        self.resizable(False, False)
        self._parent, self._owner, self._listener = parent, owner, listener
        self._timer = self._deadline = self._comparison = self._abandonment = None
        self._closed = False
        self._state = tk.StringVar(self)
        self._notice = tk.StringVar(self)
        self._invite = tk.StringVar(self)
        self._countdown = tk.StringVar(self)
        self._pairing_page = tk.StringVar(self)
        self._desktop_code = tk.StringVar(self)
        self._phone_code = tk.StringVar(self)
        self._paired_phone = tk.StringVar(self)

        outer = ttk.Frame(self, padding=(20, 16))
        outer.pack(fill="both", expand=True)
        wrap = max(240, min(436, self.winfo_screenwidth() - 100))
        ttk.Label(outer, text="手机与设备", font=("TkDefaultFont", 16, "bold")).pack(anchor="w")
        ttk.Label(outer, textvariable=self._state, font=("TkDefaultFont", 11, "bold"),
                  wraplength=wrap, justify="left").pack(fill="x", pady=(6, 4))
        ttk.Label(outer, text="配对只确认这台设备。不共享旧消息或附件，也不允许手机发消息。"
                            "需要时，在会话里另行授权。",
                  wraplength=wrap, justify="left").pack(fill="x", pady=(0, 10))
        self._make_invite = ttk.Button(outer, text="生成一次性邀请码", command=self._new_invite)
        self._make_invite.pack(anchor="w")

        self._invite_frame = ttk.LabelFrame(outer, text="一次性邀请码", padding=(9, 7))
        self._address = ttk.Frame(self._invite_frame)
        ttk.Label(self._address, text="在已登记的本机测试浏览器打开：").pack(anchor="w")
        address_row = ttk.Frame(self._address)
        address_row.pack(fill="x")
        ttk.Entry(address_row, textvariable=self._pairing_page, state="readonly", exportselection=False,
                  width=32).pack(side="left", fill="x", expand=True)
        self._copy_page = ttk.Button(address_row, text="复制地址", command=self._copy_pairing_page)
        self._copy_page.pack(side="right", padx=(4, 0))
        ttk.Label(self._address, text="仅限本机回环，另一台手机不能直接使用这个地址。打开页面后，再输入下方的邀请码。",
                  wraplength=wrap - 15, justify="left").pack(fill="x", pady=(2, 7))
        self._invite_box = ttk.Entry(self._invite_frame, textvariable=self._invite, state="readonly", exportselection=False,
                  font="TkFixedFont", width=35)
        self._invite_box.pack(fill="x")
        ttk.Label(self._invite_frame, textvariable=self._countdown, wraplength=wrap - 15,
                  justify="left").pack(fill="x", pady=(5, 0))

        self._comparison_frame = ttk.LabelFrame(outer, text="核对另一端的号码", padding=(9, 7))
        ttk.Label(self._comparison_frame, textvariable=self._desktop_code, font="TkFixedFont").pack(anchor="w")
        ttk.Label(self._comparison_frame, text="请输入手机显示的六位数字，号码一致再同意。", wraplength=wrap - 15,
                  justify="left").pack(fill="x", pady=(5, 4))
        actions = ttk.Frame(self._comparison_frame)
        actions.pack(fill="x")
        self._code_entry = ttk.Entry(actions, textvariable=self._phone_code, width=9, exportselection=False)
        self._code_entry.pack(side="left")
        self._approve = ttk.Button(actions, text="同意配对", command=self._approve_comparison)
        self._approve.pack(side="left", padx=(8, 4))
        self._decline = ttk.Button(actions, text="拒绝", command=self._deny_comparison)
        self._decline.pack(side="left")

        self._abandon = ttk.Button(outer, text="放弃这次未完成配对", command=self._abandon_provisional)
        self._device = ttk.LabelFrame(outer, text="已配对设备", padding=(9, 7))
        ttk.Label(self._device, textvariable=self._paired_phone).pack(anchor="w")
        self._footer = ttk.Frame(outer)
        self._footer.pack(fill="x", pady=(12, 0))
        ttk.Label(self._footer, textvariable=self._notice, wraplength=wrap - 88,
                  justify="left").pack(side="left", fill="x", expand=True)
        self._leave = ttk.Button(self._footer, text="关闭", command=self.destroy)
        self._leave.pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", self._escape, add="+")
        self.bind("<Unmap>", self._hide, add="+")
        self._refresh()
        self.deiconify()
        self._leave.focus_set()
        self._timer = self.after(_DELAY_MS, self._poll)

    def _escape(self, _event):
        self.destroy()
        return "break"

    def _hide(self, event):
        if event.widget is self and not self._closed:
            self._clear_invite()
            self._show_comparison(None)
            self._show_abandonment(None)

    def _clear_invite(self):
        self._deadline = None
        self._invite.set("")
        self._countdown.set("")
        self._pairing_page.set("")
        self._address.pack_forget()
        self._copy_page.configure(text="复制地址")
        self._invite_frame.pack_forget()

    def _copy_pairing_page(self):
        # Clipboard changes only on the user's click, after rereading the
        # exact live pairing view. Never copy the invite or any session data.
        if not self._visible() or self._deadline is None:
            return
        address = self._pairing_page.get()
        if (not address or self._refresh().pairing_page != address
                or self._deadline is None or self._pairing_page.get() != address):
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(address)
        except tk.TclError:
            self._copy_page.configure(text="未能复制")
        else:
            self._copy_page.configure(text="已复制地址")

    def _show_comparison(self, comparison):
        if comparison is not self._comparison:
            self._phone_code.set("")
        self._comparison = comparison
        if comparison is None:
            self._desktop_code.set("")
            self._comparison_frame.pack_forget()
        else:
            self._desktop_code.set("电脑显示：" + comparison.code)
            if not self._comparison_frame.winfo_manager():
                self._comparison_frame.pack(fill="x", before=self._footer, pady=(8, 0))

    def _show_abandonment(self, attempt):
        self._abandonment = attempt
        if attempt is None:
            self._abandon.pack_forget()
        elif not self._abandon.winfo_manager():
            self._abandon.pack(anchor="w", before=self._footer, pady=(8, 0))

    def _poll(self):
        self._timer = None
        if self._closed:
            return
        if self.winfo_viewable() and self._parent.winfo_viewable():
            self._refresh()
        self._timer = self.after(_DELAY_MS, self._poll)

    def _refresh(self):
        view = _read_view(self._owner, self._listener)
        state = view.state
        self._state.set({
            "idle": "尚未配对",
            "comparison": "等待核对配对码",
            "waiting": "电脑已同意，请回到手机确认。尚未完成配对。",
            "paired": "设备已配对 · 不代表当前在线",
            "ended": "本次配对已失效或已结束，未恢复之前的授权。",
            "budget_exhausted": "本次私有配对已达到尝试上限。请结束当前连接后，从新的浏览会话重新开始。",
            "unavailable": "暂时无法核对配对状态；没有显示上次结果。",
        }[state])
        self._make_invite.state(["!disabled" if state == "idle" else "disabled"])
        self._show_comparison(view.comparison)
        self._show_abandonment(view.abandonment)
        if view.phone is None:
            self._paired_phone.set("")
            self._device.pack_forget()
        else:
            self._notice.set("")
            self._paired_phone.set(view.phone.label)
            if not self._device.winfo_manager():
                self._device.pack(fill="x", before=self._footer, pady=(8, 0))
        if self._deadline is not None:
            remaining = self._deadline - monotonic()
            if state != "idle" or remaining <= 0:
                self._clear_invite()
            else:
                if view.pairing_page is not None:
                    self._pairing_page.set(view.pairing_page)
                    if not self._address.winfo_manager():
                        self._address.pack(fill="x", before=self._invite_box)
                    hint = "只在上面的配对页输入，不要转发。"
                else:
                    self._address.pack_forget()
                    self._pairing_page.set("")
                    hint = "本次没有配对网页入口，仅供已配置的配对客户端使用。不要转发。"
                self._countdown.set(f"{int(remaining + .999)} 秒后失效。" + hint)
        return view

    def _visible(self):
        return (not self._closed and self.winfo_viewable() and self._parent.winfo_viewable())

    def _new_invite(self):
        if not self._visible() or self._refresh().state != "idle":
            return
        self._clear_invite()
        starts = monotonic()
        invite = self._owner._pairing.new_invitation(confirmed=True)
        if type(invite) is not OwnerInvitation or not self._visible():
            self._notice.set("未生成邀请码，请核对本机的私有连接。")
        else:
            self._notice.set("")
            self._deadline = starts + invite.valid_for_seconds
            self._invite.set(invite.secret)
            self._invite_frame.pack(fill="x", before=self._footer, pady=(8, 0))
        self._refresh()

    def _approve_comparison(self):
        shown, code = self._comparison, self._phone_code.get().strip()
        if not self._visible() or type(shown) is not OwnerComparison:
            return
        if self._refresh().comparison is not shown:
            self._notice.set("这次核对已变化，请以当前配对码为准。")
            return
        if _CODE.fullmatch(code) is None:
            self._notice.set("请输入手机显示的六位数字。")
            return
        accepted = self._owner._pairing.approve(shown, code, confirmed=True)
        self._phone_code.set("")
        self._notice.set("关闭此窗口不会取消手机端尚待完成的确认。" if accepted else
                         "号码不匹配或请求已失效，未同意配对。")
        self._refresh()

    def _deny_comparison(self):
        shown = self._comparison
        if not self._visible() or type(shown) is not OwnerComparison or self._refresh().comparison is not shown:
            return
        declined = self._owner._pairing.reject(shown, confirmed=True)
        self._notice.set("已拒绝该配对请求。" if declined else "该配对请求已经变化。")
        self._refresh()

    def _abandon_provisional(self):
        shown = self._abandonment
        if not self._visible() or type(shown) is not _Candidate:
            return
        if self._refresh().abandonment is not shown:
            self._notice.set("这次配对已经变化，请核对当前状态。")
            return
        abandoned = self._owner._pairing.abandon_provisional(shown, confirmed=True)
        self._notice.set("已放弃这次未完成配对。要重新配对，请生成新的邀请码。" if abandoned else
                         "暂时不能安全放弃这次配对，请重新核对。")
        if self._refresh().state == "budget_exhausted" and abandoned:
            self._notice.set("已放弃这次未完成配对。")

    def destroy(self):
        if self._closed:
            return
        self._closed = True
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        self._clear_invite()
        self._phone_code.set("")
        self._show_comparison(None)
        self._show_abandonment(None)
        self._parent = self._owner = self._listener = None
        super().destroy()


def open_native_enrolled_pairing_dialog(*, enabled=False, parent=None, owner=None, listener=None):
    """Use only the exact already-provisioned listener and native owner."""
    if enabled is not True:
        return None
    if current_thread() is not main_thread() or type(parent) is not tk.Tk:
        raise ValueError("手机与设备须由本机主窗口打开。")
    checked_pairing_listener(owner, listener)
    if not parent.winfo_viewable():
        return None
    return _EnrolledPairingDialog(parent, owner, listener)
