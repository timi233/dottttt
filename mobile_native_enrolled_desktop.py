"""Opt-in enrolled mobile controls on the existing Unix desktop view.

Requires a trusted, already-started local service and its exact enrolled owner.
Does not start a service or listener, provision a handset, load CA material,
mount a text channel or change the installed entry. Use on the Tk main thread in a pilot.
"""
import socket
import sqlite3
import sys
from threading import current_thread, main_thread
from time import monotonic
import tkinter as tk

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
    def __init__(self, app, service, owner, send_channel=None, pairing_listener=None):
        self._app, self._service, self._owner = app, service, owner
        self._root = app.root
        self._revision = 0
        self._review = self._ticket = self._grant = self._timer = None
        self._closed = False
        self._pairing_listener, self._pairing_view = pairing_listener, None
        self._send = None
        if send_channel is not None:
            from mobile_native_enrolled_send import _NativeEnrolledSend
            self._send = _NativeEnrolledSend(self, send_channel)
        self._revoke_button = app.ttk.Button(app.mobile_button.master, text="撤回手机共享",
                                             command=self.revoke_current)
        self._share_button = app.mobile_button
        if pairing_listener is not None:
            app.mobile_button.configure(command=self.open_pairing)
            self._share_button = app.ttk.Button(app.mobile_button.master)
            self._share_button.pack(side="right", padx=(4, 0))
        self._share_button.configure(text=_IDLE, command=self.open)
        # The existing UnixWindow already routes genuine activate() calls
        # through this mutually exclusive native-mobile lifecycle slot.
        app._outbound_ui = self
        self._unmap_id = self._root.bind("<Unmap>", self._on_unmap, add="+")
        self._destroy_id = self._root.bind("<Destroy>", self._on_destroy, add="+")
        self._write_status(_NOT_SHARED)

    def open_pairing(self):
        if self._closed or self._pairing_listener is None or not self._root.winfo_viewable():
            return
        if _service_port(self._service, self._owner) != self._app.api.port:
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
                enabled=True, parent=self._root, owner=self._owner, listener=self._pairing_listener)
        except (ValueError, tk.TclError):
            self._write_status("本机手机连接未启用或已停止。")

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

    def _selected(self, revision, thread_id):
        try:
            app, owner = self._app, self._owner
            return (not self._closed and app._outbound_ui is self and not owner._closed
                    and not self._service.finished.is_set() and revision == self._revision
                    and self._root.winfo_viewable() and type(thread_id) is str and app.chat_id == thread_id
                    and any(row_id(row) == thread_id for row in app.thread_rows))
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
        if _service_port(self._service, owner) != app.api.port:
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
                or _service_port(self._service, self._owner) != self._app.api.port):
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
        if not destroying:
            self._root.unbind("<Unmap>", self._unmap_id)
            self._root.unbind("<Destroy>", self._destroy_id)
            self._revoke_button.destroy()
            if self._share_button is not self._app.mobile_button:
                self._share_button.destroy()
            self._app.mobile_button.configure(text="手机与设备", state="normal",
                                               command=self._app.open_mobile_devices)
            self._app.status.set("手机连接试点已关闭。")
        if self._app._outbound_ui is self:
            self._app._outbound_ui = None
        self._app = self._service = self._owner = self._root = self._revoke_button = None
        self._pairing_listener = self._share_button = None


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


def open_enrolled_desktop_pilot(*, enabled=False, root=None, service=None, owner=None,
                                 send_channel=None, pairing_listener=None):
    """Return the existing Unix desktop with explicit metadata controls.

    The caller owns the already-open root, local service and enrolled owner.
    A separately mounted exact send_channel only exposes a separate native
    approval control; it never authorizes sending just by being supplied.
    Supplying this same exact preflighted pairing_listener explicitly mounts
    enrolled pairing on the usual 手机与设备 button. It does not provision an
    endpoint, alter the ordinary launcher, or imply any consent.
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
    from unix_launcher import _window
    app = _window(root, port)
    _EnrolledDesktopControls(app, service, owner, send_channel, pairing_listener)
    return app
