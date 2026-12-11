"""Installed Windows entry point. Own, never adopt, one loopback server."""
import argparse
from pathlib import Path
import os
import queue
import sqlite3
import threading
import webbrowser

from assistant_desktop import AssistantAPI, AssistantWindow
from desktop import Desktop, LocalAPI
from server import LoopbackPortUnavailable, serve

CONTROL_TITLE = "Dottttt · 本机服务"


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
        if primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return StartupFailure("Dottttt · 本机数据正在使用",
                                  "SQLite 暂时无法取得所需的锁。请先退出其他助手或正在使用该数据的应用，"
                                  "再重新打开。不要删除数据库或锁文件。")
    # Workbench deliberately collapses all service-lock acquisition failures.
    # Do not claim the lock definitely belongs to a running second process.
    if type(exc) is ValueError and exc.args == ("该数据库正被另一服务占用，或无法加锁。",):
        return StartupFailure("Dottttt · 无法锁定本机数据",
                              "可能已有助手在运行，或当前目录无法加锁。请先查看原来的本机服务窗口；"
                              "确认已退出并有目录写权限后再试。不要删除锁文件。")
    return StartupFailure("Dottttt 启动失败",
                          "本机服务未启动，原因未能确认。请检查数据目录的访问权限和磁盘空间后再试。"
                          "不会接管其他服务或自动重置数据。")


class Backend:
    def __init__(self, db, port, model=None, model_url="http://127.0.0.1:11434/v1/chat/completions"):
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
            serve(*self._args, on_ready=ready)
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

    def close(self):
        if self._server is not None and self._thread.is_alive():
            self._server.shutdown()
        if self._thread.ident is not None:
            self._thread.join()


class InstalledWindow(AssistantWindow):
    def __init__(self, root, api):
        self.files_window = None
        super().__init__(root, api)

    def open_files(self):
        import tkinter as tk
        if self.files_window is not None and self.files_window.winfo_exists():
            self.files_window.deiconify()
            self.files_window.lift()
            return
        self.files_window = tk.Toplevel(self.root)
        # The installed executable is not a Python interpreter: use the real UI
        # in this process rather than attempting to invoke an unpacked .py file.
        Desktop(self.files_window, LocalAPI(self.api.port))
        self.files_window.protocol("WM_DELETE_WINDOW", self.files_window.withdraw)


def run_gui(port, web=False):
    import tkinter as tk
    from tkinter import ttk
    root = tk.Tk()
    control = tk.Toplevel(root)
    control.withdraw()
    control.title(CONTROL_TITLE)
    control.resizable(False, False)
    app = InstalledWindow(root, AssistantAPI(port))
    web_url = f"http://127.0.0.1:{port}/assistant"
    box = ttk.Frame(control, padding=20)
    box.pack(fill="both", expand=True)
    ttk.Label(box, text="本机服务正在运行", font=("TkDefaultFont", 13, "bold")).pack(anchor="w")
    ttk.Label(box, text="关闭助手窗口后，提醒和 Web 仍可使用。").pack(anchor="w", pady=5)
    ttk.Label(box, text=web_url).pack(anchor="w", pady=4)

    def show_desktop():
        control.withdraw()
        root.deiconify()
        root.lift()
        root.after_idle(lambda: app.compose.focus_set())

    def show_control():
        if app.files_window is not None and app.files_window.winfo_exists():
            app.files_window.withdraw()
        root.withdraw()
        control.deiconify()
        control.lift()

    def open_web():
        webbrowser.open(web_url, new=2)

    def stop():
        root.quit()

    for text, fn in (("返回助手", show_desktop), ("打开 Web", open_web), ("退出本机服务", stop)):
        ttk.Button(box, text=text, command=fn).pack(fill="x", pady=3)
    menu = tk.Menu(root)
    service = tk.Menu(menu, tearoff=False)
    service.add_command(label="打开 Web", command=open_web)
    service.add_command(label="收起到服务窗口", command=show_control)
    service.add_separator()
    service.add_command(label="退出本机服务", command=stop)
    menu.add_cascade(label="本机服务", menu=service)
    root.configure(menu=menu)
    root.protocol("WM_DELETE_WINDOW", show_control)
    control.protocol("WM_DELETE_WINDOW", stop)
    if web:
        show_control()
        root.after_idle(open_web)
    try:
        root.mainloop()
    finally:
        root.destroy()


def main(argv=None):
    import tkinter as tk
    from tkinter import messagebox
    p = argparse.ArgumentParser(description="本机个人助理")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--web", action="store_true", help="先打开 Web 客户端")
    p.add_argument("--model", help="仅指定已经安装并运行的本机模型；不自动下载")
    p.add_argument("--model-url", default="http://127.0.0.1:11434/v1/chat/completions")
    args = p.parse_args(argv)
    if not 1 <= args.port <= 65535:
        p.error("port must be in 1..65535")
    backend = None
    try:
        base = os.environ.get("LOCALAPPDATA")
        if not base or not Path(base).is_absolute():
            raise RuntimeError("找不到当前 Windows 用户的数据目录。")
        data = Path(base) / "Dottttt" / "data"
        data.mkdir(parents=True, exist_ok=True)
        backend = Backend(data / "assistant.sqlite", args.port, args.model, args.model_url)
        port = backend.start()
        run_gui(port, args.web)
    except (OSError, RuntimeError, ValueError, tk.TclError) as exc:
        note = str(exc)
        try:
            title = exc.title if isinstance(exc, StartupFailure) else "Dottttt 启动失败"
            messagebox.showerror(title, note)
        except tk.TclError:
            pass
        return 1
    finally:
        if backend is not None:
            backend.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
