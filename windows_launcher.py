"""Installed Windows entry point. Own, never adopt, one loopback server."""
import argparse
from dataclasses import replace
import errno
from pathlib import Path
import os
import queue
import re
import socket
import sqlite3
import stat
import sys
import threading
import webbrowser
from weakref import ref

from assistant_desktop import AssistantAPI, AssistantWindow
from desktop import Desktop, LocalAPI
from desktop_local_model_settings import DEFAULT_MODEL_URL, LocalModelPreferences, ModelLaunch, choose_model_launch
from server import DesktopMobileLoopback, LoopbackPortUnavailable, serve

CONTROL_TITLE = "Dottttt · 本机服务"
_OUTBOUND_PARKED = "手机续聊尚未授权。"
_OUTBOUND_ENDED = "本次手机续聊已结束。若要继续，需要重新核对设备和会话。"


class StartupFailure(RuntimeError):
    def __init__(self, title, note):
        super().__init__(note)
        self.title = title


def startup_failure(exc):
    """Only classify explicit server/SQLite conditions; never probe or repair."""
    if isinstance(exc, LoopbackPortUnavailable):
        return StartupFailure("Dottttt · 本机端口不可用",
                              "所选端口已被占用或保留。若已启动助手，请返回原来的助手或本机服务窗口。"
                              "如果是其他程序占用，请另选端口；本次不会连接或关闭该程序。")
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", None)
        primary = code & 0xff if isinstance(code, int) else None
        if primary in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return StartupFailure("Dottttt · 本机数据无法读取",
                                  "SQLite 无法识别或读取本机数据文件。请先关闭此提示，退出所有助手实例，"
                                  "完整备份 %LOCALAPPDATA%\\Dottttt\\data 后再处理。"
                                  "不要删除数据库或锁文件；本次不会重置数据。")
        if primary == sqlite3.SQLITE_FULL:
            return StartupFailure("Dottttt · 本机存储空间不足",
                                  "SQLite 报告工作区存储已满或达到容量限制。请保留原数据库及全部辅助文件，"
                                  "核对工作区所在卷的可用空间或在另一私有目录准备可读写的完整备份副本。"
                                  "不要删除锁文件；本次不会重置数据。")
        if primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return StartupFailure("Dottttt · 本机数据正在使用",
                                  "SQLite 暂时无法取得所需的锁。请先退出其他助手或正在使用该数据的应用，"
                                  "再重新打开。不要删除数据库或锁文件。")
    # Workbench retains the conservative fallback for other unclassified lock failures.
    # Do not claim the lock definitely belongs to a running second process.
    if type(exc) is ValueError and exc.args == ("该数据库正被另一服务占用，或无法加锁。",):
        return StartupFailure("Dottttt · 无法锁定本机数据",
                              "可能已有助手在运行，或当前目录无法加锁。请先查看原来的本机服务窗口；"
                              "确认已退出并有目录写权限后再试。不要删除锁文件。")
    return StartupFailure("Dottttt 启动失败",
                          "本机服务未启动，原因未能确认。请检查数据目录的访问权限和磁盘空间后再试。"
                          "不会接管其他服务或自动重置数据。")


class Backend:
    def __init__(self, db, port, model=None, model_url="http://127.0.0.1:11434/v1/chat/completions", *,
                 mobile_loopback=None, desktop_outbound=None, _first_ordinary_data=False):
        if type(_first_ordinary_data) is not bool or (_first_ordinary_data and (mobile_loopback is not None or desktop_outbound is not None)):
            raise ValueError("fresh data belongs to ordinary desktop startup only")
        self._first_ordinary_data = _first_ordinary_data
        if mobile_loopback is not None and type(mobile_loopback) is not DesktopMobileLoopback:
            raise TypeError("expected approved in-process mobile configuration")
        if desktop_outbound is not None:
            from mobile_outbound_runtime import DesktopOutboundLaunch
            if type(desktop_outbound) is not DesktopOutboundLaunch or mobile_loopback is not None:
                raise TypeError("expected an independent desktop outbound configuration")
        self._desktop_outbound = desktop_outbound
        self._mobile_loopback = mobile_loopback
        self._ready = queue.Queue(maxsize=1)
        self._server = None
        self._error = None
        self._args = (db, port, model, model_url)
        self._thread = threading.Thread(target=self._run, name="owned-loopback-server")

    def _run(self):
        def ready(server):
            self._server = server
            self._ready.put(server.server_port)
        try:
            if self._desktop_outbound is not None:
                serve(*self._args, on_ready=ready, desktop_outbound=self._desktop_outbound)
            elif self._first_ordinary_data:
                serve(*self._args, on_ready=ready, _first_windows_data=True)
            elif self._mobile_loopback is None:
                serve(*self._args, on_ready=ready)
            else:
                serve(*self._args, on_ready=ready, mobile_loopback=self._mobile_loopback)
        except Exception as exc:
            # Keep user-facing diagnosis, not a traceback retaining SQLite
            # connections/locks from a partially constructed workbench.
            self._error = startup_failure(exc)
            if self._server is None:
                self._ready.put(None)

    def start(self):
        self._thread.start()
        # Backend startup only opens local sockets and SQLite; no provider call.
        port = self._ready.get()
        if port is None:
            self._thread.join()
            raise self._error from None
        return port

    @property
    def desktop_outbound_owner(self):
        return getattr(self._server, "desktop_outbound_owner", None) if self._thread.is_alive() else None

    def phone_setup_context(self, thread_id):
        """Native preview may borrow only this ordinary backend's live store."""
        if (self._desktop_outbound is not None or self._mobile_loopback is not None
                or self._server is None or not self._thread.is_alive()):
            return None
        from mobile_desktop_phone_setup import DesktopPhoneContext
        db, _port, model, model_url = self._args
        return DesktopPhoneContext(self._server.assistant.store, db, thread_id, model, model_url)

    def close(self):
        outbound = self.desktop_outbound_owner
        try:
            if outbound is not None:
                outbound.close()
        finally:
            if self._server is not None and self._thread.is_alive():
                self._server.shutdown()
            if self._thread.ident is not None:
                self._thread.join()


class _InstalledMobileOwner:
    """Trusted owner handoff between the Windows backend worker and Tk.

    Only an already-approved in-process configuration may create this bridge.
    The private host still owns its app store and scope, does not expose an
    approval route, and closes/revokes before server.serve closes the stores.
    """

    def __init__(self, root, db, approved, *, review_history=False):
        if (threading.current_thread() is not threading.main_thread()
                or type(approved) is not DesktopMobileLoopback
                or type(approved.thread_id) is not str
                or re.fullmatch(r"[0-9a-f]{32}", approved.thread_id) is None
                or not callable(approved.on_owner_ready) or type(review_history) is not bool
                or approved.native_history_review is not None):
            raise ValueError("expected an already approved native conversation and TLS configuration")
        self._approved = approved
        self._db = os.path.normcase(str(Path(db).resolve(strict=True)))
        identity = os.stat(self._db)
        self._db_identity = (identity.st_dev, identity.st_ino)
        self._root = ref(root)
        self._port = None
        self._handoff = queue.Queue(maxsize=1)
        self._handoff_lock = threading.Lock()
        self._closing = threading.Event()
        self._host, self._assistant, self._access, self._window = None, None, None, None
        from mobile_first_party_history_dialog import open_native_history_review
        self._history = open_native_history_review(enabled=review_history, parent=root,
                                                   scope_current=self._current_history)

    def configuration(self):
        return replace(self._approved, on_owner_ready=self._from_backend, native_history_review=self._history)

    def _verified_workspace(self, host):
        from assistant_store import AssistantStore
        from mobile_backend_local import _main_database
        from mobile_first_party_chat import FirstPartyMobileChat
        from mobile_first_party_host import FirstPartyMobileHost, _LoopbackAttachmentOwner
        from mobile_first_party_send_bootstrap import FirstPartyBrowserSend
        from mobile_model_owner_control import OwnerMobileModelControl

        if type(host) is not FirstPartyMobileHost or not host._ready.is_set():
            raise ValueError("expected the exact running first-party owner")
        workspace = host._workspace
        chat = host._server.chat
        if type(chat) is not FirstPartyBrowserSend or type(chat._chat) is not FirstPartyMobileChat:
            raise ValueError("expected the exact configured private host")
        assistant = chat._chat._assistant
        workbench = workspace._workbench()
        if (type(host.owner_controls) is not OwnerMobileModelControl
                or host.owner_controls._workspace is not workspace or chat._thread_id != self._approved.thread_id
                or chat._workspace is not workspace or chat._chat._workspace is not workspace
                or workbench is None or type(assistant) is not AssistantStore
                or host.pairing is not workspace.pairing):
            raise ValueError("mobile owner conversation or workspace does not match")
        history = getattr(host, "history_controls", None)
        if self._approved.enable_history_view is not False or history is not None:
            from mobile_first_party_host import HistoryViewControls
            if (self._approved.enable_history_view is not True or type(history) is not HistoryViewControls
                    or history._workspace is not workspace or history._assistant is not assistant
                    or history._thread_id != self._approved.thread_id or host._server._private_binding is not None
                    or host._server.server_address[0] != "127.0.0.1"):
                raise ValueError("mobile owner conversation or workspace does not match")
        batch, attachments = self._approved.loopback_attachment_batch, host.attachment_controls
        if (batch is None and attachments is not None
                or batch is not None and (type(attachments) is not _LoopbackAttachmentOwner
                    or self._approved.confirm_loopback_attachments is not True
                    or host._server._private_binding is not None
                    or host._server.server_address[0] != "127.0.0.1"
                    or attachments._admission._workspace is not workspace
                    or attachments._batch is not batch or attachments._thread_id != self._approved.thread_id)):
            raise ValueError("mobile attachment owner does not belong to this configured conversation")
        with assistant._tx():
            database = os.path.normcase(str(Path(_main_database(assistant._db)).resolve(strict=True)))
        identity = os.stat(database)
        if database != self._db or (identity.st_dev, identity.st_ino) != self._db_identity:
            raise ValueError("mobile owner conversation or workspace does not match")
        return assistant, workbench

    def _from_backend(self, host):
        # Service startup thread. This stage verifies the actual bound objects
        # and publishes a local-only handle without touching any Tcl variables.
        self._verified_workspace(host)
        with self._handoff_lock:
            if self._closing.is_set():
                raise ValueError("native mobile owner already closed")
            self._handoff.put_nowait(host)
        self._approved.on_owner_ready(host)

    def attach(self, desktop_server):
        """Tk thread: install only the handle from this same server startup."""
        if (threading.current_thread() is not threading.main_thread()
                or self._closing.is_set() or self._host is not None):
            raise ValueError("expected a live native mobile handoff on the Tk thread")
        try:
            host = self._handoff.get_nowait()
        except queue.Empty:
            raise ValueError("expected a live native mobile handoff on the Tk thread") from None
        assistant, workbench = self._verified_workspace(host)
        port = getattr(desktop_server, "server_port", None)
        if (getattr(desktop_server, "workbench", None) is not workbench
                or getattr(getattr(desktop_server, "assistant", None), "store", None) is not assistant
                or type(port) is not int or not 1 <= port <= 65535):
            raise ValueError("mobile owner does not belong to this desktop service")
        from mobile_native_thread_access import open_native_thread_access
        self._access = open_native_thread_access(enabled=True, controls=host.owner_controls,
                                                 assistant=assistant)
        self._host, self._assistant, self._port = host, assistant, port

    def bind_window(self, window):
        if (threading.current_thread() is not threading.main_thread()
                or self._closing.is_set() or self._host is None or self._window is not None
                or type(window) is not InstalledWindow or window.root is not self._root()
                or window.api.port != self._port):
            raise ValueError("expected one Tk window for the verified desktop service")
        self._window = ref(window)

    def _selected(self, thread_id):
        window = self._window() if self._window is not None else None
        host = self._host
        return (not self._closing.is_set() and host is not None and host._ready.is_set()
                and window is not None and window.chat_id == thread_id == self._approved.thread_id)

    def _current_history(self, review):
        # Main-thread UI liveness only: no IO, waits, or SQLite. The model
        # boundary separately revalidates the exact origin/generation/lease.
        return self._selected(review.selection.thread_id)

    def select(self, phone, thread_id):
        return self._access.select(phone, thread_id) if self._selected(thread_id) else None

    def attach_target(self, phone, thread_id):
        if not self._selected(thread_id) or self._host.attachment_controls is None:
            return None
        from mobile_attachment_owner_dialog import AttachmentDialogTarget
        from mobile_pairing_owner import PairedPhone
        if type(phone) is not PairedPhone:
            return None
        window = self._window()
        return AttachmentDialogTarget(self._host.attachment_controls, phone, window.chat_title.get(),
                                      window._phone_setup_generation)

    def history_target(self, phone, thread_id):
        """Resolve exact human-facing labels on an explicit owner click, not a status poll."""
        from mobile_pairing_owner import PairedPhone
        if type(phone) is not PairedPhone or not self._selected(thread_id):
            return None
        host = self._host
        history = getattr(host, "history_controls", None)
        if history is None:
            return None
        with host._workspace._lock:
            devices = host.pairing.snapshot().phones
            if phone not in devices or sum(p.label == phone.label for p in devices) != 1:
                return None
            with self._assistant._tx():
                db = self._assistant._db
                row = db.execute("SELECT title FROM assistant_threads WHERE id=?", (thread_id,)).fetchone()
                if (row is None or db.execute(
                        "SELECT 1 FROM assistant_threads WHERE id<>? AND substr(id,-8)=? LIMIT 1",
                        (thread_id, thread_id[-8:])).fetchone()):
                    return None
            from mobile_pairing_dialog import HistoryReadTarget
            return HistoryReadTarget(history, phone, thread_id, row[0], self._window()._phone_setup_generation)

    def _share_target(self, phone, thread_id):
        if not self._selected(thread_id):
            return None
        from mobile_model_consent_dialog import MobileModelDialogTarget
        from mobile_pairing_owner import PairedPhone
        if type(phone) is not PairedPhone:
            return None
        host = self._host
        with host._workspace._lock:
            view = host.owner_controls.snapshot(phone, thread_id)
            if view.state != "not_shared":
                return None
            phones = host.pairing.snapshot().phones
            if phone not in phones or sum(p.label == phone.label for p in phones) != 1:
                return None
            with self._assistant._tx():
                db = self._assistant._db
                row = db.execute("SELECT title FROM assistant_threads WHERE id=?", (thread_id,)).fetchone()
                if row is None or db.execute(
                        "SELECT 1 FROM assistant_threads WHERE id<>? AND title=? COLLATE NOCASE LIMIT 1",
                        (thread_id, row[0])).fetchone():
                    return None
                return MobileModelDialogTarget(phone, thread_id, phone.label, row[0])

    def share(self, phone, parent):
        """One status-only owner action, independent of SEND and history."""
        from tkinter import messagebox
        thread = self._approved.thread_id
        shown = self._share_target(phone, thread)
        if shown is None:
            return False
        if not messagebox.askyesno(
            "共享当前对话的状态？",
            f"设备：{shown.phone_label}\n对话：{shown.thread_label}\n\n"
            "将此设备的状态查看范围改为仅此对话。不共享聊天原文、文件或记忆，也不会允许续聊。",
            parent=parent, default="no",
        ):
            return None
        with self._host._workspace._lock:
            # The nested native confirm can outlive a selected thread, phone,
            # title, host, or another local authorization. Never carry it over.
            if shown != self._share_target(phone, thread):
                return False
            return self._host.allow_status_for_thread(phone, confirmed=True)

    def revoke(self, device_id, thread_id):
        """Notification only, after successful native revocation."""
        if self._history is not None:
            if device_id is None and thread_id is None:
                self._history.cancel()
            elif thread_id is None or thread_id == self._approved.thread_id:
                self._history.cancel_scope(device_id, self._approved.thread_id)

    def close(self):
        # Wake a blocked native callback before the server drains its host.
        with self._handoff_lock:
            self._closing.set()
            # A startup/identity failure can leave a staged reference.
            try:
                staged = self._handoff.get_nowait()
            except queue.Empty:
                staged = None
        if self._history is not None:
            self._history.close()
        # Only set the already-bound host's in-memory fence here (no SQLite,
        # socket shutdown, or wait on Tk). serve() owns physical teardown,
        # revocation and worker drain before it closes the workspace.
        for host in (self._host, staged):
            if host is not None:
                host._ready.clear()


def _release_tk_view(view, worker_fields):
    # Outstanding local I/O may retain a view closure after the GUI quits.
    # Preserve only the plain API/queue used by that work, dropping Tcl
    # objects on their owning thread instead of on a worker.
    state = vars(view)
    for name in tuple(state):
        if name not in worker_fields:
            state.pop(name, None)


class InstalledWindow(AssistantWindow):
    _outbound_ui = None

    def __init__(self, root, api, *, mobile_owner=None, phone_setup_context=None, model_setup=None,
                 desktop_outbound_owner=None):
        if mobile_owner is not None and type(mobile_owner) is not _InstalledMobileOwner:
            raise TypeError("expected exact native mobile owner bridge")
        if phone_setup_context is not None and (not callable(phone_setup_context) or mobile_owner is not None):
            raise TypeError("ordinary phone setup preview and live pairing must stay separate")
        self.files_window, self._files_view, self._installed_mobile = None, None, mobile_owner
        if desktop_outbound_owner is not None and any(
                item is not None for item in (mobile_owner, phone_setup_context, model_setup)):
            raise TypeError("outbound controls must stay separate from other mobile and model modes")
        self._outbound_ui = None
        self._phone_setup_context = phone_setup_context
        self._model_setup, self._model_setup_dialog = model_setup, None
        self._phone_setup_dialog, self._phone_setup_generation = None, 0
        if mobile_owner is not None:
            # Do not start AssistantWindow's default refresh/timers on the
            # wrong main window, service or port.
            self.root, self.api = root, api
            mobile_owner.bind_window(self)
        super().__init__(root, api)
        if desktop_outbound_owner is not None:
            from mobile_outbound_desktop_controls import OutboundDesktopControls
            self._outbound_ui = OutboundDesktopControls(self, desktop_outbound_owner)
            self.mobile_button.configure(command=self.open_outbound_controls)
            self.status.set(_OUTBOUND_PARKED)
        if phone_setup_context is not None:
            self.mobile_button.configure(text="手机续聊设置检查")
        if self._model_setup is not None:
            self.ttk.Button(self.mobile_button.master, text="本机模型",
                            command=self.open_model_setup).pack(side="right", padx=8)

    def run(self, key, work, on_done, *, on_error=None, notice=None):
        # Keep worker error callbacks on the view, not a bound StringVar.set.
        return super().run(key, work, on_done, on_error=on_error or self._show_worker_error,
                           notice=notice)

    def _show_worker_error(self, message):
        self.status.set(message)

    def _release_native_view(self):
        self._detach_memory_search()
        if self._files_view is not None:
            _release_tk_view(self._files_view, {"api", "events"})
        _release_tk_view(self, {"api", "inbox"})

    def add_phone_setup_menu(self, menubar):
        # The top toolbar can run out of space at large text sizes. Keep one
        # native keyboard path to the same command; never add another control
        # for privileged pairing or parked/revoked outbound sessions.
        if self._phone_setup_context is None:
            return
        if sys.platform == "win32":
            # Tk uses native text for the top-level command, unlike its owner-
            # drawn popup children. One direct action also saves a submenu hop.
            label = "手机续聊设置检查(D)"
            menubar.add_command(label=label, underline=label.index("D"),
                                command=self.mobile_button.invoke)
            index = menubar.index("end")
            menubar.configure(postcommand=lambda: menubar.entryconfigure(
                index, state="disabled" if self.mobile_button.instate(["disabled"]) else "normal"))
            return
        devices = self.tk.Menu(menubar, tearoff=False)
        devices.add_command(label="手机续聊设置检查", command=self.mobile_button.invoke)
        devices.configure(postcommand=lambda: devices.entryconfigure(
            0, state="disabled" if self.mobile_button.instate(["disabled"]) else "normal"))
        menubar.add_cascade(label="设备(D)", underline=3, menu=devices)

    def _empty_chat_status(self, snapshot):
        if self._model_setup is not None and snapshot.get("model_enabled") is False:
            return "当前离线。要使用模型，请打开「本机服务 → 本机模型设置」。"
        return super()._empty_chat_status(snapshot)

    def open_model_setup(self):
        if self._model_setup is None:
            return
        dialog = self._model_setup_dialog
        if dialog is not None and dialog.window.winfo_exists():
            dialog.window.deiconify()
            dialog.window.lift()
            return
        from desktop_local_model_dialog import LocalModelDialog
        self._model_setup_dialog = LocalModelDialog(self.root, *self._model_setup, self.api.port)

    def close_model_setup(self):
        dialog, self._model_setup_dialog = self._model_setup_dialog, None
        if dialog is not None:
            dialog.close()

    def activate(self, identifier, *, unbound=False):
        if (identifier or unbound) and identifier != self.chat_id:
            self._phone_setup_generation += 1
            if self._outbound_ui is not None:
                self._outbound_ui.selection_changed()
        if unbound:
            super().activate(identifier, unbound=True)
        else:
            super().activate(identifier)
        if self._phone_setup_dialog is not None:
            self._phone_setup_dialog.refresh_scope()
        pairing = getattr(self, "_mobile_dialog", None)
        if self._installed_mobile is not None and pairing is not None and pairing.winfo_exists():
            pairing.refresh_attachment_scope()
            pairing.refresh_history_selection()

    def _has_selected_phone_thread(self):
        return bool(self.chat_id and any(row.get("id") == self.chat_id for row in self.thread_rows))

    def _current_phone_setup_target(self):
        if self._phone_setup_context is None or not self._has_selected_phone_thread():
            return None
        from mobile_desktop_phone_setup import DesktopPhoneContext
        from mobile_desktop_phone_setup_dialog import DesktopPhoneSetupTarget
        try:
            context = self._phone_setup_context(self.chat_id)
        except Exception:
            return None  # A lost native backend must not surface private diagnostics in Tk.
        if type(context) is not DesktopPhoneContext or context.selected_thread_id != self.chat_id:
            return None
        return DesktopPhoneSetupTarget(context, self._phone_setup_generation, self.chat_title.get())

    def close_phone_setup(self):
        dialog, self._phone_setup_dialog = self._phone_setup_dialog, None
        if dialog is not None:
            dialog.close()

    def close_outbound_controls(self):
        controls = self._outbound_ui
        if controls is None:
            return None
        controls.close()
        return _OUTBOUND_PARKED if controls.runtime.owns_local_view(self.api.port) else _OUTBOUND_ENDED

    def show_outbound_ended(self):
        # A granted (or independently retired) route is not a paused
        # connection. Returning from the service window cannot reopen it.
        self.mobile_button.configure(text="手机续聊（本次已结束）", state="disabled")
        self.status.set(_OUTBOUND_ENDED)

    def open_outbound_controls(self):
        controls = self._outbound_ui
        if controls is None:
            return
        if controls.runtime.owns_local_view(self.api.port):
            controls.open()
        if not controls.runtime.owns_local_view(self.api.port):
            self.show_outbound_ended()

    def open_mobile_devices(self):
        owner = self._installed_mobile
        if owner is None:
            if self._phone_setup_context is None:
                return super().open_mobile_devices()
            target = self._current_phone_setup_target()
            if target is None:
                self.close_phone_setup()
                if self._has_selected_phone_thread():
                    self.status.set("暂时无法核对本机会话。请稍后再打开手机续聊设置；本次未发起配对。")
                    return
                from mobile_desktop_phone_setup_dialog import show_phone_setup_prerequisites

                self.status.set("请先选定一个已有会话，再检查手机续聊设置。")
                show_phone_setup_prerequisites(self.root, has_conversations=bool(self.thread_rows))
                return
            dialog = self._phone_setup_dialog
            if dialog is not None and not dialog.preview.closed and not dialog.preview.stale:
                dialog.refresh_scope()
                if not dialog.preview.stale:
                    dialog.window.deiconify()
                    dialog.window.lift()
                    return
            self.close_phone_setup()
            from mobile_desktop_phone_setup_dialog import DesktopPhoneSetupDialog
            self._phone_setup_dialog = DesktopPhoneSetupDialog(self.root, target, self._current_phone_setup_target)
            return
        if self._mobile_dialog is not None and self._mobile_dialog.winfo_exists():
            self._mobile_dialog.deiconify()
            self._mobile_dialog.lift()
            return
        from mobile_pairing_dialog import MobilePairingDialog
        self._mobile_dialog = MobilePairingDialog(
            self.root, owner._host.pairing, select_thread=lambda phone: owner.select(phone, self.chat_id),
            share_thread=owner.share, on_revoked=owner.revoke,
            select_history=(lambda phone: owner.history_target(phone, self.chat_id))
            if getattr(owner._host, "history_controls", None) is not None else None,
            select_attachment=(lambda phone: owner.attach_target(phone, self.chat_id))
            if owner._host.attachment_controls is not None else None)

    def open_files(self):
        import tkinter as tk
        if self.files_window is not None and self.files_window.winfo_exists():
            self.files_window.deiconify()
            self.files_window.lift()
            return
        if self._files_view is not None:
            _release_tk_view(self._files_view, {"api", "events"})
        self.files_window = tk.Toplevel(self.root)
        # The installed executable is not a Python interpreter: use the real UI
        # in this process rather than attempting to invoke an unpacked .py file.
        self._files_view = Desktop(self.files_window, LocalAPI(self.api.port))
        self.files_window.protocol("WM_DELETE_WINDOW", self.files_window.withdraw)


def _clear_owned_timers(root):
    # Stop Tcl events without deleting a child widget's registered Tcl
    # command through the root registry. Each widget unregisters its own
    # commands as it is destroyed.
    for timer in root.tk.splitlist(root.tk.call("after", "info")):
        root.tk.call("after", "cancel", timer)


def run_gui(port, web=False, *, root=None, mobile_owner=None, phone_setup_context=None, model_setup=None,
            desktop_outbound_owner=None, _ordinary_shutdown=None, _review_backup_preview=False):
    if type(_review_backup_preview) is not bool or (_review_backup_preview and (web is not False
            or phone_setup_context is None or model_setup is None or _ordinary_shutdown is not None
            or mobile_owner is not None or desktop_outbound_owner is not None)):
        raise ValueError("backup preview review requires a separate ordinary desktop")
    if _ordinary_shutdown is not None:
        from ordinary_shutdown_ui import OrdinaryShutdownDialog, OrdinaryShutdownSignal

        if (type(_ordinary_shutdown) is not OrdinaryShutdownSignal
                or not _ordinary_shutdown._matches_loopback_port(port) or web is not False
                or any(value is not None for value in (mobile_owner, desktop_outbound_owner,
                                                      phone_setup_context, model_setup))):
            raise ValueError("expected exact ordinary shutdown listener and desktop only")
    import tkinter as tk
    from tkinter import ttk
    root = tk.Tk() if root is None else root
    app = backup_entry = None
    waiting_for_backup = False
    try:
        if _review_backup_preview:
            from windows_ordinary_backup_desktop_entry import LocalBackupPreviewEntry
            backup_entry = LocalBackupPreviewEntry(root)
        control = tk.Toplevel(root)
        control.withdraw()
        control.title(CONTROL_TITLE)
        control.resizable(False, False)
        app = InstalledWindow(root, AssistantAPI(port), mobile_owner=mobile_owner,
                              phone_setup_context=phone_setup_context, model_setup=model_setup,
                              desktop_outbound_owner=desktop_outbound_owner)
        if _ordinary_shutdown is not None:
            app.mobile_button.pack_forget()
        web_url = f"http://127.0.0.1:{port}/assistant"
        box = ttk.Frame(control, padding=20)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="本机服务正在运行", font=("TkDefaultFont", 13, "bold")).pack(anchor="w")
        ttk.Label(box, text="关闭助手窗口只会收起，Web 和提醒仍可用。\n"
                            "关闭此服务窗口或点击「退出本机服务」，则停止服务。",
                  wraplength=330, justify="left").pack(anchor="w", pady=5)
        ttk.Label(box, text=web_url).pack(anchor="w", pady=4)
        mobile_status = None
        if desktop_outbound_owner is not None:
            mobile_status = ttk.Label(box, text=_OUTBOUND_PARKED, wraplength=330)
            mobile_status.pack(anchor="w", pady=(2, 6))

        shutdown_view = None

        def show_desktop():
            if shutdown_view is not None or waiting_for_backup:
                return
            control.withdraw()
            root.deiconify()
            root.lift()
            root.after_idle(lambda: app.compose.focus_set())

        def show_control():
            if shutdown_view is not None:
                return
            if backup_entry is not None:
                backup_entry.close()
            outbound_status = app.close_outbound_controls()
            if mobile_status is not None:
                mobile_status.configure(text=outbound_status)
                if outbound_status == _OUTBOUND_ENDED:
                    app.show_outbound_ended()
            app.close_model_setup()
            app.close_phone_setup()
            if app.files_window is not None and app.files_window.winfo_exists():
                app.files_window.withdraw()
            root.withdraw()
            control.deiconify()
            control.lift()

        def open_web():
            if shutdown_view is None and not waiting_for_backup:
                webbrowser.open(web_url, new=2)

        def stop():
            nonlocal shutdown_view, waiting_for_backup
            if waiting_for_backup or shutdown_view is not None:
                return
            # Unlike closing the assistant window to hide it, this action
            # retires the window-only attachment drafts. Warn only for the
            # ordinary desktop and before signalling/starting any teardown.
            if (mobile_owner is None and desktop_outbound_owner is None and not _review_backup_preview
                    and not app.confirm_attachment_exit(control if control.winfo_viewable() else root)):
                return
            if backup_entry is not None:
                backup_entry.close(seal=True)
                if not backup_entry.stopped():
                    waiting_for_backup = True
                    show_control()
                    ttk.Label(box, text="正在结束只读预览，读取结束后将退出。").pack(anchor="w")
                    root.after(75, backup_entry.quit_when_stopped)
                    return
            if _ordinary_shutdown is None:
                root.quit()
            elif shutdown_view is None:
                view = OrdinaryShutdownDialog(control if control.winfo_viewable() else root,
                                              _ordinary_shutdown, root.quit)
                if view.request_close():
                    shutdown_view = view

        for text, fn in (("返回助手", show_desktop), ("打开 Web", open_web), ("退出本机服务", stop)):
            ttk.Button(box, text=text, command=fn).pack(fill="x", pady=3)
        menu = tk.Menu(root)
        service = tk.Menu(menu, tearoff=False)
        service.add_command(label="打开 Web", command=open_web)
        service.add_command(label="收起到服务窗口", command=show_control)
        if model_setup is not None:
            # The toolbar's last button can disappear at large text sizes.
            # Reuse the ordinary owner's dialog; opening it must not probe a model.
            label = "本机模型设置(M)…"
            service.add_command(label=label, underline=label.index("M"), command=app.open_model_setup)
        if phone_setup_context is not None and model_setup is not None:
            # Only the ordinary installed entry point uses this default directory.
            # Static guidance: no discovery, profile read, backup or restore action.
            from tkinter import messagebox
            service.add_command(label="备份与恢复说明…", command=lambda: messagebox.showinfo(
                "备份与恢复说明", "先退出本机服务，再手动复制整个数据目录。",
                detail=("关闭助手主窗口只会收起服务。先选「本机服务 → 退出本机服务」，"
                        "在任务管理器中确认当前用户的 Dottttt.exe 已全部退出。无法确认时，先不要复制。\n\n"
                        "退出后，在资源管理器中将整个 %LOCALAPPDATA%\\Dottttt\\data 复制到新的私有位置。"
                        "保留原目录，不要覆盖已有备份，也不要删除锁文件或数据库日志。\n\n"
                        "这里只提供说明，不会检查备份是否存在，也不能预览或恢复聊天。"), parent=root))
        if backup_entry is not None:
            service.add_command(label="预览指定聊天备份（只读）…", command=backup_entry.open)
        service.add_separator()
        service.add_command(label="退出本机服务", command=stop)
        menu.add_cascade(label="本机服务", menu=service)
        app.add_phone_setup_menu(menu)
        root.configure(menu=menu)
        root.protocol("WM_DELETE_WINDOW", show_control)
        control.protocol("WM_DELETE_WINDOW", stop)
        if web:
            show_control()
            root.after_idle(open_web)
        root.mainloop()
    finally:
        try:
            if backup_entry is not None:
                backup_entry.close(seal=True)
            if app is not None:
                app.close_outbound_controls()
                app.close_model_setup()
                app.close_phone_setup()
            if mobile_owner is not None:
                mobile_owner.close()
                if app is not None and app._mobile_dialog is not None and app._mobile_dialog.winfo_exists():
                    app._mobile_dialog.destroy()
                    app._mobile_dialog = None
        finally:
            try:
                _clear_owned_timers(root)
            finally:
                try:
                    root.destroy()
                finally:
                    if app is not None:
                        app._release_native_view()


def run_trusted_mobile_desktop(db, *, approved, model, model_url, port=8765, web=False,
                               review_history=False):
    """Explicit, in-process-only composition. No CLI/env opt-in or route.

    The caller must have already approved this exact private configuration.
    Device pairing, status, SEND and per-attempt history remain separate.
    """
    import tkinter as tk
    if threading.current_thread() is not threading.main_thread():
        raise ValueError("desktop must own Tk on its main thread")
    root = tk.Tk()
    owner, backend = None, None
    try:
        owner = _InstalledMobileOwner(root, db, approved, review_history=review_history)
        backend = Backend(db, port, model, model_url, mobile_loopback=owner.configuration())
        actual_port = backend.start()
        owner.attach(backend._server)
        run_gui(actual_port, web, root=root, mobile_owner=owner)
    finally:
        if owner is not None:
            owner.close()
        try:
            root.destroy()
        except tk.TclError:
            pass
        if backend is not None:
            backend.close()


def _owns_listening_loopback(server, port):
    sock = server.socket
    if (type(sock) is not socket.socket or sock is not server._listening_socket
            or sock.family != socket.AF_INET or sock.getsockname() != ("127.0.0.1", port)
            or sock.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM):
        return False
    option = getattr(socket, "SO_ACCEPTCONN", None)
    if option is not None:
        try:
            return sock.getsockopt(socket.SOL_SOCKET, option) != 0
        except OSError as exc:
            if sys.platform != "darwin" or exc.errno != errno.ENOPROTOOPT:
                raise
    # Darwin's kernel can track listen() internally without exposing a
    # SO_ACCEPTCONN query. The exact still-open socket was activated by our
    # own server above; a merely bound, replaced or closed socket is refused.
    return sys.platform == "darwin"


def _parked_outbound_owner(backend, launch, port):
    """Inspect the exact owned listener and selected store. No network probe."""
    from assistant_store import AssistantStore
    from mobile_outbound_runtime import DesktopOutboundRuntime, _target_matches
    from server import ThreadingHTTPServer

    server, target = backend._server, launch.workspace_target
    runtime = backend.desktop_outbound_owner
    assistant = getattr(server, "assistant", None)
    if (type(server) is not ThreadingHTTPServer or type(runtime) is not DesktopOutboundRuntime
            or backend._desktop_outbound is not launch or backend._mobile_loopback is not None
            or type(port) is not int or not 1 <= port <= 65535
            or port in (launch.transport._port, launch.model_port)
            or server.server_address != ("127.0.0.1", port) or server.server_port != port
            or runtime._launch is not launch or runtime._target is not target
            or getattr(server, "workbench", None) is not runtime._workbench
            or getattr(assistant, "store", None) is not runtime._assistant
            or type(runtime._assistant) is not AssistantStore or getattr(assistant, "model", False) is not None):
        return None
    try:
        if (not _owns_listening_loopback(server, port)
                or not _target_matches(launch, runtime._workbench.db_path)
                or not runtime._store_matches_target()):
            return None
        # Existence only, no title, message, file, or memory disclosure. Do
        # not hold the runtime gate during filesystem/SQLite work.
        with runtime._assistant._tx():
            if runtime._assistant._db.execute("SELECT 1 FROM assistant_threads WHERE id=?",
                                             (target.thread_id,)).fetchone() is None:
                return None
    except (AttributeError, OSError, sqlite3.Error, ValueError):
        return None
    with runtime._gate:
        if (backend.desktop_outbound_owner is not runtime or not runtime.owns_local_view(port)
                or runtime._workbench.stop.is_set() or runtime._approved is not False
                or runtime._selection is not None or not runtime._identity_current()):
            return None
    return runtime


def run_trusted_outbound_desktop(db, *, desktop_outbound, port=8765):
    """Open the exact owner-prepared Windows native view, initially parked.

    Never reached from the normal launcher, CLI, environment or ordinary
    setup preview. A ready local window is neither consent nor a live route.
    """
    import tkinter as tk
    from mobile_outbound_https import LoopbackDesktopHTTPS
    from mobile_outbound_runtime import DesktopOutboundLaunch, _target_matches
    launch = desktop_outbound
    if (threading.current_thread() is not threading.main_thread()
            or type(launch) is not DesktopOutboundLaunch
            or type(launch.transport) is not LoopbackDesktopHTTPS
            # The Windows runner is the only recipient of the native owner
            # handle. A startup callback could create a review before Tk.
            or launch.on_owner_ready is not None or not _target_matches(launch, db)
            or not launch.transport.matches_launch(launch)
            or launch.transport._route is not None or launch.transport._pending is not None):
        raise ValueError("续聊需要经过核对的出站配置与本机桌面。")
    backend = Backend(db, port, desktop_outbound=launch)
    root = None
    try:
        actual_port = backend.start()
        owner = _parked_outbound_owner(backend, launch, actual_port)
        if owner is None:
            raise ValueError("无法核对已选会话的本机续聊服务；未打开续聊窗口。")
        root = tk.Tk()
        # Native display initialization can outlive a short pinned lease.
        if _parked_outbound_owner(backend, launch, actual_port) is not owner:
            raise ValueError("本机续聊核对已失效；未打开续聊窗口。")
        run_gui(actual_port, root=root, desktop_outbound_owner=owner)
    finally:
        try:
            backend.close()
        finally:
            if root is not None:
                # Covers an exception before the GUI takes ownership, too.
                try:
                    if root.winfo_exists():
                        try:
                            _clear_owned_timers(root)
                        finally:
                            root.destroy()
                except tk.TclError:
                    pass


def _ordinary_static_redirect(info):
    # Static refusal of an observed unsupported object, not continuous file
    # identity/custody or a guarantee about other ancestors or later races.
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _ordinary_direct_directory(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        raise StartupFailure("Dottttt · 无法检查本机数据目录",
                             "无法确认本机数据目录的状态。本次不会新建或修复数据库。") from None
    if not stat.S_ISDIR(info.st_mode) or _ordinary_static_redirect(info):
        raise StartupFailure("Dottttt · 本机数据路径无法核对",
                             "本机数据路径不是直接的常规目录，可能是链接或重解析点。"
                             "本次不会打开、新建或修复数据库。")
    return True


def _check_ordinary_database_companions(data):
    """Check fixed SQLite leaves before either first start or normal reopen.

    This is a read-only startup diagnostic, not a private-workspace proof,
    file identity check, or permission to pair. Never list the directory or
    inspect contents. An interrupted first launch can also leave a companion.
    """
    def incomplete(note):
        return StartupFailure(
            "Dottttt · 本机数据目录不完整",
            note + "本次不会新建空数据库。若助手正在启动，请回到原窗口；否则请在助手退出后"
            "先备份整个数据目录，再核对是否有完整备份。不要删除锁文件或数据库日志。")

    def direct_leaf(info, label):
        if not stat.S_ISREG(info.st_mode) or _ordinary_static_redirect(info):
            raise incomplete(label + "不是直接的常规文件，可能是链接或重解析点。")
        # Only a static refusal on directly observed file metadata. This
        # does not replace the dormant continuous handle-custody gate.
        if info.st_nlink != 1:
            raise incomplete(label + "无法核对为单一硬链接的常规文件。")

    def require_not_marked_readonly(info, label):
        # The ordinary service opens a writer even to revisit a chat. A
        # visibly read-only backup must not acquire a new lease. This is not
        # a positive writability check (the user's effective ACL is unknown).
        if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY
                or not info.st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)):
            raise StartupFailure(
                "Dottttt · 本机数据文件只读",
                label + "标记为只读。未启动服务，也未创建服务锁或更改文件属性。"
                "请保留原件，确认服务已退出后，在新的私有位置准备可读写的完整副本，再核对恢复位置。"
                "不要删除锁文件或数据库日志。")

    try:
        try:
            primary = (data / "assistant.sqlite").lstat()
        except FileNotFoundError:
            primary = None
        if primary is not None:
            direct_leaf(primary, "主数据库")
            # SQLite accepts a zero-byte file as a new database. Don't let
            # initialization turn a partial restore into an empty workbench.
            if primary.st_size == 0:
                raise incomplete("主数据库是空文件，无法判断是首次启动中断，还是原有数据尚未恢复。")
            require_not_marked_readonly(primary, "主数据库")
            # The fixed SQLite header needs 100 bytes. A positive but
            # shorter file cannot be a complete workspace. SQLite can
            # initialize a tiny file or touch companions before rejecting
            # it; use only the already observed metadata here.
            if primary.st_size < 100:
                raise incomplete("主数据库长度不足完整 SQLite 头（100 字节）。"
                                 "本次未启动服务，也未创建服务锁或改写数据库。")
        # The service lease itself uses SQLite and may also have companions.
        # Regular files (including a zero-byte lease or live rollback
        # journal) are not damage. Leave their contents and recovery to SQLite.
        for suffix in (".service-lock", "-wal", "-shm", "-journal",
                       ".service-lock-wal", ".service-lock-shm", ".service-lock-journal"):
            try:
                leaf = (data / ("assistant.sqlite" + suffix)).lstat()
            except FileNotFoundError:
                continue
            if primary is None:
                raise incomplete("找不到主数据库，但仍有相关文件。这也可能是上次启动未完成，不代表会话已丢失。")
            direct_leaf(leaf, "数据库相关文件")
            require_not_marked_readonly(leaf, "数据库相关文件")
    except OSError:
        raise StartupFailure("Dottttt · 无法检查本机数据目录",
                             "无法确认原数据库和相关文件的状态。请检查数据目录是否可访问；"
                             "本次不会新建或修复数据库。") from None


def main(argv=None):
    import tkinter as tk
    from tkinter import messagebox
    p = argparse.ArgumentParser(description="本机个人助理")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--web", action="store_true", help="先打开 Web 客户端")
    p.add_argument("--model", help="仅指定已经安装并运行的本机模型；不自动下载")
    p.add_argument("--model-url", help="只接受本机 127.0.0.1 的兼容模型地址")
    args = p.parse_args(argv)
    if not 1 <= args.port <= 65535:
        p.error("port must be in 1..65535")
    backend = None
    backend_ready = False
    failure = None
    try:
        base = os.environ.get("LOCALAPPDATA")
        if not base or not Path(base).is_absolute():
            raise RuntimeError("找不到当前 Windows 用户的数据目录。")
        vendor = Path(base) / "Dottttt"
        data = vendor / "data"
        # Discover the ordinary path without creating it. A failed attempt to
        # bind our port must leave an empty profile genuinely empty. Don't
        # follow a static redirect at either observed app directory.
        first_ordinary_data = not (_ordinary_direct_directory(vendor)
                                   and _ordinary_direct_directory(data))
        if not first_ordinary_data:
            _check_ordinary_database_companions(data)
        prefs = LocalModelPreferences(data)
        if first_ordinary_data and args.model is None and args.model_url is None:
            # Don't read a directory which appeared after our absence check.
            # This launch is shown only if exclusive creation actually succeeds.
            launch = ModelLaunch(None, DEFAULT_MODEL_URL, "missing")
        else:
            launch = choose_model_launch(prefs, assistant_port=args.port, cli_model=args.model, cli_url=args.model_url)
        backend = Backend(data / "assistant.sqlite", args.port, launch.name, launch.url,
                          _first_ordinary_data=first_ordinary_data)
        port = backend.start()
        backend_ready = True
        run_gui(port, args.web, phone_setup_context=backend.phone_setup_context, model_setup=(prefs, launch))
    except (OSError, RuntimeError, ValueError, tk.TclError) as exc:
        if backend_ready:
            # Toolkit failures may contain private widget values or paths.
            failure = ("Dottttt · 助手窗口异常", "助手窗口未能正常运行。")
        else:
            title = exc.title if isinstance(exc, StartupFailure) else "Dottttt 启动失败"
            failure = (title, str(exc))
    finally:
        if backend is not None:
            # The error dialog is modal and can remain open indefinitely.
            # First retire only our own backend, exactly once.
            try:
                backend.close()
            except Exception:
                if failure is None:
                    raise
                title, note = failure
                failure = (title, note + "\n未能确认本机服务已退出，请勿再次启动或移动数据文件。")
    if failure is not None:
        try:
            messagebox.showerror(*failure)
        except tk.TclError:
            pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
