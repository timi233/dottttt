"""Native desktop-only phone pairing panel; never exposed through HTTP."""
from dataclasses import dataclass
from datetime import datetime
from unicodedata import category
import re
import time
import tkinter as tk
from tkinter import messagebox, ttk

from mobile_pairing_owner import OwnerMobilePairing, PairedPhone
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
                 share_thread=None, on_revoked=None, select_attachment=None, select_history=None):
        if controller is not None and type(controller) is not OwnerMobilePairing:
            raise TypeError("expected a local OwnerMobilePairing controller")
        if any(fn is not None and not callable(fn) for fn in (share_thread, on_revoked, select_attachment, select_history)):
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
        self._history_buttons = {}
        self._select_history, self._history_dialog = select_history, None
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
        if self._history_dialog is not None and not self._history_dialog._closed:
            target = self._history_dialog._target
            if target.phone not in (phones or ()):
                self._history_dialog.close()
                self._notice.set("这台设备已不在配对列表。未更改文字记录权限。")
        incoming = {p.device_id for p in phones or ()}
        # An OS/native popup can own focus without a Python widget object.
        focused = str(self.tk.call("focus", "-displayof", self))
        for device_id in self._device_rows.keys() - incoming:
            row = self._device_rows.pop(device_id)
            if focused.startswith(str(row) + "."):
                # The original device is gone. Never implicitly select an
                # adjacent phone or the destructive unpair-all action.
                self._close_button.focus_set()
            for actions in (self._device_buttons, self._thread_buttons, self._share_buttons, self._attachment_buttons, self._history_buttons):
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
            # Keep the extra permission on a separate line rather than making
            # the device panel wider. Do not read any transcript to render rows.
            if self._select_history is not None:
                actions = ttk.Frame(row)
                actions.pack(fill="x")
                manage_history = ttk.Button(row, text="查看或撤回文字记录共享…",
                                            command=lambda p=phone: self._open_history(p))
                manage_history.pack(anchor="e", pady=(2, 5))
                self._history_buttons[phone.device_id] = manage_history
                row = actions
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

    def _open_history(self, phone):
        previous, self._history_dialog = self._history_dialog, None
        if previous is not None:
            previous.close()
        if type(self._phones) is not tuple or phone not in self._phones or self._select_history is None:
            return
        target = self._action(lambda: self._select_history(phone))
        view = self._action(lambda: target.controls.snapshot(phone)) if target is not None else None
        if not HistoryReadDialog.can_review(target, view):
            self._notice.set("没有可核对的文字记录权限。请先选中该会话，并向这台手机共享会话状态。")
            return
        self._notice.set("")
        self._history_dialog = HistoryReadDialog(self, target, view, lambda: self._select_history(phone),
                                                self._notice.set)

    def refresh_history_selection(self):
        if self._history_dialog is not None:
            self._history_dialog.check_selection()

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
        dialog, self._history_dialog = self._history_dialog, None
        if dialog is not None:
            dialog.close()
        self._select_history = None
        self._history_buttons.clear()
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


# Native-only owner comparison; never loaded as a browser authority.
_HISTORY_ID = re.compile("[a-f0-9]{32}")
_HISTORY_LABELS = {"assistant": "助手", "user": "你"}


def _history_renderable(value):
    return type(value) is str and all(c in "\n\t" or category(c) not in ("Cc", "Cf", "Cs") for c in value)


@dataclass(frozen=True, repr=False)
class HistoryReadTarget:
    controls: object
    phone: PairedPhone
    thread: str
    title: str
    selection_revision: int

    def __post_init__(self):
        from mobile_first_party_host import HistoryViewControls
        if (type(self.controls) is not HistoryViewControls or type(self.phone) is not PairedPhone
                or type(self.thread) is not str or not _HISTORY_ID.fullmatch(self.thread)
                or self.controls._thread_id != self.thread or type(self.title) is not str
                or type(self.selection_revision) is not int):
            raise ValueError("expected an exact selected phone history target")


class HistoryReadDialog(tk.Toplevel):
    @staticmethod
    def can_review(target, view):
        from mobile_first_party_host import HISTORY_CHARS, HISTORY_ROWS, HistoryLine, HistoryOwnerView
        return (type(target) is HistoryReadTarget and type(view) is HistoryOwnerView
                and view.thread_id == target.thread and view.device_id == target.phone.device_id
                and view.state in ("ready", "shared", "empty") and type(view.messages) is tuple
                and len(view.messages) <= HISTORY_ROWS
                and all(type(row) is HistoryLine and row.role in _HISTORY_LABELS and type(row.text) is str
                        and len(row.text) <= HISTORY_CHARS for row in view.messages))

    def __init__(self, parent, target, view, current_selection, notice):
        from mobile_first_party_host import HISTORY_SECONDS
        if not self.can_review(target, view):
            raise ValueError("expected an exact native snapshot")
        super().__init__(parent)
        self.withdraw()
        self.title("手机只读查看文字记录")
        self.transient(parent)
        self._target, self._view = target, view
        self._current, self._notice = current_selection, notice
        self._timer, self._closed = None, False
        self._deadline = time.monotonic() + 60
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _event: (self.close(), "break")[1])
        self.bind("<Unmap>", self._unmap, add="+")
        body = ttk.Frame(self, padding=(14, 12))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="手机只读查看文字记录", font=("TkDefaultFont", 15, "bold")).pack(anchor="w")
        title = target.title if (_history_renderable(target.title) and target.title.strip()
                                  and len(target.title) <= 80 and "\n" not in target.title
                                  and "\t" not in target.title) else "当前选中的会话"
        summary = ttk.Label(body, text=f"设备：{target.phone.label}\n会话：{title}（尾号 {target.thread[-8:]}）",
                            justify="left", wraplength=400)
        summary.pack(anchor="w", pady=(4, 6))
        limits = ttk.Label(body, text=f"只共享下方已核对的普通文字，最长 {HISTORY_SECONDS // 60} 分钟。"
                           "新消息不会加入；不含文件、记忆或模型回答，也不允许手机发消息。"
                           "部分普通消息可能因长度或来源无法列入。", wraplength=400, justify="left")
        limits.pack(anchor="w", pady=(0, 5))
        area = ttk.LabelFrame(body, text=f"只读范围 · 共 {len(view.messages)} 条", padding=5)
        self._preview = preview = tk.Text(area, height=10, width=36, wrap="word", padx=7, pady=4,
                                         exportselection=False, takefocus=True, undo=False, font="TkDefaultFont")
        bar = ttk.Scrollbar(area, orient="vertical", command=preview.yview)
        preview.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        preview.pack(side="left", fill="both", expand=True)
        preview.tag_configure("caption", font=("TkDefaultFont", 10, "bold"), foreground="#285249",
                              spacing1=5, spacing3=3)
        reviewable = bool(view.messages)
        for index, line in enumerate(view.messages, 1):
            preview.insert("end-1c", f"{index} · {_HISTORY_LABELS[line.role]}\n", ("caption",))
            if not _history_renderable(line.text):
                reviewable = False
                preview.insert("end-1c", "（这条文字含不可见控制字符）\n")
                continue
            start = preview.index("end-1c")
            preview.insert("end-1c", line.text, ())
            reviewable = (preview.get(start, "end-1c") == line.text) and reviewable
            preview.insert("end-1c", "\n", ())
        preview.configure(state="disabled")
        if view.state == "shared":
            try:
                expiry = datetime.fromtimestamp(view.expires_at).strftime("%H:%M:%S")
            except (OSError, OverflowError, ValueError):
                expiry = "未知"
            status = "正在共享，仅此设备可读。本机到期时间：" + expiry
        elif view.state == "empty" or not view.messages:
            status = "当前没有符合范围的普通文字。不会共享未列出的内容。"
        elif not reviewable:
            status = "无法完整、准确地显示原文，本次不共享。"
        else:
            status = "尚未共享。请核对设备、会话和文字，再决定是否允许查看。"
        status_label = ttk.Label(body, text=status, wraplength=400, justify="left")
        def fit(event):
            for label in (summary, limits, status_label):
                label.configure(wraplength=max(160, event.width - 14))
        body.bind("<Configure>", fit)
        footer = ttk.Frame(body)
        # Reserve actionable controls before allocating the scrollable text
        # area; a small window or larger system font must not hide Close.
        footer.pack(side="bottom", fill="x", pady=(6, 0))
        status_label.pack(side="bottom", fill="x", pady=(5, 1))
        area.pack(fill="both", expand=True)
        self._cancel = ttk.Button(footer, text="关闭", command=self.close)
        self._cancel.pack(side="left")
        self._action = ttk.Button(footer, text="撤回只读共享" if view.state == "shared" else "允许查看这段文字",
                                  command=self._decide)
        self._action.pack(side="right")
        if view.state != "shared" and (view.state != "ready" or not reviewable):
            self._action.state(["disabled"])
        self._grantable = view.state == "ready" and reviewable
        self.deiconify()
        self._cancel.focus_set()
        self._timer = self.after(500, self._tick)

    def check_selection(self, *, compare_target=True):
        if self._closed:
            return False
        try:
            current = (time.monotonic() < self._deadline and (not compare_target or self._current() == self._target)
                       and (self._view.state != "shared" or time.time() < self._view.expires_at))
        except Exception:
            current = False
        if not current:
            self._notice("设备、会话或有效期已变化。请重新打开核对，未更改权限。")
            self.close()
        return current

    def _tick(self):
        self._timer = None
        # A passive Tk timer does not take the database/workspace locks or
        # reload raw history. Device loss and a thread switch are notified by
        # the devices panel; a click always rechecks the actual target.
        if self.check_selection(compare_target=False):
            self._timer = self.after(500, self._tick)

    def _unmap(self, event):
        if event.widget is self:
            self.close()

    def _decide(self):
        if not self.check_selection():
            return
        view, target = self._view, self._target
        if view.state != "shared" and not self._grantable:
            return
        notice = self._notice
        # Read-only native review, then act only on the exact view that was
        # actually rendered. A changed selection/revision or changed preview
        # may never be silently refreshed and authorized on this click.
        try:
            method = target.controls.revoke if view.state == "shared" else target.controls.grant
            result = method(target.phone, confirmed=True, _shown=view)
        except Exception:
            result = False
        native_result = ("已撤回此设备的只读共享。" if view.state == "shared"
                         else "已允许这台手机查看核对过的固定文字，最长 2 分钟。")
        self.close()
        notice(native_result if result is True else "原预览或权限已变化。请重新核对，未确认更改。")

    def close(self):
        if self._closed:
            return
        self._closed = True
        timer, self._timer = self._timer, None
        if timer is not None:
            self.after_cancel(timer)
        self._view = self._target = self._current = self._notice = None
        self._preview.configure(state="normal")
        self._preview.delete("1.0", "end")
        super().destroy()
        self._preview = self._action = self._cancel = None

    destroy = close
