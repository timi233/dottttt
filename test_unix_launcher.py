"""Ordinary Unix foreground entry tests, with synthetic private profiles only."""
from contextlib import closing, contextmanager, redirect_stderr
from io import StringIO
import os
from pathlib import Path
import re
import select
import signal
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_desktop import AssistantAPI, BASE, thread_path
import unix_launcher as launcher


ENTRY = Path(launcher.__file__).resolve()
SUPPORTED = sys.platform in ("linux", "darwin")


@unittest.skipUnless(SUPPORTED, "Unix launcher")
class PreflightTest(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory(prefix="dot-unix-preflight-")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.db = self.root / "exact-profile.sqlite"

    def run_preflight(self, db, *args):
        error = StringIO()
        with redirect_stderr(error):
            code = launcher.main(["--db", str(db), *args])
        return code, error.getvalue()

    def test_relative_or_unprepared_path_rejected_before_tk(self):
        with patch.object(launcher, "_tk", side_effect=AssertionError("unexpected Tk")):
            code, note = self.run_preflight("relative.sqlite")
            self.assertEqual(code, 1)
            self.assertIn("绝对路径", note)
            code, note = self.run_preflight(self.root / "unprepared" / "db")
            self.assertEqual(code, 1)
            self.assertIn("找不到数据目录", note)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_owner_directory_and_main_or_sidecar_link_rejected(self):
        sibling = self.root / "unchanged"
        sibling.write_bytes(b"untouched synthetic file")
        with patch.object(launcher, "_tk", side_effect=AssertionError("unexpected Tk")):
            for candidate in (self.db, Path(str(self.db) + ".service-lock")):
                with self.subTest(candidate=candidate.name):
                    candidate.symlink_to(sibling)
                    code, note = self.run_preflight(self.db)
                    self.assertEqual(code, 1)
                    self.assertIn("不能是链接", note)
                    candidate.unlink()
            self.root.chmod(0o720)
            try:
                code, note = self.run_preflight(self.db)
                self.assertEqual(code, 1)
                self.assertIn("其他用户不可写", note)
            finally:
                self.root.chmod(0o700)
        self.assertEqual(sibling.read_bytes(), b"untouched synthetic file")
        self.assertFalse(self.db.exists())

    def test_existing_primary_and_companions_require_owner_readwrite_before_tk(self):
        # A permission-bit prerequisite, not an elevation or chmod workaround.
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("CREATE TABLE fixture(value INTEGER)")
        self.db.chmod(0o600)
        primary = self.db.read_bytes()
        suffixes = ("", "-journal", "-wal", "-shm", ".service-lock", ".service-lock-journal",
                    ".service-lock-wal", ".service-lock-shm")
        with patch.object(launcher, "_tk", side_effect=AssertionError("unexpected Tk")):
            for suffix in suffixes:
                selected = Path(str(self.db) + suffix)
                if suffix:
                    selected.write_bytes(b"synthetic companion")
                try:
                    for mode in (0o400, 0o200):
                        selected.chmod(mode)
                        expected=set(self.root.iterdir())
                        code,note=self.run_preflight(self.db)
                        self.assertEqual(code,1)
                        self.assertIn("读取和写入",note)
                        self.assertEqual(set(self.root.iterdir()),expected)
                        self.assertEqual(selected.stat().st_mode & 0o777,mode)
                finally:
                    selected.chmod(0o600)
                self.assertEqual(selected.read_bytes(),b"synthetic companion" if suffix else primary)
                if suffix:
                    selected.unlink()
        # Ordinary new path and existing writable primary remain admitted;
        # they do not acquire any lock in this metadata-only prerequisite.
        self.assertEqual(launcher._database(self.db),self.db)
        self.assertEqual(launcher._database(self.root/"new.sqlite"),self.root/"new.sqlite")
        self.assertEqual(list(self.root.iterdir()),[self.db])

    def test_existing_zero_byte_main_never_means_create_even_without_companions(self):
        self.db.touch(mode=0o600, exist_ok=False)
        before = self.db.stat()
        with patch.object(launcher, "_tk", side_effect=AssertionError("unexpected Tk")):
            code, note = self.run_preflight(self.db)
        self.assertEqual(code, 1)
        self.assertIn("未初始化或改写", note)
        self.assertEqual([self.db], list(self.root.iterdir()))
        after = self.db.stat()
        self.assertEqual((after.st_dev, after.st_ino, after.st_mtime_ns, after.st_size),
                         (before.st_dev, before.st_ino, before.st_mtime_ns, 0))
        self.assertEqual(launcher._database(self.root / "unused.sqlite"), self.root / "unused.sqlite")

    def test_nonempty_short_existing_primary_preserved_by_size_only(self):
        lease = Path(str(self.db) + ".service-lock")
        lease.write_bytes(b"retained synthetic companion")
        lease.chmod(0o600)
        for length in (1, launcher._MIN_SQLITE_HEADER - 1):
            with self.subTest(length=length):
                payload = b"x" * length
                self.db.write_bytes(payload)
                self.db.chmod(0o600)
                with patch.object(launcher, "_tk", side_effect=AssertionError("unexpected Tk")), \
                        patch.object(os, "open", side_effect=AssertionError("unexpected file read")):
                    code, note = self.run_preflight(self.db)
                self.assertEqual(code, 1)
                self.assertIn("长度不足完整 SQLite 头", note)
                self.assertIn("未重置数据", note)
                self.assertEqual(self.db.read_bytes(), payload)
                self.assertEqual(lease.read_bytes(), b"retained synthetic companion")
                self.assertEqual(set(self.root.iterdir()), {self.db, lease})
        # Exactly the header length is not general corruption validation.
        self.db.write_bytes(b"x" * launcher._MIN_SQLITE_HEADER)
        self.assertEqual(launcher._database(self.db), self.db)

    def test_missing_primary_with_any_existing_companion_is_not_a_new_workspace(self):
        with patch.object(launcher, "_tk", side_effect=AssertionError("unexpected Tk")):
            for suffix in ("-journal", "-wal", "-shm", ".service-lock", ".service-lock-journal",
                           ".service-lock-wal", ".service-lock-shm"):
                with self.subTest(suffix=suffix):
                    companion = Path(str(self.db) + suffix)
                    companion.write_bytes(b"retained companion")
                    companion.chmod(0o600)
                    code, note = self.run_preflight(self.db)
                    self.assertEqual(code, 1)
                    self.assertIn("未新建数据库", note)
                    self.assertEqual(list(self.root.iterdir()), [companion])
                    self.assertEqual(companion.read_bytes(), b"retained companion")
                    companion.unlink()

    def test_fresh_capacity_reads_only_the_exact_directory_fd_and_not_recovery_paths(self):
        real = os.fstatvfs
        seen = []
        expected = self.root.stat()

        def observe(fd):
            self.assertTrue(os.path.samestat(os.fstat(fd), expected))
            seen.append(fd)
            return real(fd)

        with patch.object(os, "fstatvfs", side_effect=observe):
            self.assertEqual(launcher._database(self.db), self.db)
            self.assertEqual(len(seen), 1)
            with closing(sqlite3.connect(self.db)) as conn:
                conn.execute("CREATE TABLE fixture(value INTEGER)")
            self.db.chmod(0o600)
            self.assertEqual(launcher._database(self.db), self.db)
            self.assertEqual(len(seen), 1)
            self.db.unlink()
            lease = Path(str(self.db) + ".service-lock")
            lease.write_bytes(b"synthetic retained lock")
            lease.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "找不到工作区主数据库"):
                launcher._database(self.db)
            self.assertEqual(len(seen), 1)
            self.assertEqual(lease.read_bytes(), b"synthetic retained lock")
        self.assertEqual(list(self.root.iterdir()), [lease])

    def test_fresh_capacity_refuses_an_actual_parent_replacement_before_volume_query(self):
        actual_open = os.open
        for kind in ("symlink", "different-directory"):
            with self.subTest(kind=kind):
                base = self.root / kind
                base.mkdir()
                original, replacement, retired = (base / name for name in ("original", "replacement", "retired"))
                original.mkdir()
                replacement.mkdir()

                def swap(path, flags, *args, **kwargs):
                    self.assertEqual(path, original)
                    original.rename(retired)
                    if kind == "symlink":
                        original.symlink_to(replacement, target_is_directory=True)
                    else:
                        replacement.rename(original)
                    return actual_open(path, flags, *args, **kwargs)

                with patch.object(os, "open", side_effect=swap), \
                        patch.object(os, "fstatvfs", side_effect=AssertionError("replacement volume queried")):
                    with self.assertRaisesRegex(ValueError, launcher._WORKSPACE_STORAGE.split("。")[0]):
                        launcher._database(original / "new.sqlite")
                self.assertFalse(list(retired.iterdir()))
                self.assertFalse(list(original.iterdir()))

    def test_owned_backend_storage_errors_use_fixed_advice_without_guessing_or_leaking(self):
        class PortUnavailable(Exception):
            pass
        for code, expected in (
                (sqlite3.SQLITE_CANTOPEN, launcher._WORKSPACE_STORAGE),
                (sqlite3.SQLITE_FULL, launcher._WORKSPACE_STORAGE),
                (sqlite3.SQLITE_READONLY | (3 << 8), launcher._WORKSPACE_STORAGE),
                (sqlite3.SQLITE_BUSY, launcher._WORKSPACE_LOCKED),
                (sqlite3.SQLITE_CORRUPT, "SQLite 无法读取该数据文件；未重置数据。请先停止其他实例并完整备份。"),
                (sqlite3.SQLITE_IOERR, None)):
            with self.subTest(code=code):
                error = sqlite3.OperationalError("synthetic private path should not be displayed")
                error.sqlite_errorcode = code
                def fail(*_args, **_kwargs):
                    raise error
                service = launcher._OwnedService(self.db, 0, fail, PortUnavailable)
                service._run(self.db, 0, fail, PortUnavailable)
                self.assertTrue(service.finished.is_set())
                self.assertIsNone(service.server)
                self.assertEqual(service.error, expected)
        self.assertFalse(self.db.exists())

    def test_missing_tk_has_actionable_diagnostic_before_data_writes(self):
        with patch.dict(sys.modules, {"tkinter": None}):
            code, note = self.run_preflight(self.db)
        self.assertEqual(code, 1)
        self.assertIn("没有 Tcl/Tk", note)
        self.assertIn("python3 -m tkinter", note)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_native_text_host_marker_cannot_be_selected_through_an_alternate_server_mode(self):
        from server import serve, _NATIVE_TEXT_STORE
        for opts in ({"_native_text_store":True},{"_native_text_store":object()},
                     {"_native_text_store":_NATIVE_TEXT_STORE,"unix_chat_model":object()},
                     {"_native_text_store":_NATIVE_TEXT_STORE,"mobile_loopback":object()},
                     {"_native_text_store":_NATIVE_TEXT_STORE,"desktop_outbound":object()},
                     {"_native_text_store":_NATIVE_TEXT_STORE,"model":"other"},
                     {"_native_text_store":_NATIVE_TEXT_STORE,"enable_file_watch":True}):
            with self.subTest(opts=opts), self.assertRaisesRegex(ValueError,"普通本机窗口"):
                serve(self.db,0,**opts)
            self.assertFalse(self.db.exists())

    def test_python_below_required_version_exits_before_project_imports(self):
        error = StringIO()
        with patch.object(launcher.sys, "version_info", (3, 10)), redirect_stderr(error):
            with self.assertRaises(SystemExit) as failure:
                launcher.main(["--db", str(self.db)])
        self.assertEqual(failure.exception.code, 2)
        self.assertIn("Python 3.11", error.getvalue())
        self.assertEqual(list(self.root.iterdir()), [])


def _rebind(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen()


@unittest.skipUnless(SUPPORTED, "Unix launcher")
class NativeLaunchTest(unittest.TestCase):
    def setUp(self):
        if sys.platform == "linux" and not os.environ.get("DISPLAY"):
            self.skipTest("native launch needs an isolated X11 DISPLAY")
        try:
            import tkinter
        except ImportError:
            self.skipTest("native launch needs Tk")
        workspace = TemporaryDirectory(prefix="dot-unix-real-")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.db = self.root / "existing-name.sqlite"

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-B", str(ENTRY), "--db", str(self.db), *args],
                              cwd=self.root, capture_output=True, text=True, timeout=15)

    @contextmanager
    def active_cli(self):
        child = subprocess.Popen([sys.executable, "-B", str(ENTRY), "--db", str(self.db), "--port", "0"],
                                 cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 12
            prefix = bytearray()
            expected = b"aqua" if sys.platform == "darwin" else b"x11"
            desktop = rb"^Local Desktop: ready \(" + expected + rb", Tk [^\r\n]+\)\n"
            # Read from the pipe's fd, not TextIO's separate prefetch buffer.
            while (remaining := deadline - time.monotonic()) > 0 and len(prefix) < 8192:
                if not select.select([child.stdout], [], [], remaining)[0]:
                    break
                chunk = os.read(child.stdout.fileno(), 4096)
                if not chunk:
                    break
                prefix.extend(chunk)
                if re.search(desktop, prefix, re.MULTILINE):
                    break
            found = re.search(rb"^Local Assistant: http://127\.0\.0\.1:([0-9]+)/  \[offline\]\n",
                              prefix, re.MULTILINE)
            if not found or not re.search(desktop, prefix, re.MULTILINE):
                error = b""
                if child.poll() is not None:
                    _, error = child.communicate(timeout=5)
                self.fail(f"expected owned HTTP and mapped native Tk: exit={child.poll()!r}, "
                          f"stdout={bytes(prefix)!r}, stderr={error!r}")
            yield child, int(found.group(1)), bytes(prefix)
        finally:
            if child.poll() is None:
                child.send_signal(signal.SIGINT)
                try:
                    child.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    child.kill()  # Only this disposable child, never an attached/guessed process.
                    child.communicate(timeout=5)
            else:
                child.communicate(timeout=5)

    def test_port_collision_checks_before_db_creation_and_never_contacts_listener(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as foreign:
            foreign.bind(("127.0.0.1", 0))
            foreign.listen()
            foreign.setblocking(False)
            port = foreign.getsockname()[1]
            result = self.run_cli("--port", str(port))
            self.assertEqual(result.returncode, 1)
            self.assertIn("本次不会连接或关闭", result.stderr)
            self.assertEqual(list(self.root.iterdir()), [])
            with self.assertRaises(BlockingIOError):
                foreign.accept()
            # The independently owned listener is still usable.
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                incoming, _ = foreign.accept()
                incoming.close()

    def test_same_profile_denied_on_different_port_then_sigint_releases_owned_port(self):
        with self.active_cli() as (child, port, ready):
            api = AssistantAPI(port)
            self.assertFalse(api.request(BASE)["model_enabled"])
            new_thread = api.request(BASE + "/threads", {"title": "Unix synthetic CLI"})
            self.assertTrue(new_thread["id"])
            result = self.run_cli("--port", "0")
            self.assertEqual(result.returncode, 1)
            self.assertIn("正被另一服务占用", result.stderr)
            self.assertEqual([r["id"] for r in api.request(BASE)["threads"]], [new_thread["id"]])
            if child.poll() is not None:
                output, error = child.communicate(timeout=5)
                self.fail(f"desktop exited before SIGINT: exit={child.returncode}, "
                          f"stdout={ready + output!r}, stderr={error!r}")
            child.send_signal(signal.SIGINT)
            output, error = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 130, f"stdout={ready + output!r}; stderr={error!r}")
            self.assertEqual(error, b"")
        _rebind(port)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_interrupt_queued_during_tk_signal_override_does_not_start_service(self):
        real_tk = launcher._tk
        third_party = []

        def tk_overwrites_handler():
            widgets = real_tk()
            signal.signal(signal.SIGINT, lambda *_: third_party.append("bad"))
            signal.raise_signal(signal.SIGINT)
            return widgets

        with patch.object(launcher, "_tk", tk_overwrites_handler), \
                patch.object(launcher, "_OwnedService", side_effect=AssertionError("unexpected server")):
            self.assertEqual(launcher.main(["--db", str(self.db), "--port", "0"]), 130)
        self.assertEqual(third_party, [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_termination_signal_after_tk_overrides_handler_releases_owned_port(self):
        real_tk, real_window = launcher._tk, launcher._window
        third_party, listener = [], []

        def tk_overwrites_handler():
            widgets = real_tk()
            signal.signal(signal.SIGTERM, lambda *_: third_party.append("bad"))
            return widgets

        def send_from_mainloop(root, port, **opts):
            window = real_window(root, port, **opts)
            listener.append(port)

            def terminate():
                signal.raise_signal(signal.SIGTERM)
                # Do not hang a regression when the wrong handler runs.
                if third_party:
                    root.quit()

            root.after_idle(terminate)
            return window

        with patch.object(launcher, "_tk", tk_overwrites_handler), \
                patch.object(launcher, "_window", send_from_mainloop):
            self.assertEqual(launcher.main(["--db", str(self.db), "--port", "0"]), 143)
        self.assertEqual(third_party, [])
        self.assertEqual(len(listener), 1)
        _rebind(listener[0])

    @unittest.skipUnless(sys.platform == "linux", "Linux has no display when DISPLAY is absent")
    def test_no_display_does_not_start_service_or_touch_profile(self):
        env = dict(os.environ)
        env.pop("DISPLAY", None)
        result = subprocess.run([sys.executable, "-B", str(ENTRY), "--db", str(self.db), "--port", "0"],
                                cwd=self.root, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn("无法打开 Tk 窗口", result.stderr)
        self.assertNotIn("Local Assistant:", result.stdout)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_corrupt_profile_preserved_without_reset(self):
        payload = b"intentionally not SQLite; local synthetic content"
        self.db.write_bytes(payload)
        result = self.run_cli("--port", "0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("未重置数据", result.stderr)
        self.assertNotIn(payload.decode(), result.stderr)
        self.assertEqual(self.db.read_bytes(), payload)

    def test_native_wm_close_stops_service_and_reopens_exact_conversation(self):
        real_window = launcher._window
        text = "Unix 原生会话验收 731"
        observed = {}
        errors = []

        def launch_once(reopen):
            def capture(root, port, **opts):
                app = real_window(root, port, **opts)
                observed["port"] = port
                limit = time.monotonic() + 12
                if reopen:
                    step = "history"
                else:
                    step = "ready"

                def check():
                    nonlocal step
                    try:
                        self.assertLess(time.monotonic(), limit, f"native step stuck: {step}")
                        if step == "ready" and app.snapshot and root.winfo_viewable():
                            self.assertIn("离线模式", app.connection.get())
                            expected = "aqua" if sys.platform == "darwin" else "x11"
                            self.assertEqual(str(root.tk.call("tk", "windowingsystem")), expected)
                            app.open_files()
                            step = "workbench"
                        if step == "workbench" and app.files_window.winfo_viewable():
                            self.assertEqual(app.files_window.master, root)
                            app.files_window.tk.call(app.files_window.protocol("WM_DELETE_WINDOW"))
                            step = "draft"
                        if step == "draft" and not app.files_window.winfo_viewable():
                            app.compose.insert("1.0", text)
                            app.send_button.invoke()
                            step = "history"
                        if (step == "history" and text in app.history.get("1.0", "end-1c")
                                and "send" not in app.active):
                            messages = app.api.request(thread_path(app.chat_id))["messages"]
                            self.assertEqual([m["text"] for m in messages if m["role"] == "user"], [text])
                            if reopen:
                                self.assertEqual(app.chat_id, observed["thread"])
                            else:
                                observed["thread"] = app.chat_id
                            # Execute the actual registered Tk WM protocol callback,
                            # not a teardown helper or an injected shutdown switch.
                            root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                            return
                        current = check_ref()
                        if current is not None:
                            root.after(30, current)
                    except Exception as exc:
                        errors.append(exc)
                        root.quit()

                check_ref = ref(check)
                root.after(0, check)
                return app

            with patch.object(launcher, "_window", capture):
                self.assertEqual(launcher.main(["--db", str(self.db), "--port", "0"]), 0)
            if errors:
                raise errors[0]
            _rebind(observed["port"])

        launch_once(False)
        self.assertEqual(self.db.stat().st_mode & 0o077, 0)
        launch_once(True)
        self.assertFalse((self.root / "assistant.sqlite").exists())
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")


if __name__ == "__main__":
    unittest.main()
