"""Native desktop-only phone pairing panel; never exposed through HTTP."""
import re
import time
import tkinter as tk
from tkinter import messagebox, ttk

from mobile_pairing_owner import OwnerMobilePairing
from mobile_sessions import MAX_DEVICES

_POLL_MS = 800
_APPROVED_NOTICE = "已同意这条配对请求。"
_PHONE_CODE = re.compile(r"[0-9]{6}")


class MobilePairingDialog(tk.Toplevel):
    """A desktop owner can pair or remove devices without exposing a new route.

    Only a trusted local bootstrap may inject a transport-backed controller.
    With no controller the window explains why mobile access is unavailable.
    """

    def __init__(self, parent, controller=None, *, clock=time.monotonic, select_thread=None,
                 share_thread=None, on_revoked=None, select_attachment=None):
        if controller is not None and type(controller) is not OwnerMobilePairing:
            raise TypeError("expected a local OwnerMobilePairing controller")
        if any(fn is not None and not callable(fn) for fn in (share_thread, on_revoked, select_attachment)):
            raise TypeError("expected trusted native scope callbacks")
        super().__init__(parent)
        self.withdraw()
        self.title("手机与设备")
        self.transient(parent)
        self.resizable(True, False)
        self._injected = controller is not None
        self._controller = controller or OwnerMobilePairing()
        self._clock = clock
        self._timer = None
        self._deadline = None
        self._comparison = self._awaiting_exchange = None
        self._phones = object()
        self._device_rows = {}
        self._device_placeholder = None
        self._device_buttons = {}
        self._thread_buttons = {}
        self._share_buttons = {}
        self._attachment_buttons = {}
        self._select_attachment, self._attachment_dialog = select_attachment, None
        self._select_thread = select_thread
        self._share_thread, self._on_revoked = share_thread, on_revoked
        self._thread_dialog = None
        self._status = tk.StringVar(self)
        self._notice = tk.StringVar(self)
        self._invite_secret = tk.StringVar(self)
        self._invite_hint = tk.StringVar(self)
        self._desk_code = tk.StringVar(self)
        self._phone_code = tk.StringVar(self)

        outer = ttk.Frame(self, padding=(20, 16))
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="手机与设备", font=("TkDefaultFont", 16, "bold")).pack(anchor="w")
        ttk.Label(outer, textvariable=self._status).pack(anchor="w", pady=(4, 2))
        help_text = ("配对后，手机只能查看明确授权的任务状态。配对不代表设备在线，也不会自动共享聊天或文件。"
                     if self._injected else
                     "当前启动不能配对手机，也不能从手机发送消息或查看回复。电脑上的本地会话不受影响。")
        ttk.Label(outer, wraplength=436, justify="left", text=help_text).pack(anchor="w", pady=(0, 10))

        self._invite_button = ttk.Button(outer, text="生成一次性邀请码", command=self._new_invite)
        if self._injected:
            self._invite_button.pack(anchor="w")
        self._invite_frame = ttk.LabelFrame(outer, text="一次性邀请码", padding=8)
        ttk.Label(self._invite_frame, textvariable=self._invite_secret,
                  font="TkFixedFont", wraplength=420).pack(anchor="w")
        ttk.Label(self._invite_frame, textvariable=self._invite_hint,
                  wraplength=410, justify="left").pack(anchor="w", pady=(4, 0))
        ttk.Button(self._invite_frame, text="隐藏邀请码", command=self._hide_invite).pack(anchor="w", pady=(6, 0))

        self._compare_frame = ttk.LabelFrame(outer, text="核对正在配对的手机", padding=8)
        ttk.Label(self._compare_frame, textvariable=self._desk_code).pack(anchor="w")
        ttk.Label(self._compare_frame, text="两端号码一致时，输入手机上显示的六位码：").pack(anchor="w", pady=(3, 0))
        prompt = ttk.Frame(self._compare_frame)
        prompt.pack(fill="x", pady=(5, 0))
        self._code_entry = ttk.Entry(prompt, width=9, textvariable=self._phone_code,
                                     exportselection=False)
        self._code_entry.pack(side="left")
        self._approve_button = ttk.Button(prompt, text="同意配对", command=self._approve)
        self._approve_button.pack(side="left", padx=(8, 4))
        self._reject_button = ttk.Button(prompt, text="拒绝", command=self._reject)
        self._reject_button.pack(side="left")
        self._code_entry.bind("<Return>", self._approve_from_keyboard)

        self._awaiting_frame = ttk.Frame(outer)
        ttk.Label(self._awaiting_frame, text="请回到手机完成配对。这台手机尚未加入设备列表。",
                  wraplength=420, justify="left").pack(anchor="w")
        self._withdraw_button = ttk.Button(self._awaiting_frame, text="撤回这次配对确认…",
                                           command=self._withdraw_approval)
        self._withdraw_button.pack(anchor="w", pady=(4, 0))

        self._device_frame = ttk.LabelFrame(outer, text="已配对设备", padding=8)
        if self._injected:
            self._device_frame.pack(fill="x", pady=(10, 6))
        footer = ttk.Frame(outer)
        footer.pack(fill="x")
        self._revoke_all_button = ttk.Button(footer, text="解除全部配对", command=self._revoke_all)
        if self._injected:
            self._revoke_all_button.pack(side="left")
        close = ttk.Button(footer, text="关闭", command=self.destroy)
        close.pack(side="right")
        self._close_button = close
        ttk.Label(outer, textvariable=self._notice, wraplength=436,
                  justify="left").pack(fill="x", pady=(8, 0))

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda event: self.destroy())
        self.bind("<Unmap>", self._on_unmap, add="+")
        self.deiconify()
        if self._injected:
            self._tick()
        else:
            # An unconfigured dialog has no live state or actionable controls.
            self._refresh()
            close.focus_set()
            self.bind("<Return>", lambda event: self.destroy())

    def _tick(self):
        self._timer = None
        self._refresh()
        self._timer = self.after(_POLL_MS, self._tick)

    def _on_unmap(self, event):
        if event.widget is self:
            self._hide_invite()
            self._phone_code.set("")

    def _hide_invite(self):
        self._deadline = None
        self._invite_secret.set("")
        self._invite_hint.set("")
        self._invite_frame.pack_forget()

    def _render_devices(self, phones):
        if self._phones == phones:
            return
        self._phones = phones
        incoming = {p.device_id for p in phones or ()}
        # An OS/native popup can own focus without a Python widget object.
        focused = str(self.tk.call("focus", "-displayof", self))
        for device_id in self._device_rows.keys() - incoming:
            row = self._device_rows.pop(device_id)
            if focused.startswith(str(row) + "."):
                # The original device is gone. Never implicitly select an
                # adjacent phone or the destructive unpair-all action.
                self._close_button.focus_set()
            for actions in (self._device_buttons, self._thread_buttons, self._share_buttons, self._attachment_buttons):
                actions.pop(device_id, None)
            row.destroy()
        if self._device_placeholder is not None:
            self._device_placeholder.destroy()
            self._device_placeholder = None
        if not phones:
            text = "设备列表暂不可用" if phones is None else "暂无已配对设备"
            self._device_placeholder = ttk.Label(self._device_frame, text=text)
            self._device_placeholder.pack(anchor="w")
            return
        # Unchanged phones keep their actual widgets, bindings and focus.
        # Insert newcomers in the controller's order without repacking peers.
        for index, phone in enumerate(phones):
            if phone.device_id in self._device_rows:
                continue
            row = ttk.Frame(self._device_frame)
            next_row = next((self._device_rows[p.device_id] for p in phones[index + 1:]
                             if p.device_id in self._device_rows), None)
            row.pack(fill="x", pady=1, before=next_row)
            self._device_rows[phone.device_id] = row
            ttk.Label(row, text=phone.label).pack(side="left")
            button = ttk.Button(row, text="解除配对", command=lambda p=phone: self._revoke(p))
            button.pack(side="right")
            self._device_buttons[phone.device_id] = button
            if self._select_thread is not None:
                manage = ttk.Button(row, text="当前对话的续聊权限", command=lambda p=phone: self._open_thread(p))
                manage.pack(side="right", padx=(2, 6))
                self._thread_buttons[phone.device_id] = manage
            if self._share_thread is not None:
                share = ttk.Button(row, text="共享当前对话状态…", command=lambda p=phone: self._share(p))
                share.pack(side="right", padx=(2, 6))
                self._share_buttons[phone.device_id] = share
            if self._select_attachment is not None:
                attachments = ttk.Button(row, text="本批附件权限…", command=lambda p=phone: self._open_attachment(p))
                self._attachment_buttons[phone.device_id] = attachments

    def refresh_attachment_scope(self, *, refresh_dialog=True):
        if self._select_attachment is None:
            return
        if type(self._phones) is tuple:
            for phone in self._phones:
                button = self._attachment_buttons[phone.device_id]
                if self._attachment_target(phone) is not None:
                    if not button.winfo_manager():
                        button.pack(side="right", padx=(2, 6))
                else:
                    button.pack_forget()
        if refresh_dialog and self._attachment_dialog is not None and self._attachment_dialog.winfo_exists():
            self._attachment_dialog.refresh_scope()

    def _attachment_target(self, phone):
        if self._select_attachment is None or type(self._phones) is not tuple or phone not in self._phones:
            return None
        try:
            return self._select_attachment(phone)
        except Exception:
            return None

    def _open_attachment(self, phone):
        from mobile_attachment_owner_dialog import AttachmentDialogTarget, AttachmentOwnerDialog
        old, self._attachment_dialog = self._attachment_dialog, None
        if old is not None and old.winfo_exists():
            old.destroy()
        target = self._attachment_target(phone)
        if type(target) is not AttachmentDialogTarget:
            return
        view = self._action(lambda: target.controls.snapshot(target.phone))
        if view is None:
            self._notice.set("无法确认本批附件。请检查这台设备和当前对话的状态共享。")
            return
        self._notice.set("")
        self._attachment_dialog = AttachmentOwnerDialog(self, target, lambda: self._attachment_target(phone), view=view)

    def _share(self, phone):
        result = self._action(lambda: self._share_thread(phone, self))
        if result is True:
            self._notice.set("已共享当前对话的状态。续聊和历史原文仍要单独允许。")
        elif result is False:
            self._notice.set("未更改权限：请选中此连接绑定的对话，再核对设备。")
        self._refresh()

    def _notify_revoked(self, device_id, thread_id=None):
        if self._on_revoked is not None:
            self._action(lambda: self._on_revoked(device_id, thread_id))

    def _open_thread(self, phone):
        from mobile_model_consent_dialog import MobileModelConsentDialog

        # Do not carry an earlier device or conversation through a new selection.
        old = self._thread_dialog
        if old is not None and old.winfo_exists():
            old.destroy()
        self._thread_dialog = None
        selected = self._select_thread(phone)
        if selected is None:
            self._notice.set("请先选择一段已向这台设备共享状态、且标题可区分的对话；未更改任何权限。")
            return
        controls, target = selected
        self._notice.set("")
        self._thread_dialog = MobileModelConsentDialog(
            self, enabled=True, controls=controls, target=target,
            selection_current=lambda: self._select_thread(phone) == (controls, target),
            on_revoked=self._on_revoked,
        )

    def _refresh(self):
        """Read only a local snapshot, and never include raw errors in the UI."""
        try:
            view = self._controller.snapshot()
        except Exception:
            self._status.set("暂时无法读取本机配对状态")
            self._hide_invite()
            self._show_comparison(None)
            self._show_awaiting(None)
            self._render_devices(None)
            self.refresh_attachment_scope()
            self._invite_button.state(["disabled"])
            self._revoke_all_button.state(["disabled"])
            return False
        self._status.set(view.status_text)
        available = view.state != "unavailable"
        can_invite = available and len(view.phones) < MAX_DEVICES
        self._invite_button.state(["!disabled"] if can_invite else ["disabled"])
        # With an injected (but offline) controller, preserve local revocation,
        # including an outstanding invite which by design has no status row.
        has_controls = available or self._injected
        self._revoke_all_button.state(["!disabled"] if has_controls else ["disabled"])
        self._show_comparison(view.comparison)
        self._show_awaiting(view.awaiting_exchange)
        phones_changed = self._phones != view.phones
        self._render_devices(view.phones)
        self.refresh_attachment_scope(refresh_dialog=phones_changed)
        if self._deadline is not None:
            seconds = self._deadline - self._clock()
            if not available or view.comparison is not None or view.awaiting_exchange is not None or seconds <= 0:
                self._hide_invite()
            else:
                self._invite_hint.set(
                    f"{int(seconds + 0.999)} 秒后失效。只在自己的手机配对页面输入，不要转发或截图。"
                )
        return True

    def _show_awaiting(self, selected):
        if self._awaiting_exchange is not None and self._awaiting_exchange != selected:
            # The phone may have finished, the request expired, or a second
            # owner window replaced it. Never claim which without a receipt.
            if self._notice.get() == _APPROVED_NOTICE:
                self._notice.set("")
        self._awaiting_exchange = selected
        if selected is None:
            self._awaiting_frame.pack_forget()
        elif not self._awaiting_frame.winfo_manager():
            self._awaiting_frame.pack(fill="x", pady=(6, 0), before=self._device_frame)

    def _withdraw_approval(self):
        shown = self._awaiting_exchange
        if shown is None or not messagebox.askyesno(
            "撤回这次配对确认？", "仅撤回尚未在手机上完成的这次配对。其他已配对设备及其权限不受影响。",
            parent=self, default="no",
        ):
            return
        if not self.winfo_exists():
            return
        withdrawn = self._action(lambda: self._controller.withdraw_approval(shown, confirmed=True))
        if withdrawn is True:
            self._notice.set("已撤回这次未完成的配对。")
        elif withdrawn is False:
            self._notice.set("未能撤回这次确认，请核对当前状态。未更改任何设备。")
        self._refresh()

    def _show_comparison(self, comparison):
        if comparison != self._comparison:
            self._phone_code.set("")
        self._comparison = comparison
        if comparison is None:
            self._desk_code.set("")
            self._compare_frame.pack_forget()
        else:
            self._desk_code.set(f"本机显示：{comparison.code}")
            if not self._compare_frame.winfo_manager():
                self._compare_frame.pack(fill="x", pady=(6, 0), before=self._device_frame)

    def _action(self, callback):
        try:
            return callback()
        except Exception:
            self._notice.set("本机暂时无法完成此操作，请稍后重试。")
            return None

    def _new_invite(self):
        if not messagebox.askyesno(
            "生成邀请码", "新的邀请码会替换上一张邀请和未完成的配对请求。已配对的设备不受影响。继续？",
            parent=self, default="no",
        ):
            return
        self._hide_invite()
        started = self._clock()
        invite = self._action(lambda: self._controller.new_invitation(confirmed=True))
        if invite is None:
            self._notice.set("没有生成邀请码。连接可能未启用，或设备数已达上限。")
        else:
            self._notice.set("")
            self._deadline = started + invite.valid_for_seconds
            self._invite_secret.set(invite.secret)
            self._invite_frame.pack(fill="x", pady=(6, 0), before=self._device_frame)
        self._refresh()

    def _approve_from_keyboard(self, event):
        self._approve()
        return "break"

    def _approve(self):
        shown = self._comparison
        code = self._phone_code.get().strip()
        if shown is None:
            return
        if _PHONE_CODE.fullmatch(code) is None:
            self._notice.set("请输入手机上显示的六位数字。")
            return
        approved = self._action(lambda: self._controller.approve(shown, code))
        self._phone_code.set("")
        if approved is True:
            self._notice.set(_APPROVED_NOTICE)
        elif approved is False:
            self._notice.set("核对码不匹配，或这条请求已经失效。没有配对任何新设备。")
        self._refresh()

    def _reject(self):
        shown = self._comparison
        if shown is None:
            return
        rejected = self._action(lambda: self._controller.reject(shown))
        if rejected is True:
            self._notice.set("已拒绝这条配对请求。")
        elif rejected is False:
            self._notice.set("这条请求已不存在。")
        self._refresh()

    def _revoke(self, phone):
        if not messagebox.askyesno(
            "解除配对", f"解除 {phone.label} 的配对？这台设备会立即失去访问权限，其他设备不受影响。",
            parent=self, default="no",
        ):
            return
        revoked = self._action(lambda: self._controller.revoke(phone, confirmed=True))
        if revoked is True:
            self._notify_revoked(phone.device_id)
            self._notice.set(f"已解除 {phone.label} 的配对。")
        elif revoked is False:
            self._notice.set("这台设备已经不在配对列表。")
        self._refresh()

    def _revoke_all(self):
        if not messagebox.askyesno(
            "解除全部配对", "所有手机都会失去访问权限，尚未完成的配对和邀请码也会作废。继续？",
            parent=self, default="no",
        ):
            return
        count = self._action(lambda: self._controller.revoke_all(confirmed=True))
        if type(count) is int:
            if count > 0:
                self._notify_revoked(None)
            self._hide_invite()
            self._notice.set("已清除现有设备的配对和所有未完成的邀请。")
        self._refresh()

    def destroy(self):
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        self._hide_invite()
        self._phone_code.set("")
        self._desk_code.set("")
        self._comparison = self._awaiting_exchange = None
        injected_scope = self._share_thread is not None or self._on_revoked is not None
        self._share_thread = self._on_revoked = self._select_attachment = None
        attachment_dialog, self._attachment_dialog = self._attachment_dialog, None
        if attachment_dialog is not None and attachment_dialog.winfo_exists():
            attachment_dialog.destroy()
        super().destroy()
        self._device_rows.clear()
        self._device_placeholder = self._close_button = None
        if injected_scope:
            # Release Tk-owned variables on Tk, not on a service worker
            # that may next collect the closed window's Python references.
            self._thread_dialog = self._select_thread = None
            self._status = self._notice = self._invite_secret = self._invite_hint = None
            self._desk_code = self._phone_code = None
            self._device_buttons.clear()
            self._thread_buttons.clear()
            self._share_buttons.clear()
