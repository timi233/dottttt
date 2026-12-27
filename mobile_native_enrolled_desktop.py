"""Opt-in enrolled mobile controls on the existing Unix desktop view.

Requires a trusted, already-started local service and its exact enrolled owner.
Does not start a service or listener, provision a handset, load CA material,
mount a text channel or change the installed entry. Use on the Tk main thread in a pilot.
"""
from datetime import datetime
import socket
import sqlite3
import sys
from threading import current_thread, main_thread
from time import monotonic
import tkinter as tk
from unicodedata import category

from assistant_desktop import row_id
from mobile_enrolled_conversation_scope import EnrolledConversationGrant, _EnrolledConversationOwner
from mobile_native_enrolled_share_dialog import open_native_enrolled_conversation_review
from mobile_enrolled_phone_joined import _REFUSED
from mobile_pairing_owner import PairedPhone


_IDLE = "共享手机连接状态…"
_GRANTED = "连接状态已共享"
_NOT_SHARED = "未共享手机连接状态。配对不代表手机在线。"
_DELAY = 500


def _service_port(service, owner):
    from server import ThreadingHTTPServer
    from unix_launcher import _OwnedService

    if (sys.platform != "linux" or type(service) is not _OwnedService
            or type(owner) is not _EnrolledConversationOwner or not owner._local() or owner._closed
            or owner._pairing._scope_owner is not owner
            # The R72 private endpoint is a source-only candidate; this
            # ordinary loopback pilot must not implicitly mount it as ready.
            or getattr(owner._host, "_private_binding", None) is not None
            or service._chat_selection is not None or service._desktop_outbound is not None
            or not service.available.is_set() or service.finished.is_set() or not service.worker.is_alive()):
        return None
    app_server = service.server
    if (type(app_server) is not ThreadingHTTPServer or app_server.workbench is not owner._work
            or app_server.assistant.store is not owner._app or app_server.assistant.model is not None):
        return None
    try:
        sock, port = app_server.socket, app_server.server_port
        if (type(port) is int and 1 <= port <= 65535
                and sock is app_server._listening_socket and sock.family == socket.AF_INET
                and sock.getsockname() == app_server.server_address == ("127.0.0.1", port)
                and sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) != 0
                and owner._current()):
            return port
    except (OSError, ValueError, AttributeError, RuntimeError):
        pass
    return None


def _current_grant(owner, grant):
    """Exact scope probe; a busy desktop must not announce a verified grant."""
    pairing = owner._pairing
    if not pairing._lock.acquire(blocking=False):
        return None
    try:
        with pairing._tx(app=owner) as (db, now):
            device = owner._phone(db, now)
            return device is not None and owner._ready(db, now, device) is grant
    except sqlite3.OperationalError as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        return None if type(code) is int and (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) else False
    except _REFUSED:
        return False
    finally:
        pairing._lock.release()


class _EnrolledDesktopControls:
    def __init__(self, app, service, owner, send_channel=None, pairing_listener=None,
                 preview_history=False, share_history=False, *, attached_trial=False):
        self._app, self._service, self._owner = app, service, owner
        self._root = app.root
        self._revision = 0
        self._review = self._ticket = self._grant = self._timer = None
        self._closed = False
        self._pairing_listener, self._pairing_view = pairing_listener, None
        self._attached_trial, self._detach_button = attached_trial, None
        self._view_proof = app._owned_window_identity if attached_trial else None
        self._view_invalid = False
        self._invite_ticket = None
        self._invite_cancelled = False
        self._original_mobile = {key: str(app.mobile_button.cget(key)) for key in ("text", "state", "command")}
        self._installed_mobile_command = None
        self._send = None
        if send_channel is not None:
            from mobile_native_enrolled_send import _NativeEnrolledSend
            self._send = _NativeEnrolledSend(self, send_channel)
        self._history_preview = (_LocalEnrolledHistoryPreview(self, share=share_history)
                                 if preview_history is True or share_history is True else None)
        self._revoke_button = app.ttk.Button(app.mobile_button.master, text="撤回手机共享",
                                             command=self.revoke_current)
        self._share_button = app.mobile_button
        if pairing_listener is not None:
            app.mobile_button.configure(command=self.open_pairing)
            self._share_button = app.ttk.Button(app.mobile_button.master)
            self._share_button.pack(side="right", padx=(4, 0))
        self._share_button.configure(text=_IDLE, command=self.open)
        self._installed_mobile_command = str(app.mobile_button.cget("command"))
        if attached_trial:
            app.mobile_button.configure(text="手机与设备（试点）")
            self._detach_button = app.ttk.Button(app.mobile_button.master, text="退出本窗口手机试点",
                                                  command=self._exit_trial)
            self._detach_button.pack(side="right", padx=(4, 0))
        # The existing UnixWindow already routes genuine activate() calls
        # through this mutually exclusive native-mobile lifecycle slot.
        app._outbound_ui = self
        self._unmap_id = self._root.bind("<Unmap>", self._on_unmap, add="+")
        self._destroy_id = self._root.bind("<Destroy>", self._on_destroy, add="+")
        self._write_status(_NOT_SHARED)

    def _view_current(self):
        """Bind later native actions to this exact original ordinary view."""
        if self._closed or self._view_invalid:
            return False
        try:
            port = _service_port(self._service, self._owner)
            good = (self._app._outbound_ui is self and port is not None and port == self._app.api.port
                    and (not self._attached_trial or (
                        self._app._owned_window_identity is self._view_proof
                        and self._view_proof.matches(self._app, self._service, port)
                        and self._view_proof.matches_source(self._owner._source))))
        except (OSError, RuntimeError, AttributeError, ValueError):
            good = False
        if not good and self._attached_trial:
            self._view_invalid = True  # Never revive a witnessed mismatched view.
        return good

    def open_pairing(self):
        if self._closed or self._pairing_listener is None or not self._root.winfo_viewable():
            return
        if not self._view_current():
            self._close_pairing()
            self._write_status("本机手机连接未启用或已停止。")
            return
        view = self._pairing_view
        if view is not None and not view._closed:
            view.deiconify()
            view.lift()
            return
        from mobile_native_enrolled_pairing import open_native_enrolled_pairing_dialog
        try:
            self._pairing_view = open_native_enrolled_pairing_dialog(
                enabled=True, parent=self._root, owner=self._owner, listener=self._pairing_listener,
                view_current=self._view_current if self._attached_trial else None,
                on_invitation=self._remember_invitation if self._attached_trial else None)
        except (ValueError, tk.TclError):
            self._write_status("本机手机连接未启用或已停止。")

    def _remember_invitation(self, issued):
        if self._attached_trial and not self._closed:
            self._invite_ticket = self._owner._pairing._track_view_invitation(self._owner, issued)

    def _exit_trial(self):
        # This is the deliberate whole-trial exit button, distinct from
        # closing/hiding the pairing dialog or an implicit window teardown.
        ticket, self._invite_ticket = self._invite_ticket, None
        if self._attached_trial and not self._closed and ticket is not None:
            self._invite_cancelled = self._owner._pairing._cancel_unused_view_invitation(
                self._owner, ticket, confirmed=True)
        self.close()

    def _close_pairing(self):
        view, self._pairing_view = self._pairing_view, None
        if view is not None and not view._closed:
            view.destroy()

    def _write_status(self, text):
        if not self._closed:
            self._app.status.set(text)

    def _show_grant(self, active, *, verified=True):
        if self._closed:
            return
        label = (_GRANTED if verified else "共享状态待核对") if active else _IDLE
        self._share_button.configure(text=label, state="disabled" if active else "normal")
        if active:
            if not self._revoke_button.winfo_manager():
                self._revoke_button.pack(side="right", padx=(4, 0))
        elif self._revoke_button.winfo_manager():
            self._revoke_button.pack_forget()
        if self._send is not None:
            self._send.sync(self._grant if active else None, verified=verified)
        if self._history_preview is not None:
            self._history_preview.sync(self._grant if active else None, verified=verified)

    def _selected(self, revision, thread_id):
        try:
            app, owner = self._app, self._owner
            selection = app.threads.curselection()
            return (not self._closed and app._outbound_ui is self and not owner._closed
                    and not self._service.finished.is_set() and revision == self._revision
                    and self._root.winfo_viewable() and type(thread_id) is str and app.chat_id == thread_id
                    # A native Listbox can move before its virtual selection
                    # event, and the view can reconnect before its periodic
                    # grant check. Neither old view is a current owner review.
                    and len(selection) == 1 and 0 <= selection[0] < len(app.thread_rows)
                    and row_id(app.thread_rows[selection[0]]) == thread_id
                    and sum(row_id(row) == thread_id for row in app.thread_rows) == 1
                    and self._view_current())
        except (tk.TclError, AttributeError):
            return False

    def open(self):
        if self._closed or self._ticket is not None or self._grant is not None:
            return
        app, owner = self._app, self._owner
        revision, thread_id = self._revision, app.chat_id
        if not self._selected(revision, thread_id):
            self._write_status("请先选中一个已有会话；没有共享。")
            return
        if not self._view_current():
            self._write_status("本机手机连接试点未开启或已停止；没有共享。")
            return
        phone = owner.phone()
        if type(phone) is not PairedPhone:
            self._write_status("没有找到这次试点中已确认的配对设备；没有共享。")
            return
        ticket = self._ticket = (revision, thread_id, phone)

        def selected(shown_phone, shown_thread):
            return (self._ticket is ticket and shown_phone is phone and shown_thread == thread_id
                    and self._selected(revision, thread_id))

        window = open_native_enrolled_conversation_review(
            enabled=True, parent=self._root, owner=owner, phone=phone, thread_id=thread_id,
            selection_current=selected, on_result=lambda grant: self._result(ticket, grant))
        if self._ticket is ticket:
            if window is None:
                self._ticket = None
                self._write_status("本机未能核对这台手机和当前会话；没有共享。")
            else:
                self._review = window

    def _result(self, ticket, grant):
        revision, thread_id, phone = ticket
        if (self._ticket is not ticket or not self._selected(revision, thread_id)
                or type(grant) is not EnrolledConversationGrant or grant is not self._owner._grant
                or grant.thread != thread_id or grant.phone is not phone):
            if type(grant) is EnrolledConversationGrant:
                self._owner.revoke(grant, confirmed=True)
            if self._ticket is ticket:
                self._ticket = self._review = None
                self._write_status(_NOT_SHARED)
            return
        self._ticket = self._review = None
        self._grant = grant
        self._show_grant(True)
        self._write_status("已共享当前会话的连接状态。这一步不授权手机发消息或读取回复。")
        self._timer = self._root.after(_DELAY, self._check_grant, revision, thread_id)

    def _check_grant(self, revision, thread_id):
        self._timer = None
        grant = self._grant
        if grant is None:
            return
        if (not self._selected(revision, thread_id) or grant is not self._owner._grant
                or monotonic() >= grant._deadline
                or not self._view_current()):
            self._retire()
            return
        live = _current_grant(self._owner, grant)
        if live is False:
            self._retire()
            return
        self._show_grant(True, verified=live is True)
        self._timer = self._root.after(_DELAY, self._check_grant, revision, thread_id)

    def _retire(self, *, destroying=False):
        self._revision += 1
        timer, self._timer = self._timer, None
        review, self._review = self._review, None
        grant, self._grant = self._grant, None
        self._ticket = None
        if self._send is not None:
            self._send.retire(destroying=destroying)
        if self._history_preview is not None:
            self._history_preview.retire(destroying=destroying)
        if grant is not None:
            self._owner.revoke(grant, confirmed=True)
        if review is not None:
            review.close()
        if timer is not None:
            try:
                self._root.after_cancel(timer)
            except tk.TclError:
                pass
        if not destroying and (review is not None or grant is not None):
            self._show_grant(False)
            self._write_status("本次共享已结束。若需要，请重新核对设备和会话。")

    def selection_changed(self):
        """Called before the existing UnixWindow changes its actual thread."""
        if not self._closed:
            self._retire()

    def revoke_current(self):
        """End only this view's exact metadata permission, not the pairing."""
        if not self._closed and self._grant is not None:
            self._retire()

    def _on_unmap(self, event):
        if event.widget is self._root and not self._closed:
            self._close_pairing()
            self._retire()

    def _on_destroy(self, event):
        if event.widget is self._root:
            self.close(destroying=True)

    def close(self, *, destroying=False):
        if self._closed:
            return
        self._close_pairing()
        self._retire(destroying=destroying)
        self._closed = True
        if self._send is not None:
            self._send.close(destroying=destroying)
            self._send = None
        if self._history_preview is not None:
            self._history_preview.close(destroying=destroying)
            self._history_preview = None
        if not destroying:
            self._root.unbind("<Unmap>", self._unmap_id)
            self._root.unbind("<Destroy>", self._destroy_id)
            self._revoke_button.destroy()
            if self._share_button is not self._app.mobile_button:
                self._share_button.destroy()
            if self._detach_button is not None:
                self._detach_button.destroy()
            button = self._app.mobile_button
            if str(button.cget("command")) == self._installed_mobile_command:
                # Restore the actual ordinary readiness/control callback.
                button.configure(**self._original_mobile)
                if self._installed_mobile_command != str(self._original_mobile["command"]):
                    button.deletecommand(self._installed_mobile_command)
            self._app.status.set(("本窗口已退出试点，未被认领的邀请码已取消；共享和发送许可已结束。"
                                  if self._invite_cancelled else
                                  "本窗口已退出试点，共享和发送许可已结束；其他邀请码或已开始的配对不变。")
                                 if self._attached_trial else "手机连接试点已关闭。")
        if self._app._outbound_ui is self:
            self._app._outbound_ui = None
        self._app = self._service = self._owner = self._root = self._revoke_button = None
        self._pairing_listener = self._share_button = self._detach_button = self._view_proof = self._invite_ticket = None


def attach_enrolled_desktop_pilot(*, enabled=False, app=None, service=None, owner=None):
    """Mount metadata review on a host-owned existing window, never a route.

    The trusted Linux host had to supply the exact service at view creation.
    This already-paired variant does not expose invitation or SEND controls.
    The first click opens the existing native review, not a grant.
    """
    if enabled is not True:
        return None
    from unix_launcher import _OwnedWindowIdentity

    refusal = "无法核对本机窗口与已配对试点；未开启手机共享。"
    if current_thread() is not main_thread():
        raise ValueError(refusal)
    port = _service_port(service, owner)
    proof = getattr(app, "_owned_window_identity", None)
    if (port is None or type(proof) is not _OwnedWindowIdentity or not proof.matches(app, service, port)
            or type(app.root) is not tk.Tk or app._outbound_ui is not None
            or app._mobile_pairing is not None or app._mobile_thread_access is not None
            or owner._grant is not None or owner._shown is not None):
        raise ValueError(refusal)
    try:
        dialog = app._mobile_dialog
        if (not app.root.winfo_viewable() or dialog is not None and dialog.winfo_exists()
                or not app.chat_id or not any(row_id(row) == app.chat_id for row in app.thread_rows)):
            raise ValueError(refusal)
    except tk.TclError:
        raise ValueError(refusal) from None
    # Do not let an in-flight pairing operation stall the main Tk thread
    # and then mount the pilot after the original attempt should have failed.
    if type(owner.phone(wait=False)) is not PairedPhone:
        raise ValueError(refusal)
    return _EnrolledDesktopControls(app, service, owner)


def attach_enrolled_desktop_trial(*, enabled=False, confirmed=False, app=None, service=None,
                                  owner=None, pairing_listener=None, send_channel=None):
    """Borrow an explicitly preconfigured text trial into its existing owner view.

    No service startup, SQLite connection, permission, enrollment, invitation
    or provider call at mount. The trusted source host retains ownership of the
    preexisting listener/owner/channel and ordinary backend. This neither
    attests to its original SQLite first open nor makes same-UID replacement
    safe. Only later individual owner clicks can use the existing proof flows.
    """
    if enabled is not True or confirmed is not True:
        return None
    from unix_launcher import _OwnedWindowIdentity
    from mobile_enrolled_phone_request import PhoneRequestAction as Action
    from mobile_native_enrolled_pairing import checked_pairing_listener
    from mobile_native_enrolled_send import checked_channel

    refusal = "无法核对现有本机窗口与待用手机试点；没有共享或发送。"
    if current_thread() is not main_thread():
        raise ValueError(refusal)
    try:
        port = _service_port(service, owner)
        proof = getattr(app, "_owned_window_identity", None)
        if (port is None or type(proof) is not _OwnedWindowIdentity
                or not proof.matches(app, service, port) or not proof.matches_source(owner._source)
                or type(app.root) is not tk.Tk or not app.root.winfo_viewable()
                or app._outbound_ui is not None or app._mobile_pairing is not None
                or app._mobile_thread_access is not None or app.root.grab_current() is not None
                or app._mobile_dialog is not None and app._mobile_dialog.winfo_exists()
                or app._readiness_dialog is not None and not app._readiness_dialog.preview.closed):
            raise ValueError(refusal)
        selection = app.threads.curselection()
        if (len(selection) != 1 or not 0 <= selection[0] < len(app.thread_rows)
                or row_id(app.thread_rows[selection[0]]) != app.chat_id
                or sum(row_id(row) == app.chat_id for row in app.thread_rows) != 1
                or not app.mobile_button.winfo_viewable() or app.mobile_button.instate(["disabled"])):
            raise ValueError(refusal)
        checked_pairing_listener(owner, pairing_listener)
        checked_channel(owner, send_channel)
        pair = owner._pairing
        if not pair._lock.acquire(False):
            raise ValueError(refusal)
        try:
            page = pairing_listener._assets.get(Action.ENROLLED_PAIR_PAGE.value)
            # Never take over another pending invitation. A previously
            # confirmed pairing remains subject to later real proof checks.
            if (_service_port(service, owner) != port or pair._closed
                    or pairing_listener._private_binding is not None or pairing_listener._history_enabled
                    or owner._split_thread is not None or send_channel._relay is not None
                    or send_channel._store is not owner._app
                    or owner._grant is not None or owner._shown is not None
                    or owner._history_grant is not None or owner._history_shown is not None
                    or send_channel._permission is not None or send_channel._queued
                    or send_channel._worker is not None and send_channel._worker.is_alive()
                    or pair._invite is not None or pair._claim is not None or pair._shown is not None
                    or (pair._candidate is None) != (pair._activation is None)
                    or page is None or b'data-enrolled-text="on"' not in page.reply.body
                    or b'data-enrolled-readiness="on"' not in page.reply.body
                    or b'data-enrolled-history="off"' not in page.reply.body
                    or not all(action.value in pairing_listener._assets for action in (
                        Action.ENROLLED_PAIR_TEXT, Action.ENROLLED_PAIR_TEXT_CONTROLLER))):
                raise ValueError(refusal)
        finally:
            pair._lock.release()
    except (OSError, RuntimeError, AttributeError, ValueError, tk.TclError):
        raise ValueError(refusal) from None
    return _EnrolledDesktopControls(app, service, owner, send_channel, pairing_listener,
                                     attached_trial=True)


def open_enrolled_desktop_pilot(*, enabled=False, root=None, service=None, owner=None,
                                 send_channel=None, pairing_listener=None, preview_history=False, share_history=False):
    """Return the existing Unix desktop with explicit metadata controls.

    The caller owns the already-open root, local service and enrolled owner.
    A separately mounted exact send_channel only exposes a separate native
    approval control; it never authorizes sending just by being supplied.
    Supplying this same exact preflighted pairing_listener explicitly mounts
    enrolled pairing on the usual 手机与设备 button. It does not provision an
    endpoint, alter the ordinary launcher, or imply any consent.
    Explicit preview_history only allows a local owner to inspect positively
    attributed ordinary messages for this verified scope. It never grants.
    Separately supplying share_history=True requires the exact already enabled
    direct history listener. That opt-in only mounts controls, not authority;
    an additional explicit native review is still required for each snapshot.
    Call before the GUI loop and close the view before stopping either owner.
    With no explicit injection, build the usual Unix window instead; this
    module adds no installed/CLI/environment opt-in or default app behavior.
    """
    if enabled is not True:
        return None
    if current_thread() is not main_thread() or type(root) is not tk.Tk:
        raise ValueError("手机连接试点只在本机主窗口中开启。")
    port = _service_port(service, owner)
    if port is None or owner._grant is not None or owner._shown is not None:
        raise ValueError("无法核对本机服务与待用的手机连接试点；未打开试点窗口。")
    if send_channel is not None:
        from mobile_native_enrolled_send import checked_channel
        checked_channel(owner, send_channel)
    if pairing_listener is not None:
        from mobile_native_enrolled_pairing import checked_pairing_listener
        checked_pairing_listener(owner, pairing_listener)
    if (type(preview_history) is not bool or
            preview_history and not _LocalEnrolledHistoryPreview.local_supported(owner)):
        raise ValueError("文字预览仅在已验证本机试点可用，不提供手机记录共享。")
    if (type(share_history) is not bool or share_history and (preview_history
            or owner._history_grant is not None or owner._history_shown is not None
            or not _LocalEnrolledHistoryPreview.direct_supported(owner))):
        raise ValueError("手机文字记录阅览需要已启用且独立核验的直接连接；未开启共享。")
    from unix_launcher import _window
    app = _window(root, port)
    _EnrolledDesktopControls(app, service, owner, send_channel, pairing_listener,
                             preview_history, share_history)
    return app


class _LocalEnrolledHistoryPreview:
    """Separate native owner review, local-only unless direct mTLS was opted in.

    Existing coordinator delivery is never a confidential history transport.
    The exact direct listener retains authority independently of the UI.
    """

    @staticmethod
    def local_supported(owner):
        from mobile_enrolled_text import _EnrolledText
        channel = owner._pairing._text_channel
        return (owner._local() and not owner._closed and owner._split_thread is None
                and (channel is None or type(channel) is _EnrolledText and channel._relay is None))

    @staticmethod
    def direct_supported(owner):
        from mobile_enrolled_pairing_listener import _EnrolledPairingListener
        listener = owner._host
        return (_LocalEnrolledHistoryPreview.local_supported(owner)
                and type(listener) is _EnrolledPairingListener
                and listener._pairing is owner._pairing and owner._pairing._scope_owner is owner
                and owner._pairing._transport is listener and listener._current()
                and getattr(listener, "_history_enabled", False) is True)

    def __init__(self, desktop, *, share=False):
        self._desktop, self._share = desktop, share
        self._permit = self._shown = self._review_revision = self._approve_button = None
        self._scope = self._popup = self._preview = None
        self._verified = False
        self._opening = False
        self._opened_at = 0.0
        self._result_notice = ""
        app = desktop._app
        self.frame = app.ttk.LabelFrame(app.attachment_area.master,
                    text="手机文字记录阅览（直接连接试点）" if share else "在电脑核对文字（试点）",
                    padding=(7, 5))
        self._notice_label = app.ttk.Label(self.frame,
                      text="尚未允许读取记录。不会自动共享。" if share else "这一步仅限本机核对，手机不可见。",
                      wraplength=350, justify="left")
        self._notice_label.pack(anchor="w")
        actions = app.ttk.Frame(self.frame)
        actions.pack(fill="x", pady=(3, 0))
        self._button = app.ttk.Button(actions, text="核对并允许阅读固定文字…" if share else
                                      "在电脑核对可阅览文字…", command=self.open)
        self._button.pack(side="left")
        self._revoke_button = None
        if share:
            self._revoke_button = app.ttk.Button(actions, text="撤回只读共享", command=self.revoke)
            self._revoke_button.pack(side="right")
            self._revoke_button.state(["disabled"])

    def _supported(self):
        desktop = self._desktop
        return (desktop is not None and (self.direct_supported(desktop._owner) if self._share
                                         else self.local_supported(desktop._owner)))

    def _notice(self, text):
        if self._notice_label is not None:
            self._notice_label.configure(text=text)

    def _selected(self, scope, revision):
        desktop = self._desktop
        return (desktop is not None and self._scope is scope and self._verified
                and type(scope) is EnrolledConversationGrant and desktop._grant is scope
                and desktop._owner._grant is scope
                and monotonic() < scope._deadline
                and self._supported()
                and desktop._selected(revision, scope.thread))

    def sync(self, scope, *, verified):
        desktop = self._desktop
        if desktop is None:
            return
        if scope is not self._scope:
            self.retire()
            self._scope = scope
        self._verified = verified is True
        if scope is None or not self._supported():
            self.retire()
            return
        if not self.frame.winfo_manager():
            self.frame.pack(fill="x", before=desktop._app.attachment_area, pady=(0, 4))
        active = self._selected(scope, desktop._revision)
        # Only the existing metadata timer updates this panel. The candidate
        # preview is never recomputed in the background; an already granted
        # snapshot may need the owner's existing bounded integrity check.
        if not active or monotonic() >= self._opened_at + 60 or (
                self._shown is not None and monotonic() >= self._shown._deadline):
            self._close_popup()
        if self._share:
            self._update_grant(active)
        available = (active and not self._opening and self._permit is None
                     and (not self._share or desktop._owner._history_grant is None))
        self._button.state(["!disabled" if available else "disabled"])

    def _update_grant(self, active):
        permit = self._permit
        owner = self._desktop._owner
        if permit is not None and owner._history_grant is not permit:
            self._permit = permit = None
        verified = (permit is not None and active and owner.history_current(permit))
        if permit is not None and owner._history_grant is not permit:
            self._permit = permit = None
            verified = False
        if permit is not None:
            try:
                expiry = datetime.fromtimestamp(permit.expires).strftime("%H:%M:%S")
            except (ValueError, OverflowError, OSError):
                expiry = "无法核对"
            self._notice(f"已允许此设备读取核对过的固定文字，本机到期时间 {expiry}。"
                         "不代表手机在线或已经收到。" if verified else
                         "读取许可暂无法核对，仍可撤回。未确认手机收到文字。")
        elif owner._history_grant is not None:
            self._notice("此窗口未建立现有文字许可，不能接管；可撤回连接状态结束试点。")
        else:
            self._notice(self._result_notice or "尚未允许读取记录。不会自动共享。")
        self._revoke_button.state(["!disabled" if permit is not None else "disabled"])

    def _dismiss(self, shown):
        if self._share and shown is not None and self._desktop is not None:
            self._desktop._owner.dismiss_history_review(shown)

    def _revoke_permit(self):
        permit, self._permit = self._permit, None
        if permit is not None:
            owner = self._desktop._owner
            retired = owner.revoke_history(permit, confirmed=True)
            if owner._history_grant is permit:
                self._permit = permit  # Keep the exact revoke action available.
                return False
            return retired is True and owner._history_grant is None
        return False

    def revoke(self):
        if not self._share or self._desktop is None or self._permit is None:
            return
        retired = self._revoke_permit()
        if retired:
            self._result_notice = "已撤回只读共享。手机发送权限和电脑记录不变。"
        self.sync(self._scope, verified=self._verified)

    @staticmethod
    def _renderable(value):
        return type(value) is str and all(c in "\n\t" or category(c) not in ("Cc", "Cf", "Cs")
                                         for c in value)

    def open(self):
        desktop = self._desktop
        if desktop is None or self._opening or self._share and (self._permit is not None
                or desktop._owner._history_grant is not None):
            return
        scope, revision = self._scope, desktop._revision
        if (not self._selected(scope, revision) or
                _service_port(desktop._service, desktop._owner) != desktop._app.api.port):
            self._close_popup()
            return
        if self._popup is not None:
            self._popup.lift()
            return
        # No reused UI label, no HTTP or SEND proof. The existing native
        # controller snapshots only this exact paired metadata scope.
        from mobile_enrolled_conversation_scope import EnrolledHistoryReview
        from mobile_first_party_host import HistoryLine, HISTORY_CHARS, HISTORY_ROWS
        self._result_notice = ""
        self._opening = True
        try:
            shown = desktop._owner.history_review(scope, preview_only=not self._share)
        except Exception:
            shown = None
        finally:
            self._opening = False
        if (not self._selected(scope, revision) or type(shown) is not EnrolledHistoryReview
                or shown._scope is not scope or shown.phone is not scope.phone or shown.thread != scope.thread
                or not self._renderable(shown.title) or not 1 <= len(shown.title) <= 256
                or any(c in shown.title for c in "\n\t")
                or type(shown.messages) is not tuple or len(shown.messages) > HISTORY_ROWS
                or any(type(line) is not HistoryLine or line.role not in ("user", "assistant")
                       or not self._renderable(line.text) or not 1 <= len(line.text) <= HISTORY_CHARS
                       for line in shown.messages)):
            self._dismiss(shown)
            desktop._write_status("本机未能核对这段文字，未开启手机阅览。")
            return
        if not self._selected(scope, revision):
            self._dismiss(shown)
            return
        if self._share:
            if monotonic() >= shown._deadline or desktop._owner._history_shown is not shown:
                self._dismiss(shown)
                return
            self._shown, self._review_revision = shown, revision
        self._opened_at = monotonic()
        try:
            self._render(shown.title, shown.messages, scope)
        except tk.TclError:
            self._close_popup()
            desktop._write_status("原文未能准确显示，未开启共享。")

    def approve(self, expected):
        from mobile_enrolled_conversation_scope import EnrolledHistoryGrant
        desktop, shown, scope = self._desktop, self._shown, self._scope
        if shown is not expected:
            return  # A retired popup's old command may never act on a replacement.
        if (not self._share or desktop is None or shown is None or self._popup is None
                or not shown.messages or desktop._owner._history_shown is not shown
                or not self._selected(scope, self._review_revision)
                or monotonic() >= shown._deadline or
                _service_port(desktop._service, desktop._owner) != desktop._app.api.port):
            self._close_popup()
            return
        revision = self._review_revision
        try:
            grant = desktop._owner.grant_history(shown, confirmed=True)
        finally:
            self._close_popup()
        if type(grant) is EnrolledHistoryGrant:
            if (grant._scope is scope and grant.phone is scope.phone and grant.thread == scope.thread
                    and self._selected(scope, revision) and desktop._owner._history_grant is grant):
                self._permit = grant
            else:
                desktop._owner.revoke_history(grant, confirmed=True)
        self.sync(scope, verified=self._verified)
        if self._permit is None and desktop._owner._history_grant is None:
            self._result_notice = "原预览或权限已变化，未确认共享。请重新核对。"
            self._notice(self._result_notice)

    def _render(self, title, lines, scope):
        app = self._desktop._app
        win = self._popup = tk.Toplevel(app.root)
        win.withdraw()
        heading = "核对本次手机只读范围" if self._share else "仅本机预览（手机不可见）"
        win.title(heading)
        win.transient(app.root)
        win.protocol("WM_DELETE_WINDOW", self._close_popup)
        win.bind("<Escape>", lambda _event: (self._close_popup(), "break")[1])
        win.bind("<Unmap>", self._hidden, add="+")
        win.bind("<Destroy>", self._destroyed, add="+")
        outer = app.ttk.Frame(win, padding=(14, 12))
        outer.pack(fill="both", expand=True)
        actions = app.ttk.Frame(outer)
        actions.pack(side="bottom", fill="x", pady=(5, 0))
        close = app.ttk.Button(actions, text="不共享" if self._share else "关闭预览",
                               command=self._close_popup)
        close.pack(side="left")
        close.bind("<Return>", lambda _event: (self._close_popup(), "break")[1])
        if self._share:
            # Freeze the exact window's native preview object, not a mutable
            # panel lookup. A queued old command cannot approve a new review.
            expected = self._shown
            self._approve_button = app.ttk.Button(actions, text="允许读取这段文字",
                                                  command=lambda: self.approve(expected))
            self._approve_button.pack(side="right")
            self._approve_button.bind("<Return>", lambda _event: (self.approve(expected), "break")[1])
            if not lines:
                self._approve_button.state(["disabled"])
        app.ttk.Label(outer, text=heading,
                      font=("TkDefaultFont", 15, "bold")).pack(anchor="w")
        app.ttk.Label(outer, text=f"{scope.phone.label}\n会话：{title}（尾号 {scope.thread[-8:]}）",
                      wraplength=390, justify="left").pack(anchor="w", pady=(5, 0))
        explanation = ("只允许这台已配对设备读取下方固定普通文字，最长2分钟，连接状态共享到期即结束。"
                       "新消息不会加入；不会共享附件、记忆、模型回答或其他会话，也不会允许发送。"
                       "未核对的文字不在范围内。撤回将停止后续读取，不能抹除手机已看过的文字。" if self._share else
                       "安全的手机阅览通道尚未开放。下方只核对符合条件的固定文字；"
                       "不会发给手机，也不会开启读取旧回复、发送、附件或模型权限。")
        app.ttk.Label(outer, text=explanation, wraplength=390, justify="left").pack(anchor="w", pady=(4, 5))
        label = "本次可核对的普通文字" if lines else "没有符合当前范围的普通文字"
        block = app.ttk.LabelFrame(outer, text=label, padding=5)
        block.pack(fill="both", expand=True)
        preview = self._preview = tk.Text(block, width=36, height=10, wrap="word", undo=False,
                                         exportselection=False, padx=6, pady=5, font="TkDefaultFont")
        bar = app.ttk.Scrollbar(block, command=preview.yview)
        preview.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        preview.pack(side="left", fill="both", expand=True)
        preview.tag_configure("role", font=("TkDefaultFont", 10, "bold"), spacing1=4, spacing3=3)
        for index, item in enumerate(lines, 1):
            role = "你" if item.role == "user" else "助手"
            preview.insert("end-1c", f"{index} · {role}\n", ("role",))
            start = preview.index("end-1c")
            preview.insert("end-1c", item.text, ())
            if preview.get(start, "end-1c") != item.text:
                self._close_popup()
                self._desktop._write_status("原文未能准确显示，已关闭预览。")
                return
            preview.insert("end-1c", "\n", ())
        preview.configure(state="disabled")
        win.deiconify()
        close.focus_set()

    def _hidden(self, event):
        if event.widget is self._popup:
            self._close_popup()

    def _destroyed(self, event):
        if event.widget is self._popup:
            shown, self._shown = self._shown, None
            self._popup = self._preview = self._review_revision = self._approve_button = None
            self._dismiss(shown)

    def _close_popup(self):
        win, preview = self._popup, self._preview
        self._popup = self._preview = self._review_revision = self._approve_button = None
        shown, self._shown = self._shown, None
        self._dismiss(shown)
        if win is not None:
            try:
                if preview is not None:
                    preview.configure(state="normal")
                    preview.delete("1.0", "end")
                win.destroy()
            except tk.TclError:
                pass

    def retire(self, *, destroying=False):
        self._close_popup()
        self._revoke_permit()
        self._scope, self._verified = None, False
        self._result_notice = ""
        if not destroying and self.frame.winfo_manager():
            self.frame.pack_forget()

    def close(self, *, destroying=False):
        self.retire(destroying=destroying)
        if not destroying:
            self.frame.destroy()
        self._desktop = self.frame = self._button = self._revoke_button = self._notice_label = None
