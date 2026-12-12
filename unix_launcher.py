"""One foreground native window and its own offline loopback service."""
import argparse
import os
from pathlib import Path
import signal
import sqlite3
import stat
import sys
import threading


_MODEL_URL = "http://127.0.0.1:11434/v1/chat/completions"
_WORKSPACE_LOCKED = "该数据库正被另一服务占用，或无法加锁。"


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
    return db


class _OwnedService:
    def __init__(self, db, port, serve, port_unavailable):
        self.available = threading.Event()
        self.finished = threading.Event()
        self.server = None
        self.error = None
        self.worker = threading.Thread(target=self._run, args=(db, port, serve, port_unavailable),
                                       name="unix-owned-loopback")

    def _ready(self, server):
        self.server = server
        self.available.set()

    def _run(self, db, port, serve, port_unavailable):
        try:
            serve(db, port, None, _MODEL_URL, on_ready=self._ready)
        except port_unavailable:
            self.error = "本机端口已被占用或保留；本次不会连接或关闭占用它的程序。请回到原窗口或明确另选 --port。"
        except sqlite3.Error as exc:
            code = getattr(exc, "sqlite_errorcode", 0)
            primary = code & 0xff if isinstance(code, int) else 0
            if primary in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT):
                self.error = "SQLite 无法读取该数据文件；未重置数据。请先停止其他实例并完整备份。"
            elif primary in (sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY):
                self.error = _WORKSPACE_LOCKED
        except ValueError as exc:
            if exc.args == (_WORKSPACE_LOCKED,):
                self.error = _WORKSPACE_LOCKED
        except Exception:
            # A service traceback can expose local paths or other workspace details.
            pass
        finally:
            self.finished.set()
            self.available.set()

    def close(self):
        if self.worker.ident is None:
            return
        # serve() publishes only after successful bind and complete backend
        # setup, just before serve_forever. Never probe/adopt a port or PID.
        self.available.wait()
        if self.server is not None and not self.finished.is_set():
            self.server.shutdown()
        self.worker.join()


def _window(root, port):
    import tkinter as tk

    from assistant_desktop import AssistantAPI, AssistantWindow
    from desktop import Desktop, LocalAPI

    class UnixWindow(AssistantWindow):
        files_window = None

        def open_files(self):
            # Keep the ordinary workbench in the same Tk lifetime. Closing
            # the launcher cannot leave another standalone client behind.
            if self.files_window is None or not self.files_window.winfo_exists():
                self.files_window = tk.Toplevel(self.root)
                Desktop(self.files_window, LocalAPI(self.api.port))
                self.files_window.protocol("WM_DELETE_WINDOW", self.files_window.withdraw)
            self.files_window.deiconify()
            self.files_window.lift()

    return UnixWindow(root, AssistantAPI(port))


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


def main(argv=None):
    parser = argparse.ArgumentParser(description="Dottttt Unix 本机桌面：一条命令启动并拥有离线服务，关窗即停止。")
    parser.add_argument("--db", required=True, metavar="ABSOLUTE_PATH", help="原数据文件的绝对路径；不选择默认工作区")
    parser.add_argument("--port", default=8765, type=int, help="本机 127.0.0.1 端口，默认 8765（0 由系统选择）")
    args = parser.parse_args(argv)
    if sys.version_info < (3, 11):
        parser.exit(2, "请使用 Python 3.11 或以上版本。\n")
    if sys.platform not in ("linux", "darwin"):
        parser.exit(2, "该前台入口仅用于 Linux/macOS。Windows 请按 INSTALL_WINDOWS.md 启动。\n")
    if not 0 <= args.port <= 65535:
        parser.error("--port 须为 0 至 65535")

    root = backend = None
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
        if interrupted:
            return 128 + interrupted
        tk, root = _initialize_tk(record_signal, originals)
        if interrupted:
            return 128 + interrupted
        root.withdraw()
        if interrupted:
            return 128 + interrupted
        from server import LoopbackPortUnavailable, serve

        backend = _OwnedService(db, args.port, serve, LoopbackPortUnavailable)
        backend.worker.start()
        while not backend.available.wait(.08) and not interrupted:
            pass
        if interrupted:
            return 128 + interrupted
        if backend.server is None or backend.finished.is_set():
            raise ValueError(backend.error or "未能启动本机服务；请检查数据目录和磁盘空间。不会接管其他进程或重置数据。")

        app = _window(root, backend.server.server_port)
        root.protocol("WM_DELETE_WINDOW", root.quit)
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
            if root is not None:
                try:
                    for timer in root.tk.splitlist(root.tk.call("after", "info")):
                        root.after_cancel(timer)
                    root.destroy()
                except tk.TclError:
                    pass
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
