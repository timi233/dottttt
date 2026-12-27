"""Explicit one-new-message control for an already-shared enrolled desktop scope.

This widget neither mounts the text channel nor admits a message. The exact
native caller owns its configured channel; the window never sees wire selectors.
"""
import tkinter as tk
from tkinter import messagebox

from mobile_enrolled_conversation_scope import EnrolledConversationGrant
from mobile_enrolled_text import EnrolledTextPermission, _EnrolledText, _SCOPE_SECONDS


def checked_channel(owner, channel):
    if (type(channel) is not _EnrolledText or channel._owner is not owner
            or channel._pairing is not owner._pairing or channel._pairing._text_channel is not channel
            or channel._closed or channel._permission is not None
            or not callable(getattr(channel, "snapshot", None))):
        raise ValueError("手机单条消息需要属于同一本机试点的待用文本通道。")
    return channel


class _NativeEnrolledSend:
    def __init__(self, desktop, channel):
        self._desktop, self._channel = desktop, channel
        self._scope = self._permit = self._ticket = None
        self._verified = False
        app = desktop._app
        self.frame = app.ttk.LabelFrame(app.attachment_area.master, text="手机发消息（试点）", padding=(7, 5))
        self._status = tk.StringVar(master=app.root)
        app.ttk.Label(self.frame, textvariable=self._status,
                      wraplength=360, justify="left").pack(anchor="w")
        row = app.ttk.Frame(self.frame)
        row.pack(fill="x", pady=(3, 0))
        self._allow = app.ttk.Button(row, text="允许从手机发一条新消息", command=self.open)
        self._allow.pack(side="left")
        self._revoke = app.ttk.Button(row, text="撤回发送许可", command=self.revoke)
        self._revoke.pack(side="right")

    def _active_scope(self):
        desktop, scope = self._desktop, self._scope
        return (desktop is not None and type(scope) is EnrolledConversationGrant
                and self._verified and desktop._grant is scope
                and desktop._owner._grant is scope
                and desktop._selected(desktop._revision, scope.thread))

    def _snapshot(self):
        if not self._active_scope():
            return "unavailable"
        # The canonical owner owns acquisition of its non-reentrant lock.
        # Never call snapshot while already holding the pairing gate.
        return self._channel.snapshot(self._scope)

    def _owns_permission(self):
        permit = self._permit
        return (type(permit) is EnrolledTextPermission and permit.scope is self._scope
                and self._channel._permission is permit)

    def sync(self, scope, *, verified=True):
        if self._desktop is None:
            return
        if scope is not self._scope:
            self.retire()
            self._scope = scope
        self._verified = verified is True
        if scope is None:
            return
        if not self.frame.winfo_manager():
            self.frame.pack(fill="x", before=self._desktop._app.attachment_area, pady=(0, 4))
        state = self._snapshot()
        if self._permit is not None and not self._owns_permission():
            self._permit = None
        if state == "off" and self._permit is not None:
            self._revoke_permission()  # Expired or missing durable row; never renew.
        if state in ("available", "used") and not self._owns_permission():
            note = "本窗口未建立这项发送许可，不能接管。"
        else:
            note = {
                "off": "发送许可未开启。连接状态共享不会自动启用发送。",
                "available": "已允许一条新消息及对应回复；不代表手机已发送。",
                "used": "本次一条额度已使用；不代表回复已经完成。",
                "unavailable": "暂时无法核对手机发送许可。",
            }.get(state, "暂时无法核对手机发送许可。")
        self._status.set(note)
        self._allow.state(["!disabled" if state == "off" and self._ticket is None else "disabled"])
        self._revoke.state(["!disabled" if self._owns_permission() else "disabled"])

    def _shown_title(self):
        if not self._active_scope():
            return None
        from literal_fields import _unsafe
        app = self._desktop._app
        row = app.thread_rows[app.threads.curselection()[0]]
        title = row.get("title")
        return title if type(title) is str and title.strip() and not _unsafe(title) else None

    def open(self):
        if self._ticket is not None or self._snapshot() != "off":
            return
        desktop, scope = self._desktop, self._scope
        revision = desktop._revision
        title = self._shown_title()
        if title is None:
            return
        ticket = self._ticket = object()
        try:
            decision = messagebox.askyesno(
                "允许从手机发一条新消息？",
                f"{scope.phone.label}\n会话：{' '.join(title.split())[:128]}\n会话编号：{scope.thread}\n\n"
                "不会共享旧消息。只允许这台手机在当前会话发一条新文字，"
                "并读取这条消息对应的回复。不会共享附件、记忆或其他会话，也不会调用工具。"
                f"\n\n许可最多 {_SCOPE_SECONDS} 秒，并且仅在当前连接状态共享仍有效时允许，之后可以撤回。",
                parent=desktop._root, default="no")
        except tk.TclError:
            decision = False
        if self._desktop is not desktop or self._ticket is not ticket:
            return
        self._ticket = None
        if (decision is not True or self._scope is not scope or desktop._revision != revision
                or self._shown_title() != title or self._snapshot() != "off"):
            self.sync(self._scope, verified=self._verified)
            return
        permit = self._channel.allow_send(scope, confirmed=True)
        if type(permit) is EnrolledTextPermission:
            if permit.scope is scope and self._active_scope() and desktop._revision == revision:
                self._permit = permit
            else:
                self._channel.revoke_send(permit, confirmed=True)
        self.sync(scope, verified=self._verified)

    def _revoke_permission(self):
        permit, self._permit = self._permit, None
        if permit is not None:
            self._channel.revoke_send(permit, confirmed=True)

    def revoke(self):
        if self._desktop is None or not self._owns_permission():
            return
        self._revoke_permission()
        self.sync(self._scope, verified=self._verified)

    def retire(self, *, destroying=False):
        self._ticket = None
        self._revoke_permission()
        self._scope, self._verified = None, False
        if not destroying and self.frame.winfo_manager():
            self.frame.pack_forget()

    def close(self, *, destroying=False):
        self.retire(destroying=destroying)
        if not destroying:
            self.frame.destroy()
        self._desktop = self._channel = self.frame = self._status = self._allow = self._revoke = None
