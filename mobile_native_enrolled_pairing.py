"""Native presentation for one independently provisioned enrolled handset.

No browser authority, listener startup, credential enrollment, conversation
share, text permission, or settings/CLI opt-in is provided by this window.
"""
from dataclasses import dataclass, field
import re
from threading import current_thread, main_thread
from time import monotonic
from weakref import WeakKeyDictionary, ref
import tkinter as tk
from tkinter import ttk

from mobile_enrolled_conversation_scope import _EnrolledConversationOwner
from mobile_enrolled_pairing import _Candidate
from mobile_enrolled_pairing_listener import _EnrolledPairingListener
from mobile_enrolled_phone_joined import _REFUSED
from mobile_pairing_owner import OwnerComparison, OwnerInvitation, PairedPhone


_CODE = re.compile(r"[0-9]{6}")
_DELAY_MS = 500
_PRIVATE_REVIEWS = WeakKeyDictionary()  # Weak values, only local Tk/native review ownership.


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
    def __init__(self, parent, owner, listener, *, view_current=None, on_invitation=None):
        super().__init__(parent)
        self._view_current, self._on_invitation = view_current, on_invitation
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
        if on_invitation is not None:
            ttk.Label(outer, text="退出本窗口试点时只取消本窗口生成、尚无人认领的邀请码。关闭这张配对窗口不会取消它，也不会取消已经开始的配对。",
                      wraplength=wrap, justify="left").pack(fill="x", pady=(0, 6))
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
        if self._view_current is not None and not self._view_current():
            self.destroy()
            return
        if self._visible():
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
        return (not self._closed and self.winfo_viewable() and self._parent.winfo_viewable()
                and (self._view_current is None or self._view_current()))

    def _new_invite(self):
        if not self._visible() or self._refresh().state != "idle":
            return
        self._clear_invite()
        starts = monotonic()
        invite = self._owner._pairing.new_invitation(confirmed=True)
        if type(invite) is OwnerInvitation and self._on_invitation is not None:
            self._on_invitation(invite)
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
        self._parent = self._owner = self._listener = self._view_current = self._on_invitation = None
        super().destroy()


def open_native_enrolled_pairing_dialog(*, enabled=False, parent=None, owner=None, listener=None,
                                       view_current=None, on_invitation=None):
    """Use only the exact already-provisioned listener and native owner."""
    if enabled is not True:
        return None
    if current_thread() is not main_thread() or type(parent) is not tk.Tk:
        raise ValueError("手机与设备须由本机主窗口打开。")
    if type(listener) is _EnrolledPairingListener and getattr(listener, "_private_binding", None) is not None:
        # This existing invitation presenter is the verified loopback pilot.
        # Never use its address/help or issue invitations for a new physical
        # endpoint merely because a private listener candidate was prepared.
        raise ValueError("私有直连候选尚未通过真机验收；未开启此配对面板。")
    checked_pairing_listener(owner, listener)
    if (not parent.winfo_viewable()
            or view_current is not None and (not callable(view_current) or not view_current())
            or on_invitation is not None and (view_current is None or not callable(on_invitation))):
        return None
    return _EnrolledPairingDialog(parent, owner, listener, view_current=view_current, on_invitation=on_invitation)


class _PrivateEndpointOwnerReview:
    """One local review of a preflighted, still-unmounted source-only endpoint.

    It never starts or changes a socket, grants access, discovers a device,
    or calls an activation callback. The native caller must separately take
    the exact, independently rechecked confirmation and perform any future
    approved startup. This is not a remote reachability or device trust receipt.
    """

    def __init__(self, parent, pairing, listener, config, checked, capture):
        self._parent, self._pairing, self._capture = parent, pairing, capture
        self._listener, self._config = listener, config
        self._pin = pairing._phone_pin
        self._shown = checked
        self._limit = monotonic() + 60
        self._timer = None
        self._approved = self._consumed = False
        self.window = None
        self._copy = None
        self._approve = self._cancel = self._notice = None

    @staticmethod
    def key(review):
        from mobile_enrolled_phone_loopback import EnrolledPrivateEndpointReview
        if type(review) is not EnrolledPrivateEndpointReview:
            return None
        return (review.interface_name, review.interface_index, review.interface_cidr, review.peer_ipv4,
                review.origin, review.port, review.server_leaf_sha256, review.server_issuer_sha256,
                review.phone_leaf_sha256, review.phone_issuer_sha256)

    def _waiting(self):
        try:
            parent, pairing = self._parent, self._pairing
            return (current_thread() is main_thread() and not self._consumed
                    and parent is not None and parent.winfo_viewable()
                    and monotonic() < self._limit and pairing._phone_pin is self._pin
                    and not pairing._closed and pairing._transport is None)
        except (AttributeError, tk.TclError, RuntimeError):
            return False

    def _recheck(self):
        if not self._waiting():
            return False
        try:
            current = self._capture()
            shown = self._shown
            return (self.key(current) is not None and self.key(current) == self.key(shown)
                    and current._identity == shown._identity
                    and len(current._contexts) == len(shown._contexts)
                    and all(actual is expected for actual, expected in zip(current._contexts, shown._contexts))
                    and self._waiting())
        except Exception:
            return False

    def open(self):
        win = self.window = tk.Toplevel(self._parent)
        win.withdraw()
        win.title("核对指定私有连接（源码试点）")
        win.transient(self._parent)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _event: (self.close(), "break")[1])
        win.bind("<Unmap>", self._unmapped, add="+")
        win.bind("<Destroy>", self._destroyed, add="+")
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill="both", expand=True)
        # Reserve explicit actions before the scrollable fields, even on a
        # small screen or with larger system fonts.
        actions = ttk.Frame(body)
        actions.pack(side="bottom", fill="x", pady=(5, 0))
        self._cancel = ttk.Button(actions, text="取消", command=self.close)
        self._cancel.pack(side="left")
        self._cancel.bind("<Return>", lambda _event: (self.close(), "break")[1])
        self._approve = ttk.Button(actions, text="确认本次端点核对", command=self.confirm)
        self._approve.pack(side="right")
        self._approve.bind("<Return>", lambda _event: (self.confirm(), "break")[1])
        self._notice = ttk.Label(body, justify="left", wraplength=390)
        self._notice.pack(side="bottom", anchor="w", pady=(4, 0))
        ttk.Label(body, text="核对指定私有连接", font=("TkDefaultFont", 15, "bold")).pack(anchor="w")
        ttk.Label(body, text="仅 Linux 源码试点。以下为本机预检过的指定端点和证书公开身份。"
                  "确认不启动连接、不配对、不允许读取消息；真机可达与其信任状态尚未验证。",
                  wraplength=390, justify="left").pack(anchor="w", pady=(4, 6))
        frame = ttk.LabelFrame(body, text="只核对此次指定接口、对端与证书", padding=5)
        frame.pack(fill="both", expand=True)
        text = self._copy = tk.Text(frame, width=38, height=14, wrap="char", padx=8, pady=6,
                                    exportselection=False, undo=False, font="TkDefaultFont")
        scroll = ttk.Scrollbar(frame, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        text.tag_configure("label", font=("TkDefaultFont", 10, "bold"), spacing1=4)
        review, pin = self._shown, self._pin
        fields = (
            ("指定 Linux 接口", review.interface_name),
            ("接口索引", str(review.interface_index)),
            ("电脑固定地址（CIDR）", review.interface_cidr),
            ("指定手机对端 IPv4", review.peer_ipv4),
            ("指定 HTTPS 源", review.origin),
            ("固定端口", str(review.port)),
            ("已登记电脑标签", pin.desktop),
            ("已登记手机标签", pin.handset),
            ("电脑证书叶 SHA-256", review.server_leaf_sha256),
            ("电脑证书签发者 SHA-256", review.server_issuer_sha256),
            ("手机证书叶 SHA-256（预先登记）", review.phone_leaf_sha256),
            ("手机证书签发者 SHA-256（预先登记）", review.phone_issuer_sha256),
        )
        for label, value in fields:
            text.insert("end-1c", label + "\n", ("label",))
            start = text.index("end-1c")
            text.insert("end-1c", value, ())
            if text.get(start, "end-1c") != value:
                self.close()
                return
            text.insert("end-1c", "\n", ())
        text.configure(state="disabled")
        win.deiconify()
        self._cancel.focus_set()
        self._tick()

    def _tick(self):
        self._timer = None
        if self.window is None:
            return
        if not self._waiting():
            self.close()
            return
        self._notice.configure(text=f"本次核对剩余 {max(1, int(self._limit - monotonic() + .999))} 秒。"
                                    "请先确认接口和设备证书。")
        self._timer = self.window.after(250, self._tick)

    def confirm(self):
        if self.window is None or self._approved or self._consumed:
            return
        if not self._recheck():
            self.close()
            return
        self._approved = True
        # No callback to startup. The separate caller may only take the
        # freshly rechecked review, once, before the original deadline.
        self._hide()

    def take_confirmation(self, *, pairing, listener, private_endpoint):
        """One exact native UI acknowledgment; never a reusable grant.

        The caller must still hold the original in-process handles. Do not
        transfer the review's private socket or TLS context bindings back out.
        Any future listener startup independently rechecks its own inputs.
        """
        if current_thread() is not main_thread():
            return False
        result = (self._approved and not self._consumed and pairing is self._pairing
                  and listener is self._listener and private_endpoint is self._config and self._recheck())
        self.close()
        return result is True

    def _unmapped(self, event):
        if event.widget is self.window:
            self.close()

    def _destroyed(self, event):
        if event.widget is self.window:
            timer, self._timer = self._timer, None
            if timer is not None:
                try:
                    event.widget.after_cancel(timer)
                except tk.TclError:
                    pass
            self.window = self._copy = self._approve = self._cancel = self._notice = None
            self.close()

    def _hide(self):
        win, text, timer = self.window, self._copy, self._timer
        self.window = self._copy = self._timer = self._approve = self._cancel = self._notice = None
        if win is not None:
            try:
                if timer is not None:
                    win.after_cancel(timer)
                if text is not None:
                    text.configure(state="normal")
                    text.delete("1.0", "end")
                win.destroy()
            except tk.TclError:
                pass

    def close(self):
        pairing = self._pairing
        if pairing is not None:
            prior = _PRIVATE_REVIEWS.get(pairing)
            if prior is not None and prior() is self:
                _PRIVATE_REVIEWS.pop(pairing, None)
        self._consumed = True
        self._approved = False
        self._parent = self._pairing = self._pin = self._shown = self._capture = None
        self._listener = self._config = None
        self._hide()


def open_native_enrolled_private_endpoint_review(*, enabled=False, parent=None, pairing=None,
                                                  listener=None, private_endpoint=None, fixed_port=None,
                                                  trusted_name_binding=None, probe_tls=None,
                                                  expected_server_leaf_sha256=None,
                                                  expected_server_issuer_sha256=None):
    """Before any start, present only an exact verified local native proposal.

    The caller has already supplied all independent inputs, including an
    already prepared socket. Never use an address from a message or browser;
    never bind, listen, provision trust, import secrets or query nearby peers
    in this dialog. A positive native receipt is one-shot and non-authorizing:
    only the separate source-pilot listener factory can perform later startup.
    """
    if enabled is not True:
        return None
    from mobile_enrolled_pairing import _EnrolledPairing
    from mobile_enrolled_phone_identity import _exact_phone_sni
    from mobile_enrolled_phone_loopback import (
        EnrolledPrivateEndpoint, review_enrolled_private_endpoint,
    )
    if (current_thread() is not main_thread() or type(parent) is not tk.Tk
            or type(pairing) is not _EnrolledPairing or type(private_endpoint) is not EnrolledPrivateEndpoint):
        raise ValueError("本机核对需要指定的私有端点与已登记设备。")
    if not parent.winfo_viewable():
        return None
    prior = _PRIVATE_REVIEWS.get(pairing)
    pending = prior() if prior is not None else None
    if pending is not None:
        if pending._waiting():
            return None  # This native pairing has one pending or untaken confirmation.
        pending.close()
    pin = pairing._phone_pin
    expected = (private_endpoint.interface_name, private_endpoint.interface_index,
                private_endpoint.interface_cidr, private_endpoint.peer_ipv4,
                pin.origin, fixed_port, expected_server_leaf_sha256, expected_server_issuer_sha256,
                pin.client_sha256, pin.issuer_sha256)

    def capture():
        if not pairing._lock.acquire(False):
            return None
        try:
            if (pairing._closed or pairing._transport is not None or pairing._scope_owner is not None
                    or pairing._phone_pin is not pin or not _exact_phone_sni(pairing._listener)):
                return None
            with pairing._tx(read_fence=True):
                reviewed = review_enrolled_private_endpoint(
                    enabled=True, confirmed=True, listener=listener, endpoint=pairing.endpoint,
                    phone=pairing._listener, fixed_port=fixed_port, trusted_name_binding=trusted_name_binding,
                    desktop_tls=pairing._desktop._tls, probe_tls=probe_tls,
                    expected_server_leaf_sha256=expected_server_leaf_sha256,
                    expected_server_issuer_sha256=expected_server_issuer_sha256,
                    private_endpoint=private_endpoint)
                if _PrivateEndpointOwnerReview.key(reviewed) != expected:
                    return None
            return reviewed
        except _REFUSED:
            return None
        finally:
            pairing._lock.release()

    shown = capture()
    if shown is None:
        return None
    view = _PrivateEndpointOwnerReview(parent, pairing, listener, private_endpoint, shown, capture)
    _PRIVATE_REVIEWS[pairing] = ref(view)
    try:
        view.open()
    except tk.TclError:
        view.close()
    return view if view.window is not None else None
