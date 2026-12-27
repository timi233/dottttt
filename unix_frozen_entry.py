"""Default-offline frozen desktop entry for a dock/app-menu launch.

The workspace here is independent of the source launcher/legacy installs.
Do not search, auto-migrate, inspect configuration, or opt in to a provider or
phone transport. Reuse the foreground Unix launcher and its one local service.
"""
import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import stat
import sys

try:
    from tkinter import TclError
except ImportError:
    class TclError(Exception):
        """Permit a sanitized display error when Tk is not installed."""

import unix_launcher
from unix_frozen_dialogs import confirm_new_workspace, show_startup_error


_DEFAULT_PORT = 8765
_SYSTEM_STICKY = {Path("/tmp"), Path("/var/tmp"), Path("/private/tmp"), Path("/private/var/tmp")}
_SIDECARS = ("-journal", "-wal", "-shm", ".service-lock", ".service-lock-journal",
             ".service-lock-wal", ".service-lock-shm")
_NOTES = {
    "workspace": "工作区路径不安全或不可用。请选择归当前用户所有、不含链接的私有目录和普通数据文件。",
    "recovery": "找不到或无法读取工作区数据库。未新建或重置数据，请保留原数据库及所有辅助文件，再从完整备份恢复。",
    "access": "工作区文件未同时允许当前账号读取和写入。未启动服务；请保留原件，在另一私有目录准备可读写的完整副本再打开。",
    "storage": "工作区存储无法打开或写入。请保留原数据库及所有辅助文件，检查本机卷和目录的读写状态，或在另一私有目录准备可读写的完整备份副本。",
    "display": "无法打开桌面窗口。请从已登录、支持 Tk 的桌面会话启动。",
    "port": "本机所需端口已被占用。请回到原窗口，或明确另选一个本机端口。",
    "locked": "工作区正在使用。请先正常退出原窗口，不要删除数据库或锁文件。",
    "startup": "未能启动本机桌面。请检查目录权限、磁盘空间及是否已有一个窗口在运行。",
}


class _WorkspaceError(ValueError):
    def __init__(self, kind="workspace"):
        self.kind = kind
        super().__init__(_NOTES[kind])


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        # Unrecognized switches might include secrets. Do not echo argv.
        self.print_usage(sys.stderr)
        self.exit(2, "参数无效。请使用 --db 绝对路径 和可选的 --port 0–65535。\n")


class _LaunchStream(io.TextIOBase):
    """A bounded sink or a transparent tee; never leave a diagnostic file."""
    def __init__(self, target=None):
        super().__init__()
        self.target = target
        self.kind = "startup"

    @property
    def encoding(self):
        return getattr(self.target, "encoding", None) or "utf-8"

    def write(self, text):
        # Recognize only fixed launcher messages. Never retain or display raw
        # exception strings, environment values, profile paths or task text.
        if "本机端口已被占用" in text:
            self.kind = "port"
        elif "该数据库正被另一服务占用" in text:
            self.kind = "locked"
        elif ("无法创建 Tk 桌面" in text or text.startswith(
                ("启动失败：无法打开 Tk 窗口。", "启动失败：此 Python 没有 Tcl/Tk。"))):
            self.kind = "display"
        elif "SQLite 无法读取该数据文件" in text:
            self.kind = "recovery"
        elif unix_launcher._WORKSPACE_STORAGE in text:
            self.kind = "storage"
        if self.target is not None:
            try:
                self.target.write(text)
            except (OSError, ValueError):
                pass
        return len(text)

    def flush(self):
        if self.target is not None:
            try:
                self.target.flush()
            except (OSError, ValueError):
                pass


def _absolute(path):
    if path.anchor != "/" or ".." in path.parts or path == Path("/"):
        raise _WorkspaceError()
    return path


def _identity(info):
    return info.st_dev, info.st_ino


def _check_directory(path, info, home, *, final):
    uid, mode = os.geteuid(), stat.S_IMODE(info.st_mode)
    if final and (info.st_uid != uid or mode & 0o077 or mode & 0o700 != 0o700):
        raise _WorkspaceError()
    if home is not None and path.is_relative_to(home):
        if info.st_uid != uid or mode & 0o022:
            raise _WorkspaceError()
    elif info.st_uid not in (0, uid) or (mode & 0o022 and not (
            info.st_uid == 0 and mode & stat.S_ISVTX and path in _SYSTEM_STICKY)):
        raise _WorkspaceError()


@contextmanager
def _parent(db, *, home=None, created=None):
    """Walk physical directories; only make fixed subdirectories below home."""
    # Keep import/discovery safe on Windows. On POSIX we still require
    # both flags; never substitute a symlink-following open.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    parent = db.parent
    current = Path("/")
    fd = os.open(current, flags)
    try:
        _check_directory(current, os.fstat(fd), home, final=(current == parent))
        for part in parent.parts[1:]:
            child = current / part
            try:
                next_fd = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if home is None or not current.is_relative_to(home):
                    raise _WorkspaceError() from None
                if created is None:
                    yield None
                    return
                # Do not follow a replacement if another launch wins between
                # the missing-path check and this create/open.
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                else:
                    observed = os.stat(part, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISDIR(observed.st_mode) or observed.st_uid != os.geteuid():
                        raise _WorkspaceError()
                    created.append((child, _identity(observed)))
                next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            current = child
            _check_directory(current, os.fstat(fd), home, final=(current == parent))
        yield fd
    finally:
        os.close(fd)


def _workspace_exists(db, home=None, *, created=None):
    with _parent(db, home=home, created=created) as fd:
        if fd is None:
            return False
        members = {}
        for suffix in ("", *_SIDECARS):
            try:
                members[suffix] = os.stat(db.name + suffix, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
        if "" not in members:
            if members:
                raise _WorkspaceError("recovery")
            return False
        if any(not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
               or info.st_nlink != 1 or info.st_mode & 0o077 for info in members.values()):
            raise _WorkspaceError()
        if members[""].st_size == 0:
            raise _WorkspaceError("recovery")
        # This desktop opens a writable workspace, not a read-only preview.
        # Refuse before SQLite can create a service lock alongside a backup.
        if any(info.st_mode & 0o600 != 0o600 for info in members.values()):
            raise _WorkspaceError("access")
        # The existing, expected SQLite file is shorter than its complete
        # header. Preserve it and every sidecar without starting SQLite.
        if members[""].st_size < unix_launcher._MIN_SQLITE_HEADER:
            raise _WorkspaceError("recovery")
        return True


def _cleanup_empty(created):
    # Roll back only directories created by this launch which still have the
    # observed identity and no contents. Never remove an existing workspace,
    # another launch's directories, a DB, or any SQLite side file.
    for path, identity in reversed(created):
        try:
            current = path.lstat()
            if stat.S_ISDIR(current.st_mode) and _identity(current) == identity:
                path.rmdir()
        except OSError:
            pass


def _default_db(platform):
    home = _absolute(Path.home())
    base = ("Library/Application Support/Dottttt" if platform == "darwin" else ".local/share/dottttt")
    return home / base / "assistant.sqlite", home


def _report(kind, gui, *, linux_recovery_help=False):
    if gui:
        try:
            # Only the Linux package router explicitly exposes recover-chat.
            # The generic Unix entry and other errors keep their old advice.
            options = ({"linux_recovery_help": True}
                       if kind == "storage" and linux_recovery_help is True and sys.platform == "linux" else {})
            if show_startup_error(kind, **options):
                return
        except (OSError, RuntimeError, TclError):
            pass
    print("启动失败：" + _NOTES.get(kind, _NOTES["startup"]), file=sys.stderr, flush=True)


def main(argv=None, *, linux_recovery_help=False):
    argv = list(sys.argv[1:] if argv is None else argv)

    def report(kind, gui):
        _report(kind, gui, linux_recovery_help=linux_recovery_help)
    gui = not argv or sys.stderr is None
    diagnostic = _LaunchStream(sys.stderr if sys.stderr is not None else sys.__stderr__)
    with redirect_stdout(sys.stdout if sys.stdout is not None else _LaunchStream()), redirect_stderr(diagnostic):
        parser = _Parser(description="Dottttt 本机桌面（默认离线；关窗即停止本次服务）", allow_abbrev=False)
        parser.add_argument("--db", action="append", metavar="ABSOLUTE_PATH")
        parser.add_argument("--port", action="append", metavar="0–65535")
        args = parser.parse_args(argv)
        if argv and (args.db is None or len(args.db) != 1):
            parser.error("expected one explicit workspace")
        port = _DEFAULT_PORT
        if args.port is not None:
            raw = args.port[0]
            if len(args.port) != 1 or not 1 <= len(raw) <= 5 or not raw.isascii() or not raw.isdecimal():
                parser.error("invalid port")
            port = int(raw)
            if port > 65535:
                parser.error("invalid port")
        if sys.platform not in ("darwin", "linux") or not all(
                hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "geteuid")):
            report("startup", gui)
            return 2

        created = []
        try:
            try:
                if args.db is None:
                    db, home = _default_db(sys.platform)
                    if not _workspace_exists(db, home):
                        choice = confirm_new_workspace(db)
                        if choice is None:
                            # Tk could not show the prompt. No decision was made.
                            # Do not try another window on the same broken display.
                            report("display", False)
                            return 1
                        if choice is not True:
                            return 0
                        if _workspace_exists(db, home, created=created):
                            raise _WorkspaceError("locked")
                else:
                    db = _absolute(Path(args.db[0]).expanduser())
                    _workspace_exists(db)
            except (OSError, RuntimeError):
                raise _WorkspaceError() from None

            code = unix_launcher.main(["--db", os.fspath(db), "--port", str(port)])
            if code in (1, 2) and gui:
                # A known Tk startup failure is not an invitation to create a
                # second Tk interpreter just to show an error about the first.
                report(diagnostic.kind, diagnostic.kind != "display")
            return code
        except _WorkspaceError as exc:
            report(exc.kind, gui)
            return 1
        except (TclError, ImportError):
            report("display", False)
            return 1
        except (OSError, RuntimeError, ValueError):
            # A release build has no raw traceback of local profile paths or
            # settings even if an unexpected validation path failed.
            report("startup", gui)
            return 1
        finally:
            _cleanup_empty(created)


if __name__ == "__main__":
    raise SystemExit(main())
