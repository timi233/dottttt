"""Ordinary Unix foreground entry tests, with synthetic private profiles only."""
from contextlib import contextmanager, redirect_stderr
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

    def test_missing_tk_has_actionable_diagnostic_before_data_writes(self):
        with patch.dict(sys.modules, {"tkinter": None}):
            code, note = self.run_preflight(self.db)
        self.assertEqual(code, 1)
        self.assertIn("没有 Tcl/Tk", note)
        self.assertIn("python3 -m tkinter", note)
        self.assertEqual(list(self.root.iterdir()), [])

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
                                 cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertTrue(select.select([child.stdout], [], [], 12)[0], "launch did not announce readiness")
            line = child.stdout.readline()
            found = re.fullmatch(r"Local Assistant: http://127\.0\.0\.1:([0-9]+)/  \[offline\]\n", line)
            self.assertIsNotNone(found, "foreground CLI did not announce its own offline listener")
            yield child, int(found.group(1))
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
        with self.active_cli() as (child, port):
            api = AssistantAPI(port)
            self.assertFalse(api.request(BASE)["model_enabled"])
            new_thread = api.request(BASE + "/threads", {"title": "Unix synthetic CLI"})
            self.assertTrue(new_thread["id"])
            result = self.run_cli("--port", "0")
            self.assertEqual(result.returncode, 1)
            self.assertIn("正被另一服务占用", result.stderr)
            self.assertEqual([r["id"] for r in api.request(BASE)["threads"]], [new_thread["id"]])
            child.send_signal(signal.SIGINT)
            _, error = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 130)
            self.assertEqual(error, "")
        _rebind(port)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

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
            def capture(root, port):
                app = real_window(root, port)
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
                        root.after(30, check)
                    except Exception as exc:
                        errors.append(exc)
                        root.quit()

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
