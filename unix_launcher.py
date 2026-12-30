"""One foreground Unix window and its own default-offline loopback service."""
import argparse
import os
from pathlib import Path
import signal
import sqlite3
import stat
import sys
import threading


_MODEL_URL = "http://127.0.0.1:11434/v1/chat/completions"
# The ordinary application's expected SQLite main file needs its fixed
# 100-byte database header. Length alone does not validate a longer file.
_MIN_SQLITE_HEADER = 100
_WORKSPACE_LOCKED = "该数据库正被另一服务占用，或无法加锁。"
_WORKSPACE_STORAGE = ("本机工作区存储无法打开或写入。请保留原数据库及所有辅助文件，检查本机卷和目录的读写状态，"
                      "或在另一私有目录准备可读写的完整备份副本。")


def _database(value):
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.name or ".." in path.parts:
        raise ValueError("请用 --db 指定原数据库的绝对路径。")
    try:
        parent = path.parent.resolve(strict=True)
        info = parent.stat()
    except (OSError, RuntimeError):
        raise ValueError("找不到数据目录；请先准备一个归你所有的本机目录。") from None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o022):
        raise ValueError("数据目录必须归当前用户所有，并且其他用户不可写。")
    db = parent / path.name
    # SQLite may open these existing side files before its first transaction.
    # Do not follow links or open somebody else's file as part of the profile.
    has_main = has_companion = short_main = False
    for suffix in ("", "-journal", "-wal", "-shm", ".service-lock", ".service-lock-journal",
                   ".service-lock-wal", ".service-lock-shm"):
        try:
            entry = db.with_name(db.name + suffix).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise ValueError("数据文件或其 SQLite 辅助文件不可读取。") from None
        if not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid() or entry.st_nlink != 1:
            raise ValueError("数据文件和 SQLite 辅助文件必须是归你所有的普通文件，不能是链接。")
        # The foreground window opens a writable workspace, not a backup
        # preview. Workbench would otherwise create its separate service lock
        # before failing on a read-only primary and spoil a single-file backup.
        # Match the frozen entry's owner-read/write prerequisite without
        # altering permissions, companion files or the absent/new-file path.
        if entry.st_mode & 0o600 != 0o600:
            raise ValueError("工作区文件未同时允许当前账号读取和写入。未启动服务；请保留原件，在另一私有目录准备可读写的完整副本再打开。")
        if suffix:
            has_companion = True
        else:
            # SQLite also accepts an existing zero-byte main as a *new*
            # database. This may be a truncated copy of the selected
            # workspace, not an instruction to initialize over it.
            if entry.st_size == 0:
                raise ValueError("工作区主数据库是空文件。未初始化或改写；请保留原文件及辅助文件，核对备份。新建工作区请指定尚不存在的数据库路径。")
            short_main = entry.st_size < _MIN_SQLITE_HEADER
            has_main = True
    # A clean close can leave just the service-lock database. If its primary
    # has since disappeared, treating the old path as a fresh workspace makes
    # the prior conversation appear lost. Preserve every file for recovery.
    if not has_main and has_companion:
        raise ValueError("找不到工作区主数据库，但仍有辅助文件。未新建数据库；请保留所有文件，核对原数据库路径或在另一私有目录准备完整备份副本。")
    if short_main:
        # Definite incomplete header by already checked metadata only. No
        # file open/read or guessed recovery, no new service-lock companion.
        raise ValueError("SQLite 无法读取该数据文件；现有主文件长度不足完整 SQLite 头，未重置数据。请保留原文件及全部辅助文件，在另一私有目录核对完整备份。")
    if not has_main:
        # Only a genuinely new path. On an exactly exhausted volume even a
        # fresh service-lock BEGIN can leave a stranded companion, which later
        # correctly prevents an absent-main retry. Do not remove any lock or
        # infer that a nonzero estimate guarantees subsequent writes.
        try:
            fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                held = os.fstat(fd)
                if (not os.path.samestat(info, held) or not stat.S_ISDIR(held.st_mode)
                        or held.st_uid != os.geteuid() or held.st_mode & 0o022):
                    raise ValueError(_WORKSPACE_STORAGE)
                volume = os.fstatvfs(fd)
            finally:
                os.close(fd)
        except OSError:
            # No path-based fallback or claim about remaining capacity.
            raise ValueError(_WORKSPACE_STORAGE) from None
        if volume.f_frsize > 0 and volume.f_blocks > 0 and volume.f_bavail == 0:
            raise ValueError(_WORKSPACE_STORAGE)
    return db


class _OwnedService:
    def __init__(self, db, port, serve, port_unavailable, *, chat_selection=None, desktop_outbound=None, ordinary_text=False):
        self._text_db = db if ordinary_text is True and chat_selection is None and desktop_outbound is None else None
        self._text_entry = self._text_owner = self._text_ended = self._archive_entry = None
        self.available = threading.Event()
        self.finished = threading.Event()
        self.server = None
        self.error = None
        if desktop_outbound is not None:
            from mobile_outbound_runtime import DesktopOutboundLaunch
            if type(desktop_outbound) is not DesktopOutboundLaunch or chat_selection is not None:
                raise TypeError("expected an independent desktop outbound configuration")
        self._desktop_outbound = desktop_outbound
        self._chat_selection = chat_selection
        self.worker = threading.Thread(target=self._run, args=(db, port, serve, port_unavailable),
                                       name="unix-owned-loopback")

    def _ready(self, server):
        self.server = server
        self.available.set()

    def _run(self, db, port, serve, port_unavailable):
        try:
            if self._desktop_outbound is not None:
                serve(db, port, None, _MODEL_URL, on_ready=self._ready, desktop_outbound=self._desktop_outbound)
            elif self._text_db is not None:
                from server import _NATIVE_TEXT_STORE
                serve(db, port, None, _MODEL_URL, on_ready=self._ready, _native_text_store=_NATIVE_TEXT_STORE)
            elif self._chat_selection is None:
                serve(db, port, None, _MODEL_URL, on_ready=self._ready)
            else:
                serve(db, port, None, _MODEL_URL, on_ready=self._ready, unix_chat_model=self._chat_selection)
        except port_unavailable:
            self.error = "本机端口已被占用或保留；本次不会连接或关闭占用它的程序。请回到原窗口或明确另选 --port。"
        except sqlite3.Error as exc:
            code = getattr(exc, "sqlite_errorcode", 0)
            primary = code & 0xff if isinstance(code, int) else 0
            if primary in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT):
                self.error = "SQLite 无法读取该数据文件；未重置数据。请先停止其他实例并完整备份。"
            elif primary in (sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY):
                self.error = _WORKSPACE_LOCKED
            elif primary in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_FULL):
                # Use fixed storage guidance; even FULL can represent a
                # capacity limit rather than a particular full media volume.
                self.error = _WORKSPACE_STORAGE
        except ValueError as exc:
            if exc.args == (_WORKSPACE_LOCKED,):
                self.error = _WORKSPACE_LOCKED
        except Exception:
            # A service traceback can expose local paths or other workspace details.
            pass
        finally:
            self.finished.set()
            self.available.set()

    def _mount_text(self, app, root, port):
        """Called only at construction of this launcher's exact ordinary native view."""
        from weakref import ref
        from ordinary_native_text_owner import NativeTextOwner
        from ordinary_native_text_entry import NativeTextEntry
        from desktop_local_model_settings import NativeTextEndpointProfile
        from assistant_desktop import AssistantAPI
        srv = self.server
        if (threading.current_thread() is not threading.main_thread() or self._text_db is None
                or srv is None or self._text_ended is not None or app.root is not root
                or type(app.api) is not AssistantAPI or app.api.port != port
                or srv.server_address != ("127.0.0.1", port) or srv.workbench.db_path != self._text_db):
            return
        api, workbench, assistant = app.api, srv.workbench, srv.assistant
        store = assistant.store
        lifetime = getattr(srv, "_native_text_lifetime", None)
        if lifetime is None or not lifetime.is_set():
            return
        # Never pass Tk objects/callbacks or bound widget methods to a worker.
        # The original view/API references are non-owning; no Tk method here.
        view, window, client = ref(app), ref(root), ref(api)
        ended = self._text_ended = threading.Event()
        def alive():
            if ended.is_set() or not lifetime.is_set() or self.finished.is_set():
                return False
            current = view()
            return (current is not None and window() is not None and client() is not None
                    and getattr(current, "root", None) is window() and getattr(current, "api", None) is client()
                    and self.worker.is_alive() and self.server is srv and srv.workbench is workbench
                    and not workbench.stop.is_set() and srv.assistant is assistant and assistant.store is store
                    and srv.server_address == ("127.0.0.1", port))
        if not alive():
            return
        try:
            self._text_owner = NativeTextOwner(self._text_db, store, service_port=port, alive=alive)
            # Selection only: no saved permission and no provider capability.
            # Bind to this database, not all workspaces sharing its directory.
            try:
                preferences = NativeTextEndpointProfile(
                    self._text_db.parent, workspace_db=self._text_db,
                    assistant_port=port, alive=self._text_owner._profile)
            except (OSError, ValueError):
                preferences = None  # Temporary manual selection still works.
            if not self._text_owner._profile():
                self.close_text()
                return
            self._text_entry = NativeTextEntry(app, self._text_owner, preferences=preferences)
            app._native_text_entry = self._text_entry
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            self.close_text()

    def _mount_archive(self, app):
        # The attachment controls install the final service menu. Append to
        # that very menubar, only after all ordinary controls have been mounted.
        owner, entry = self._text_owner, self._text_entry
        if (sys.platform != "linux" or owner is None or entry is None or entry.app is not app
                or getattr(app, "_native_text_entry", None) is not entry or not owner._profile()):
            return
        from ordinary_history_snapshot import NativeHistorySnapshotSource
        from ordinary_native_text_entry import NativeHistoryArchiveEntry
        try:
            self._archive_entry = NativeHistoryArchiveEntry(
                app, lambda selected: NativeHistorySnapshotSource(owner, selected=selected), alive=owner._profile)
        except (OSError, ValueError, RuntimeError, app.tk.TclError):
            pass  # Failure here cannot disable ordinary text or attachment settings.

    def close_text(self):
        if self._text_ended is not None:
            self._text_ended.set()
        archive, self._archive_entry = self._archive_entry, None
        if archive is not None:
            archive.close()
        entry, self._text_entry = self._text_entry, None
        owner, self._text_owner = self._text_owner, None
        try:
            if entry is not None:
                if getattr(entry.app, "_native_text_entry", None) is entry:
                    entry.app._native_text_entry = None
                entry.close()
        finally:
            if owner is not None:
                owner.close()

    @property
    def desktop_outbound_owner(self):
        return getattr(self.server, "desktop_outbound_owner", None) if not self.finished.is_set() else None

    def deactivate_chat(self):
        outbound = self.desktop_outbound_owner
        if outbound is not None:
            outbound.close()
        if self._chat_selection is not None and self.server is not None:
            scope = getattr(self.server, "unix_chat_model", None)
            if scope is not None:
                scope.close()

    def close(self):
        if self.worker.ident is None:
            return
        # serve() publishes only after successful bind and complete backend
        # setup, just before serve_forever. Never probe/adopt a port or PID.
        self.available.wait()
        if self.server is not None and not self.finished.is_set():
            self.deactivate_chat()
            self.server.shutdown()
        self.worker.join()


def _offer_chat_model(root, app, selection, scope, approved):
    import tkinter as tk
    from tkinter import ttk

    if scope.status() != "pending":
        app.status.set("无法核对私有工作区或模型端口，本次保持离线。")
        return None
    offer = tk.Toplevel(root)
    offer.title("仅本次启用本机聊天模型？")
    offer.transient(root)
    body = ttk.Frame(offer, padding=18)
    body.pack(fill="both", expand=True)
    labels = (
        "仅本次、仅这个桌面窗口的聊天。",
        f"工作区：{selection.db}",
        f"本机模型：{selection.name} · 127.0.0.1:{selection.port}",
        "模型只收到你接下来新发送的文字，不读取会话历史、记忆或附件。"
        "网页和多文件工作台仍离线。不会检查连接、保存设置或自动重试旧消息。",
        "只接入你信任并管理的模型服务。本机端口背后的服务仍可能转发请求；助手不检查它的外部流量。",
    )
    for line in labels:
        ttk.Label(body, text=line, wraplength=450, justify="left").pack(fill="x", pady=(0, 6))

    def finish(confirmed):
        allowed = scope.decide(confirmed=confirmed)
        offer.destroy()
        if allowed:
            approved()
            app.status.set("本次桌面聊天已选用本机模型，尚未连接。")
            app.refresh(True)
        elif confirmed:
            app.status.set("工作区已变化，未启用模型，本次保持离线。")
        else:
            app.status.set("本次保持离线。")

    actions = ttk.Frame(body)
    actions.pack(fill="x", pady=(12, 0))
    leave = ttk.Button(actions, text="保持离线", command=lambda: finish(False))
    leave.pack(side="left")
    ttk.Button(actions, text="仅本次启用", command=lambda: finish(True)).pack(side="right")
    offer.protocol("WM_DELETE_WINDOW", lambda: finish(False))
    offer.bind("<Escape>", lambda _event: finish(False))
    leave.focus_set()
    return offer


class _OwnedWindowIdentity:
    """Non-owning provenance for a native host's explicitly identified view."""

    def __init__(self, app, service, port):
        from weakref import ref

        server = service.server
        # Capture active objects at view construction, not a mutable wrapper
        # and port which could later refer to another local service.
        parts = (app, app.root, app.api, service, server, server.assistant,
                 server.assistant.store, server.workbench)
        self._refs = tuple(ref(item) for item in parts)
        self._port = port
        self._dbs = (id(server.assistant.store._db), id(server.workbench.db))
        self._path = server.workbench.db_path
        try:
            info, directory = self._path.lstat(), self._path.parent.lstat()
            self._file_id = (info.st_dev, info.st_ino)
            self._directory_id = (directory.st_dev, directory.st_ino)
        except OSError:
            self._file_id = self._directory_id = None

    def matches(self, app, service, port):
        try:
            server = service.server
            parts = (app, app.root, app.api, service, server, server.assistant,
                     server.assistant.store, server.workbench)
            return (port == self._port == app.api.port
                    and all(handle() is part for handle, part in zip(self._refs, parts))
                    and self._dbs == (id(server.assistant.store._db), id(server.workbench.db))
                    and self._path == server.workbench.db_path)
        except AttributeError:
            return False

    def matches_source(self, source):
        # A pathname observation at an already-running view, NOT proof of
        # SQLite's first-open FD or protection against same-UID replacement.
        return (self._file_id is not None and source.path == self._path
                and source.file_id == self._file_id and source.directory_id == self._directory_id
                and source.current())


def _window(root, port, *, native_chat=None, desktop_outbound_owner=None, _owned_service=None, _text_service=None):
    import tkinter as tk

    if _owned_service is not None and (type(_owned_service) is not _OwnedService
            or native_chat is not None or desktop_outbound_owner is not None):
        raise ValueError("无法核对本机桌面窗口所有者。")

    if _text_service is not None and (type(_text_service) is not _OwnedService
            or native_chat is not None or desktop_outbound_owner is not None
            or (_owned_service is not None and _owned_service is not _text_service)):
        raise ValueError("无法核对本机文字入口。")

    from assistant_desktop import AssistantAPI, AssistantWindow, BASE
    from desktop import ClientError, Desktop, LocalAPI

    class NativeAssistantAPI(AssistantAPI):
        # No special header, token, Web route or credential. The normal Web
        # client and normal HTTP listener cannot invoke this native path.
        _confirmed = False

        def request(self, path, data=None, *, source_preview=False):
            # Attachment registration/upload needs the standard same-origin
            # header from LocalAPI; this does not authorize a native model.
            reply = (super().request(path, data, source_preview=True) if source_preview
                     else super().request(path, data))
            if path == BASE and data is None:
                reply["model_enabled"] = self._confirmed and scope.setting() is not None
            return reply

        def chat_post(self, path, payload):
            if not self._confirmed:
                return super().chat_post(path, payload)
            try:
                return owner_api.native_chat_only_post(path, payload, owner=scope)
            except ValueError as exc:
                raise ClientError(str(exc)) from None
            except (OSError, sqlite3.Error):
                raise ClientError("本次会话已关闭或不可用；请检查是否已保存。") from None

        def approved(self):
            self._confirmed = True

    def release_view(view, worker_fields):
        # A pending I/O closure can retain its view and queue after the GUI is
        # gone. Keep its plain Python fields but let Tk objects go on Tk's
        # thread, rather than when a worker empties its closure or runs GC.
        state = vars(view)
        for name in tuple(state):
            if name not in worker_fields:
                state.pop(name, None)

    class UnixWindow(AssistantWindow):
        files_window = None
        files_view = None
        _outbound_ui = None
        _phone_readiness = _readiness_dialog = None

        def open_mobile_devices(self):
            # Only the ordinary launcher supplies this local, read-only source.
            # Do not identify the window as an approved native enrolled host.
            if self._phone_readiness is None:
                return super().open_mobile_devices()
            from mobile_desktop_phone_setup_dialog import (
                DesktopPhoneSetupDialog, DesktopPhoneSetupTarget, show_phone_setup_prerequisites,
            )

            def target():
                tid = self.chat_id
                if not tid or not any(row.get("id") == tid for row in self.thread_rows):
                    return None
                context = self._phone_readiness(tid)
                if context is None:
                    return None
                return DesktopPhoneSetupTarget(context, self._attachment_selection_revision,
                                              self.chat_title.get(), ordinary_unix=True)

            current = target()
            old = self._readiness_dialog
            if old is not None and not old.preview.closed:
                old.refresh_scope()
                if current is not None and not old.preview.stale:
                    old.window.deiconify()
                    old.window.lift()
                    return
                old.close()
            self._readiness_dialog = None
            if current is None:
                if self.chat_id and any(row.get("id") == self.chat_id for row in self.thread_rows):
                    self.status.set("暂时无法核对本机会话；本次未配对，也未共享。")
                else:
                    show_phone_setup_prerequisites(self.root, has_conversations=bool(self.thread_rows), ordinary_unix=True)
                return
            self._readiness_dialog = DesktopPhoneSetupDialog(self.root, current, target)

        def activate(self, identifier, *, unbound=False):
            if (identifier or unbound) and identifier != self.chat_id and self._outbound_ui is not None:
                self._outbound_ui.selection_changed()
            if unbound:
                super().activate(identifier, unbound=True)
            else:
                super().activate(identifier)
            if self._readiness_dialog is not None and not self._readiness_dialog.preview.closed:
                self._readiness_dialog.refresh_scope()

        def close_outbound_controls(self):
            if self._outbound_ui is not None:
                self._outbound_ui.close()

        def run(self, key, work, on_done, *, on_error=None, notice=None):
            # The base fallback otherwise captures StringVar.set in the
            # worker's result queue. The view method does not bind a Tk var.
            return super().run(key, work, on_done, on_error=on_error or self.show_worker_error,
                               notice=notice)

        def show_worker_error(self, message):
            self.status.set(message)

        def release_native_view(self):
            self._detach_memory_search()
            if self.files_view is not None:
                release_view(self.files_view, {"api", "events"})
            dialog = self._mobile_dialog
            if dialog is not None:
                for key, value in tuple(vars(dialog).items()):
                    if isinstance(value, tk.Variable):
                        vars(dialog).pop(key, None)
            release_view(self, {"api", "inbox"})

        def open_files(self):
            # Keep the ordinary workbench in the same Tk lifetime. Closing
            # the launcher cannot leave another standalone client behind.
            if self.files_window is None or not self.files_window.winfo_exists():
                if self.files_view is not None:
                    release_view(self.files_view, {"api", "events"})
                self.files_window = tk.Toplevel(self.root)
                self.files_view = Desktop(self.files_window, LocalAPI(self.api.port))
                self.files_window.protocol("WM_DELETE_WINDOW", self.files_window.withdraw)
            self.files_window.deiconify()
            self.files_window.lift()

    if native_chat is None:
        app = UnixWindow(root, AssistantAPI(port))
        if _text_service is not None:
            _text_service._mount_text(app, root, port)
        if _owned_service is not None:
            app._owned_window_identity = _OwnedWindowIdentity(app, _owned_service, port)
        if desktop_outbound_owner is not None:
            from mobile_outbound_desktop_controls import OutboundDesktopControls
            app._outbound_ui = OutboundDesktopControls(app, desktop_outbound_owner)
        return app
    selection, scope, owner_api = native_chat
    api = NativeAssistantAPI(port)
    app = UnixWindow(root, api)

    def approve_direct():
        api.approved()
        # This exact in-process server supports tracked turns. Closing the
        # prompt before the first async refresh must not choose a legacy send.
        app.snapshot["turn_resume_enabled"] = True

    root.after_idle(lambda: _offer_chat_model(root, app, selection, scope, approve_direct))
    return app



def _local_data_help_text(platform):
    # Static guidance for a healthy ordinary launcher. No workspace path
    # discovery, filesystem check, restore token, or archive action.
    default = ("~/Library/Application Support/Dottttt" if platform == "darwin"
               else "~/.local/share/dottttt")
    text = (
        "这里只提供本机说明，不会检查、复制、打开或恢复任何文件，也不会上传资料。\n\n"
        "一、先安全地制作备份\n"
        "先关闭助手主窗口，等待本次前台服务完全退出；确认其他窗口或版本也没有使用同一工作区。"
        "如果无法确认服务已停止，先不要复制。不要在服务运行时直接复制正在使用的 SQLite 文件。\n"
        "退出后，在文件管理器将完整工作区目录复制到新的私有本机目录。保留原件和全部数据库辅助文件，"
        "不要删除锁文件或日志，不要覆盖原工作区或已有备份。不要仅复制程序目录。"
        "如果原数据目录混有无关文件或不是独立私有目录，先核对；不确定就停止。\n\n"
        "二、核对保存位置\n"
        "未另指定路径的桌面安装默认工作区目录：\n" + default + "\n"
        "源码启动或手动指定路径时，以原启动命令的 --db 所指主数据库所在目录为准。"
        "这里不会搜索本机目录或确认实际路径。\n\n"
        "三、只从独立工作副本启动\n"
        "有完整冷备份后，将整份备份再复制到另一个私有位置，保留原工作区和备份原件。"
        "沿用已经核对的同一版本应用及启动方式，将 --db 改为可读写的工作副本中主数据库的绝对路径。"
        "打开工作副本会写入副本，不是只读预览。没有完整备份或无法确认路径时先停止，勿改权限、删锁或覆盖原数据。\n"
    )
    if platform == "darwin":
        text += ("Finder 双击应用只会打开默认工作区，不会选取副本。若使用已安装的 .app 而非源码，"
                 "可在终端使用你已核对的同一份应用中的 Contents/MacOS/Dottttt，"
                 "明确加上 --db 及工作副本主数据库的绝对路径（可选 --port 0）。"
                 "这里只是手动启动说明；若系统安全提示阻止运行，请停止。\n")
    text += ("\n四、区分备份与聊天存档\n"
             "聊天存档不是工作区备份。只读文字存档（如当前平台具备该入口）不能恢复整个工作区、续接附件任务或授权。"
             "本说明不启用任何存档、预览或恢复能力，也不检查备份是否完整。")
    return text


def _mount_local_data_help(root):
    """Append an independent display-only help entry to the ordinary menubar."""
    import tkinter as tk
    from tkinter import ttk

    menuname = str(root.cget("menu"))
    bar = root.nametowidget(menuname) if menuname else tk.Menu(root, tearoff=False)
    menu = tk.Menu(bar, tearoff=False)
    window = reader = previous = None

    def open_help(_event=None):
        nonlocal window, reader, previous
        if window is not None and window.winfo_exists():
            # The non-modal sheet can stay open while its owner edits a draft.
            # Raising it alone would leave keystrokes in the now-hidden editor.
            origin = root.focus_get()
            if origin is not None and origin.winfo_toplevel() is root:
                previous = origin
            window.deiconify()
            window.lift()
            reader.focus_set()
            return "break"
        previous = root.focus_get()
        window = win = tk.Toplevel(root)
        win.withdraw()
        win.title("本机备份与恢复说明")
        win.transient(root)
        win.geometry(f"{max(220, min(640, root.winfo_screenwidth()-40))}x"
                     f"{max(170, min(500, root.winfo_screenheight()-64))}")
        outer = ttk.Frame(win, padding=12)
        outer.pack(fill="both", expand=True)

        def close(_event=None):
            nonlocal window, reader, previous
            focus, previous = previous, None
            window = reader = None
            win.destroy()
            if focus is not None and focus.winfo_exists():
                focus.focus_set()
            return "break"

        # Leave the close button and scrollbar visible at small sizes. The
        # entire fixed text is selectable/readable; do not truncate guidance.
        dismiss = ttk.Button(outer, text="关闭", command=close, takefocus=True)
        dismiss.pack(side="bottom", anchor="e", pady=(8, 0))
        row = ttk.Frame(outer)
        row.pack(fill="both", expand=True)
        reader = tk.Text(row, width=1, height=1, wrap="word", padx=8, pady=8,
                         takefocus=True, exportselection=False)
        scroll = ttk.Scrollbar(row, orient="vertical", command=reader.yview)
        reader.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        reader.pack(side="left", fill="both", expand=True)
        reader.insert("1.0", _local_data_help_text(sys.platform))
        # Stock Shift+Arrow extends from the insertion mark, even in a
        # disabled Text. Keep it with the visible recovery instructions.
        reader.mark_set("insert", "1.0")
        reader.configure(state="disabled")

        def reader_key(event):
            if event.keysym in ("Prior", "Next"):
                reader.yview_scroll(-1 if event.keysym == "Prior" else 1, "pages")
                reader.mark_set("insert", "@0,0")
                reader.tag_remove("sel", "1.0", "end")
            elif event.keysym in ("Home", "End"):
                reader.yview_moveto(0 if event.keysym == "Home" else 1)
                reader.mark_set("insert", "1.0" if event.keysym == "Home" else "end-1c")
                reader.tag_remove("sel", "1.0", "end")
            else:
                dismiss.focus_set()
            return "break"

        def back_to_reader(_event):
            reader.focus_set()
            return "break"

        for key in ("<Prior>", "<Next>", "<Home>", "<End>", "<Tab>", "<Shift-Tab>"):
            reader.bind(key, reader_key)
        for key in ("<Tab>", "<Shift-Tab>"):
            dismiss.bind(key, back_to_reader)
        if root.tk.call("tk", "windowingsystem") == "x11":
            reader.bind("<ISO_Left_Tab>", reader_key)
            dismiss.bind("<ISO_Left_Tab>", back_to_reader)
        win.protocol("WM_DELETE_WINDOW", close)
        win.bind("<Escape>", close)
        win.deiconify()
        reader.focus_set()
        return "break"

    menu.add_command(label="本机备份与恢复说明…", command=open_help, accelerator="F1")
    bar.add_cascade(label="帮助", menu=menu)
    if not menuname:
        root.configure(menu=bar)
    root.bind("<F1>", open_help, add="+")


def _tk():
    try:
        import tkinter as tk
    except ImportError:
        raise ValueError("此 Python 没有 Tcl/Tk。请用 python3 -m tkinter 检查，或按 INSTALL_UNIX.md 启动纯本机 Web。") from None
    try:
        return tk, tk.Tk()
    except tk.TclError:
        raise ValueError("无法打开 Tk 窗口。请在图形桌面用 python3 -m tkinter 检查，或按 INSTALL_UNIX.md 启动纯本机 Web。") from None


def _initialize_tk(record_signal, handled):
    # Older Aqua Tk replaces the actual POSIX handlers during Tk_Init; even
    # signal.getsignal() can still report the pre-Tk Python handler. Re-arm
    # unconditionally before releasing an interrupt queued during startup.
    # See CPython issue 157672 (Tcl_Exit(1), which bypasses Python cleanup).
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, handled)
    try:
        return _tk()
    finally:
        try:
            for number in handled:
                signal.signal(number, record_signal)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def main(argv=None, *, desktop_outbound=None, attachment_review=None):
    parser = argparse.ArgumentParser(description="Dottttt Unix 本机桌面：默认离线，关窗即停止本次服务。")
    parser.add_argument("--db", required=True, metavar="ABSOLUTE_PATH", help="原数据文件的绝对路径；不选择默认工作区")
    parser.add_argument("--port", default=8765, type=int, help="本机 127.0.0.1 端口，默认 8765（0 由系统选择）")
    parser.add_argument("--chat-model", help="仅本次原生聊天的模型名称，仍需在桌面确认")
    parser.add_argument("--chat-model-port", help="你已运行的本机模型数字端口（不接受网址）")
    args = parser.parse_args(argv)
    if sys.version_info < (3, 11):
        parser.exit(2, "请使用 Python 3.11 或以上版本。\n")
    if sys.platform not in ("linux", "darwin"):
        parser.exit(2, "该前台入口仅用于 Linux/macOS。Windows 请按 INSTALL_WINDOWS.md 启动。\n")
    if not 0 <= args.port <= 65535:
        parser.error("--port 须为 0 至 65535")

    if desktop_outbound is not None:
        from mobile_outbound_runtime import DesktopOutboundLaunch
        if (type(desktop_outbound) is not DesktopOutboundLaunch
                or args.chat_model is not None or args.chat_model_port is not None):
            parser.error("出站续聊须使用独立的本机启动模式。")

    chat_choice = None
    if args.chat_model is not None or args.chat_model_port is not None:
        if args.chat_model is None or args.chat_model_port is None:
            parser.error("--chat-model 与 --chat-model-port 必须一起指定")
        from desktop_local_model_settings import preview_model_setting
        try:
            chat_choice = preview_model_setting(enabled=True, name=args.chat_model, port=args.chat_model_port,
                                                assistant_port=args.port)
        except ValueError as exc:
            parser.error(str(exc))

    root = app = backend = review_host = review_entry = product_controls = None
    check_lifetime = None
    interrupted = 0

    def record_signal(number, _frame):
        # A Python signal handler only records intent; all Tk/cleanup stays on
        # the main thread outside the handler.
        nonlocal interrupted
        interrupted = number

    originals = {number: signal.signal(number, record_signal) for number in (signal.SIGINT, signal.SIGTERM)}
    previous_mask = os.umask(0o077)
    os.umask(previous_mask | 0o077)
    try:
        db = _database(args.db)
        if attachment_review is not None:
            from native_attachment_review import OwnedEvaluation
            if (type(attachment_review) is not OwnedEvaluation or desktop_outbound is not None
                    or chat_choice is not None or args.port != 0):
                raise ValueError("附件演练仅限独立、默认离线的隔离本机工作区。")
            attachment_review.admit(db)
        if interrupted:
            return 128 + interrupted
        tk, root = _initialize_tk(record_signal, originals)
        if interrupted:
            return 128 + interrupted
        root.withdraw()
        if interrupted:
            return 128 + interrupted
        from server import LoopbackPortUnavailable, UnixChatModelLaunch, serve

        selection = UnixChatModelLaunch(db, chat_choice.name, chat_choice.port) if chat_choice is not None else None
        backend = _OwnedService(db, args.port, serve, LoopbackPortUnavailable, chat_selection=selection,
                                desktop_outbound=desktop_outbound,
                                ordinary_text=selection is None and attachment_review is None and desktop_outbound is None)
        backend.worker.start()
        while not backend.available.wait(.08) and not interrupted:
            pass
        if interrupted:
            return 128 + interrupted
        if backend.server is None or backend.finished.is_set():
            raise ValueError(backend.error or "未能启动本机服务；请检查数据目录和磁盘空间。不会接管其他进程或重置数据。")

        port = backend.server.server_port
        if desktop_outbound is not None:
            app = _window(root, port, desktop_outbound_owner=backend.desktop_outbound_owner)
        elif selection is None:
            app = (_window(root, port, _text_service=backend) if attachment_review is None
                   else _window(root, port))
            if attachment_review is not None:
                from native_attachment_review import install_entry
                review_host = attachment_review.mount(backend, app)
                review_entry = install_entry(app, review_host)
                if review_entry is None:
                    raise ValueError("未能绑定当前原生窗口，未启用附件演练。")
            else:
                # Ordinary native attachment suggestions are separate from
                # the private evaluator and from the HTTP/chat model path.
                # Merely opening this controls panel never contacts a model.
                from attachment_model_workbench import NativeProductControls
                try:
                    product_controls = NativeProductControls(app, backend, db)
                    app._product_attachment_controls = product_controls
                except (OSError, ValueError, RuntimeError):
                    pass  # A workspace without private ownership stays offline.
                backend._mount_archive(app)
            # Do not mount transport/owner controls, open any DB, or grant this
            # view pilot provenance. Only borrow this launcher's live store.
            from mobile_desktop_phone_setup import DesktopPhoneContext
            try:
                original = db.lstat()
                identity = (original.st_dev, original.st_ino) if stat.S_ISREG(original.st_mode) else None
            except OSError:
                identity = None  # Readiness is optional and must not break ordinary chat.

            def readiness(thread_id):
                if (identity is None or backend.finished.is_set() or not backend.worker.is_alive()
                        or backend.server is None or backend.server.server_port != port):
                    return None
                return DesktopPhoneContext(backend.server.assistant.store, db, thread_id, None, _MODEL_URL,
                                           unix_file_identity=identity)

            app._phone_readiness = readiness
            app.mobile_button.configure(text="手机续聊设置检查")
        else:
            app = _window(root, port, native_chat=(selection, backend.server.unix_chat_model,
                                                   backend.server.assistant))
        def close_window():
            if app.confirm_attachment_exit():
                root.quit()

        ordinary = selection is None and attachment_review is None and desktop_outbound is None
        if ordinary:
            _mount_local_data_help(root)
        root.protocol("WM_DELETE_WINDOW", close_window if ordinary else root.quit)
        if interrupted:
            return 128 + interrupted
        announced = False

        def check_lifetime():
            nonlocal announced
            if interrupted or backend.finished.is_set():
                root.quit()
                return
            root.after(80, check_lifetime)
            # The earlier HTTP startup line proves the worker, not the Tk UI.
            if not announced and root.winfo_viewable():
                announced = True
                system = root.tk.call("tk", "windowingsystem")
                version = root.tk.call("package", "provide", "Tk")
                try:
                    print(f"Local Desktop: ready ({system}, Tk {version})", flush=True)
                except OSError:
                    pass  # A closed output pipe is not a desktop failure.

        root.after(0, check_lifetime)
        root.deiconify()
        root.mainloop()
        # Keep the view alive on Tk's thread while its owned timers stop.
        if interrupted:
            return 128 + interrupted
        if backend.finished.is_set():
            raise ValueError(backend.error or "本机服务已意外退出；请重新启动并核对最后一次操作。")
        return 0
    except (OSError, ValueError) as exc:
        # These are launcher path/validation failures; don't log raw request
        # data, SQLite tracebacks, or local paths.
        note = str(exc) if type(exc) is ValueError else "无法启动本机桌面；请检查目录权限和磁盘空间。"
        print("启动失败：" + note, file=sys.stderr, flush=True)
        return 1
    except Exception as exc:
        if root is None or not isinstance(exc, tk.TclError):
            raise
        print("无法创建 Tk 桌面。请用 python3 -m tkinter 检查图形环境。", file=sys.stderr, flush=True)
        return 1
    finally:
        try:
            # The polling callback captures itself and root. Cancellation
            # removes Tk's reference, not this Python cycle; break it on Tk.
            check_lifetime = None
            if backend is not None:
                backend.close_text()
            if product_controls is not None:
                product_controls.close()
            if review_entry is not None:
                review_entry.close()
            if review_host is not None:
                review_host.close()
            if backend is not None:
                backend.deactivate_chat()
            if app is not None and desktop_outbound is not None:
                app.close_outbound_controls()
            if root is not None:
                try:
                    if root._tclCommands is not None:
                        # Cancel interpreter events without deleting a
                        # child's callbacks via the root widget's registry.
                        # Each owning widget frees its own commands on exit.
                        for timer in root.tk.splitlist(root.tk.call("after", "info")):
                            root.tk.call("after", "cancel", timer)
                        root.destroy()
                finally:
                    if app is not None:
                        app.release_native_view()
        finally:
            try:
                if backend is not None:
                    backend.close()
            finally:
                os.umask(previous_mask)
                for number, previous in originals.items():
                    signal.signal(number, previous)


if __name__ == "__main__":
    raise SystemExit(main())
