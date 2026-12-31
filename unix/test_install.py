"""Process-level Unix offline install; always use a private disposable HOME."""
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
import ast
import json
import os
import re
import runpy
import select
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "unix" / "install.py"
CONTRACT = runpy.run_path(str(INSTALL))
PROGRAM, STATE, FILES = [CONTRACT[name] for name in ("PROGRAM", "STATE", "FILES")]
CHANGE = b"\n<!-- isolated source distribution v2 fixture -->\n"
HOST = "127.0.0.1"
BASE = "/api/assistant"


def command(args, home, *, display=True, timeout=10):
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    if not display:
        env.pop("DISPLAY", None)
    return subprocess.run([str(item) for item in args], cwd=home, env=env,
                          capture_output=True, timeout=timeout, text=True, encoding="utf-8")


def query(port, path, data=None):
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    with closing(HTTPConnection(HOST, port, timeout=5)) as client:
        client.request("GET" if data is None else "POST", path,
                       None if data is None else json.dumps(data, ensure_ascii=False).encode("utf-8"), headers)
        result = client.getresponse()
        status, body = result.status, result.read()
        if status != 200:
            raise AssertionError(f"unexpected response {status}")
        return body if not path.startswith(BASE) else json.loads(body)


def confirm_own_loopback_connection(foreign):
    # Only the fixture's positive self-connection gets a bounded wait.
    # connect() may finish before the listener's accept queue is readable.
    deadline = monotonic() + 2
    with socket.create_connection((HOST, foreign.getsockname()[1]), timeout=2) as witness:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("positive loopback witness exhausted its two-second budget")
        foreign.settimeout(remaining)
        peer, address = foreign.accept()
        with peer:
            if address != witness.getsockname():
                raise AssertionError("accepted peer was not the fixture's own connection")


class ForeignListenerFixtureTests(unittest.TestCase):
    def test_positive_probe_waits_with_remaining_budget_and_checks_peer(self):
        # Script a listener that cannot accept immediately after connect;
        # the same old nonblocking accept would raise BlockingIOError.
        for address in ((HOST, 31245), (HOST, 31246)):
            with self.subTest(address=address):
                foreign = MagicMock(spec=socket.socket)
                foreign.getsockname.return_value = (HOST, 31244)
                peer = MagicMock(spec=socket.socket)
                peer_address = (HOST, 31245)
                delay = []

                def accept():
                    if delay != [1.5]:
                        raise BlockingIOError("fixture queue not ready for nonblocking accept")
                    return peer, address

                foreign.settimeout.side_effect = delay.append
                foreign.accept.side_effect = accept
                with patch.object(socket, "create_connection") as connect, patch(
                        __name__ + ".monotonic", side_effect=(10.0, 10.5)):
                    connect.return_value.__enter__.return_value.getsockname.return_value = peer_address
                    if address == peer_address:
                        confirm_own_loopback_connection(foreign)
                    else:
                        with self.assertRaisesRegex(AssertionError, "not the fixture's own connection"):
                            confirm_own_loopback_connection(foreign)
                    connect.assert_called_once_with((HOST, 31244), timeout=2)
                    foreign.accept.assert_called_once_with()
                    foreign.settimeout.assert_called_once_with(1.5)
                    peer.__exit__.assert_called_once()

    def test_positive_probe_does_not_renew_exhausted_budget(self):
        foreign = MagicMock(spec=socket.socket)
        foreign.getsockname.return_value = (HOST, 31244)
        with patch.object(socket, "create_connection") as connect, patch(
                __name__ + ".monotonic", side_effect=(10.0, 12.0)):
            with self.assertRaisesRegex(TimeoutError, "two-second budget"):
                confirm_own_loopback_connection(foreign)
            connect.assert_called_once_with((HOST, 31244), timeout=2)
            foreign.settimeout.assert_not_called()
            foreign.accept.assert_not_called()


@unittest.skipUnless(sys.platform in ("linux", "darwin"), "Unix distribution")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory(prefix="dot-unix-dist-"))
        self.work = Path(folder).resolve()
        self.home = self.work / "owner-home"
        self.home.mkdir(mode=0o700)
        self.program = self.home / PROGRAM
        self.entry = self.program / "dottttt"
        self.data = self.home / "original profiles" / "personaldot"
        self.data.mkdir(mode=0o700, parents=True)
        self.db = self.data / "selected.sqlite"

    def release_source(self, name, *, altered=False):
        source = self.work / name
        (source / "unix").mkdir(parents=True, mode=0o700)
        for resource in FILES:
            shutil.copyfile(ROOT / resource, source / resource)
        shutil.copyfile(INSTALL, source / "unix" / "install.py")
        if altered:
            file = source / "assistant_web.html"
            file.write_bytes(file.read_bytes() + CHANGE)
        return source

    def source(self, action, *options, root=ROOT, home=None):
        return command((sys.executable, "-IB", root / "unix" / "install.py", action, *options), home or self.home)

    def managed(self, *args, display=True):
        return command((self.entry, *args), self.home, display=display)

    def check(self, completed, code=0, detail=None):
        self.assertEqual(completed.returncode, code, completed.stdout + completed.stderr)
        if detail is not None:
            self.assertIn(detail, completed.stdout + completed.stderr)

    def doc(self):
        return json.loads((self.program / STATE).read_bytes())

    def installed_version(self):
        return self.program / ("v-" + self.doc()["active"])

    def dist_tree(self):
        return {str(p.relative_to(self.program)): sha256(p.read_bytes()).hexdigest()
                for p in self.program.rglob("*") if p.is_file() and not p.is_symlink()}

    @contextmanager
    def app(self, profile, *, port=0, options=()):
        argv = [str(self.entry), "run", "--db", str(profile), "--port", str(port), *options]
        env = {**os.environ, "HOME": str(self.home)}
        proc = subprocess.Popen(argv, cwd=self.home, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = monotonic() + 12
            captured = bytearray()
            while (left := deadline - monotonic()) > 0:
                if not select.select([proc.stdout], [], [], left)[0]:
                    break
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                captured.extend(chunk)
                if b"Local Desktop: ready (" in captured:
                    break
            match = re.search(rb"^Local Assistant: http://127\.0\.0\.1:(\d+)/  \[offline\]$", captured, re.M)
            window = b"aqua" if sys.platform == "darwin" else b"x11"
            if not match or b"Local Desktop: ready (" + window not in captured:
                error = proc.stderr.read() if proc.poll() is not None else b""
                self.fail(f"installed native launch failed: {bytes(captured)!r}; {error!r}")
            try:
                yield int(match[1])
            finally:
                proc.send_signal(signal.SIGINT)  # Only our own explicitly started foreground process.
                out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 130, f"{out!r} {err!r}")
                self.assertEqual(err, b"")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)

    @unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and
                         all(os.getenv(k) for k in ("DOT_TEST_PARENT_NETNS", "DOT_TEST_PARENT_MNTNS")),
                         "private X11 Linux acceptance namespace required")
    def test_installed_missing_primary_does_not_show_a_new_empty_workspace(self):
        for kind in ("net", "mnt"):
            self.assertNotEqual(os.readlink("/proc/self/ns/" + kind),
                                os.environ["DOT_TEST_PARENT_" + kind.upper() + "NS"])
        self.check(self.source("install"))
        with self.app(self.db) as port:
            thread = query(port, BASE + "/threads", {"title": "Retained conversation"})
            route = BASE + "/threads/" + thread["id"]
            messages = query(port, route, {"text": "Synthetic retained note"})["messages"]
        # Model an incomplete workspace using only our own closed fixture.
        # Preserve the main intact and leave the real lock file as it was.
        original = self.home / "retained-original.sqlite"
        self.db.rename(original)
        lock = Path(str(self.db) + ".service-lock")
        self.assertEqual(set(self.data.iterdir()), {lock})
        original_hash = sha256(original.read_bytes()).hexdigest()
        retained = lock.stat(), lock.read_bytes()
        denied = self.managed("run", "--db", self.db, "--port", "0")
        self.check(denied, code=1, detail="未新建数据库")
        self.assertNotIn("Local Assistant:", denied.stdout)
        self.assertEqual(set(self.data.iterdir()), {lock})
        self.assertEqual((lock.stat().st_ino, lock.stat().st_mtime_ns, lock.read_bytes()),
                         (retained[0].st_ino, retained[0].st_mtime_ns, retained[1]))
        self.assertEqual(sha256(original.read_bytes()).hexdigest(), original_hash)
        # An interrupted copy can also leave a regular but empty file at the
        # old path. SQLite normally accepts that file as a brand-new DB.
        self.db.touch(mode=0o600, exist_ok=False)
        empty = self.db.stat()
        denied = self.managed("run", "--db", self.db, "--port", "0")
        self.check(denied, code=1, detail="未初始化或改写")
        self.assertNotIn("Local Assistant:", denied.stdout)
        self.assertEqual(set(self.data.iterdir()), {self.db, lock})
        after = self.db.stat()
        self.assertEqual((after.st_dev, after.st_ino, after.st_mtime_ns, after.st_size),
                         (empty.st_dev, empty.st_ino, empty.st_mtime_ns, 0))
        self.assertEqual((lock.stat().st_ino, lock.stat().st_mtime_ns, lock.read_bytes()),
                         (retained[0].st_ino, retained[0].st_mtime_ns, retained[1]))
        self.assertEqual(sha256(original.read_bytes()).hexdigest(), original_hash)
        # Restore only our synthetic intact main, like an operator selecting a
        # known complete backup; the failed launches have not changed the lock.
        self.db.unlink()
        original.rename(self.db)
        with self.app(self.db) as port:
            self.assertEqual([row["id"] for row in query(port, BASE)["threads"]], [thread["id"]])
            self.assertEqual(query(port, route)["messages"], messages)

    @unittest.skipUnless(sys.platform == "linux", "Linux recovery entry")
    def test_recovery_flags_tampered_install_and_display_failure_stay_closed(self):
        self.check(self.source("install"))
        args = ("recover-chat", "--backup", str(self.data / "assistant.sqlite"),
                "--new-workspace", str(self.home / "recovered-weekend"))
        self.check(self.managed(*args, "--backup", "/other"), code=2, detail="各自")
        self.check(self.managed(*args[:4], str(self.program / "recovered-test")), code=1, detail="程序目录之外")
        self.check(self.managed(*args, display=False), code=2, detail="未读取备份")
        tool = self.installed_version() / "linux_recover_chat.py"
        tool.write_bytes(tool.read_bytes() + b"# unverified bytes")
        self.check(self.managed(*args, display=False), code=1, detail="校验失败")
        self.assertEqual(list(self.data.iterdir()), [])
        self.assertFalse((self.home / "recovered-weekend").exists())

    @unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and
                         all(os.getenv(k) for k in ("DOT_TEST_PARENT_NETNS", "DOT_TEST_PARENT_MNTNS")),
                         "private X11 Linux acceptance namespace required")
    def test_installed_readonly_cold_backup_refusal_keeps_it_recoverable(self):
        # A real ordinary non-root account, not permissive root mode checks.
        # The selected source is only our own consistent synthetic cold copy.
        if os.geteuid() == 0:
            self.skipTest("requires ordinary Linux UID without root privileges")
        for kind in ("net", "mnt"):
            self.assertNotEqual(os.readlink("/proc/self/ns/" + kind),
                                os.environ["DOT_TEST_PARENT_" + kind.upper() + "NS"])
        self.check(self.source("install"))
        with self.app(self.db) as port:
            self.assertFalse(query(port, BASE)["model_enabled"])
            thread = query(port, BASE + "/threads", {"title": "Synthetic retained chat"})
            route = BASE + "/threads/" + thread["id"]
            expected = query(port, route, {"text": "Synthetic prior note"})["messages"]
        cold = self.home / "cold-single-file"
        cold.mkdir(mode=0o700)
        source = cold / "assistant.sqlite"
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as existing, \
                closing(sqlite3.connect(source)) as copy:
            existing.backup(copy)
        source.chmod(0o400)
        before = source.read_bytes(), source.stat().st_mode
        with self.assertRaises(PermissionError):
            os.close(os.open(source, os.O_RDWR))
        target = self.home / "recovered-readonly"
        script = r"""
import sys
from pathlib import Path
base, source, target, ident, action = sys.argv[1:]
sys.path.insert(0,base)
import linux_recover_chat as flow
assert Path(flow.__file__).resolve().parent == Path(base).resolve()
plan=flow.inspect(Path(source),Path(target))
assert [row.id for row in plan.rows]==[ident]
if action=='copy':
    assert flow.recover(plan,ident,confirmed=True)
"""
        def selected(action):
            return command((sys.executable, "-IBS", "-c", script, self.installed_version(),
                            source, target, thread["id"], action), self.home)
        self.check(selected("inspect"))
        # Use the actual installed normal entry, not a mocked Workbench or a
        # direct path helper. Failed launch must not pollute this backup.
        refused=self.managed("run", "--db", source, "--port", "0")
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertEqual((source.read_bytes(), source.stat().st_mode), before)
        self.assertEqual(list(cold.iterdir()), [source],
                         "refused ordinary launch created a sidecar in the cold backup")
        self.assertIn("读取和写入", refused.stderr)
        self.assertNotIn("Local Assistant:", refused.stdout)
        self.check(selected("copy"))
        with self.app(target / "assistant.sqlite") as port:
            self.assertEqual([row["id"] for row in query(port, BASE)["threads"]], [thread["id"]])
            self.assertEqual(query(port, route)["messages"], expected)
            query(port, route, {"text": "Continue only recovered copy"})
        self.assertEqual((source.read_bytes(), source.stat().st_mode), before)
        self.assertEqual(list(cold.iterdir()), [source])

    @unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and
                         all(os.getenv(k) for k in ("DOT_TEST_PARENT_NETNS", "DOT_TEST_PARENT_MNTNS")),
                         "private X11 Linux acceptance namespace required")
    def test_installed_recovery_two_consents_and_readback(self):
        self._exercise_recovery_entry(frozen_inputs=False)

    @unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and
                         all(os.getenv(k) for k in ("DOT_TEST_PARENT_NETNS", "DOT_TEST_PARENT_MNTNS")),
                         "private X11 Linux acceptance namespace required")
    def test_staged_linux_bundle_inputs_two_consents_and_readback(self):
        # Verifies staged runtime source bytes offline; not a native ELF run.
        self._exercise_recovery_entry(frozen_inputs=True)

    def test_installed_recovery_existing_destination_keeps_existing_workspace(self):
        self._exercise_recovery_entry(frozen_inputs=False, scenario="collision")

    def test_installed_recovery_unknown_schema_not_a_partial_write(self):
        self._exercise_recovery_entry(frozen_inputs=False, scenario="invalid")

    def test_installed_recovery_empty_catalog_has_a_terminal_result(self):
        self._exercise_recovery_entry(frozen_inputs=False, scenario="empty")

    def test_installed_recovery_destination_appears_after_catalog_review(self):
        self._exercise_recovery_entry(frozen_inputs=False, scenario="late_collision")

    def _exercise_recovery_entry(self, *, frozen_inputs, scenario=None):
        if not (sys.platform == "linux" and os.getenv("DISPLAY") and all(
                os.getenv(k) for k in ("DOT_TEST_PARENT_NETNS", "DOT_TEST_PARENT_MNTNS"))):
            self.skipTest("private X11 Linux acceptance namespace required")
        # Observe only our exact child PID in a fresh, private X server; never
        # enumerate a user's desktop or install a product-side testing hook.
        import tkinter as tk
        from time import sleep
        from test_windows_ordinary_backup_chat_projection import _FIRST, _SECOND, _MSGS, _fixture, _TITLE, _EARLY
        for kind in ("net", "mnt"):
            self.assertNotEqual(os.readlink("/proc/self/ns/" + kind),
                                os.environ["DOT_TEST_PARENT_" + kind.upper() + "NS"])
        self.check(self.source("install"))
        original = self.data / "assistant.sqlite"
        def crowded(db):
            db.executemany("INSERT INTO assistant_threads VALUES(?,?,?)",
                           ((f"{i:032x}", _TITLE, _EARLY) for i in range(1, 33)))
        def empty(db):
            for table in ("assistant_turn_operations", "assistant_messages", "assistant_threads"):
                db.execute("DELETE FROM " + table)
        prepare = None if frozen_inputs or scenario else crowded
        if scenario == "empty":
            prepare = empty
        elif scenario == "invalid":
            prepare = lambda db: db.execute("CREATE TABLE unknown_revision(v TEXT)")
        original.write_bytes(_fixture(prepare))
        original.chmod(0o600)
        before = original.read_bytes()
        target = self.home / "recovered-shift"
        if scenario == "collision":
            target.mkdir(mode=0o700)
            (target / "original-note").write_bytes(b"unchanged")
        listing = set(target.parent.iterdir())
        args = ("recover-chat", "--backup", str(original), "--new-workspace", str(target))
        if frozen_inputs:
            from unix import build_frozen
            staged = self.work / "reviewed-linux-inputs"
            staged.mkdir(mode=0o700)
            inputs, _, _, _ = build_frozen.take_sources(ROOT, target="linux")
            for name, data in inputs.items():
                (staged / name).write_bytes(data)
            # Simulate only the isolated import search path, not a frozen binary.
            command = (sys.executable, "-IBS", "-c",
                       "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));"
                       "runpy.run_module('unix_frozen_linux_entry',run_name='__main__',alter_sys=True)",
                       str(staged), *args)
        else:
            command = (str(self.entry), *args)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        # Untrusted working directory/PYTHONPATH must not shadow installed code.
        decoy = self.home / "linux_recover_chat.py"
        decoy.write_text("raise AssertionError('untrusted current directory')")
        env = {**os.environ, "PATH": "/usr/bin:/bin", "HOME": str(self.home), "PYTHONPATH": str(self.home)}
        proc = subprocess.Popen(command, cwd=self.home, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def cleanup():
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)
        self.addCleanup(cleanup)
        def until(fn):
            start = monotonic()
            while monotonic() < start + 8:
                root.update()
                result = fn()
                if result:
                    return result
                if proc.poll() is not None:
                    self.fail(f"early recovery exit: {proc.communicate(timeout=1)!r}")
                sleep(.03)
            self.fail("timed out waiting for our installed child's UI")
        def name_of_child():
            for name in root.tk.splitlist(root.tk.call("winfo", "interps")):
                if str(name) == str(root.tk.call("tk", "appname")):
                    continue
                try:
                    if int(root.tk.call("send", name, "pid")) == proc.pid:
                        return name
                except tk.TclError:
                    continue
            return None
        name = until(name_of_child)
        def call(*parts):
            return root.tk.call("send", name, *parts)
        # Button paths are standard Tcl/Tk widgets, not mocked message boxes.
        def wait_for(widget):
            until(lambda: int(call("winfo", "exists", widget)))
        def click(widget):
            wait_for(widget)
            call("after", "idle", (widget, "invoke"))
        dialog = ".__tk__messagebox"
        wait_for(dialog + ".ok")
        self.assertEqual(call("wm", "title", dialog), "查看备份的会话目录？")
        self.assertEqual(target.exists(), scenario == "collision")
        if not frozen_inputs and not scenario:  # the user-directory installer holds its own installation lease
            self.check(self.managed("remove"), code=1, detail="正在使用")
        click(dialog + ".ok")
        if scenario in ("collision", "invalid", "empty"):
            # Wait for the *next* title, not the old OK button disappearing:
            # Tk reuses the same native message box pathname for both.
            def result_or_picker():
                # Read existence and title together in one child Tk callback.
                observed = str(call("if {[winfo exists .__tk__messagebox.ok]} "
                                    "{wm title .__tk__messagebox} elseif {[winfo exists .!frame.chats]} "
                                    "{list picker}"))
                return observed if observed and observed != "查看备份的会话目录？" else None
            observed = until(result_or_picker)
            title, contains, code = {
                "collision": ("目标已存在，未恢复", "尚未创建或覆盖任何工作区", 2),
                "invalid": ("没有进入恢复步骤", "只读核对未通过", 2),
                "empty": ("没有可取回的聊天", "没有会话", 0),
            }[scenario]
            self.assertEqual(observed, title)
            self.assertIn(contains, str(call(dialog + ".msg", "cget", "-text")))
            click(dialog + ".ok")
            out, err = proc.communicate(timeout=6)
            self.assertEqual((proc.returncode, out, err), (code, b"", b""))
            self.assertEqual(original.read_bytes(), before)
            self.assertEqual(list(original.parent.iterdir()), [original])
            self.assertEqual(set(target.parent.iterdir()), listing | {decoy})
            if scenario == "collision":
                self.assertEqual(list(target.iterdir()), [target / "original-note"])
                self.assertEqual((target / "original-note").read_bytes(), b"unchanged")
            return
        box, button = ".!frame.chats", ".!frame.!frame.confirm"
        wait_for(box)
        self.assertEqual(str(call(box, "curselection")), "")
        self.assertEqual(str(call(button, "cget", "-state")), "disabled")
        rows = root.tk.splitlist(call(box, "get", 0, "end"))
        detail = ".!frame.!frame2.selected_chat"
        wait_for(detail)
        self.assertEqual(str(call(detail, "cget", "-state")), "disabled")
        self.assertFalse(target.exists())
        # "exists" alone races Tk's first map: a programmatic selection can
        # change while its synthetic virtual event is dropped before display.
        # Click the visible row as a person would, and verify the actual
        # ID and enabled confirmation control before clicking that control.
        until(lambda: int(call("winfo", "viewable", box)) and int(call("winfo", "viewable", button)))
        def user_click(widget, x, y):
            for edge in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                call("event", "generate", widget, edge, "-x", x, "-y", y)
        def choose(i):
            call(box, "see", i)
            rect = until(lambda: root.tk.splitlist(call(box, "bbox", i)))
            x, y, w, h = map(int, rect)
            user_click(box, x + w//2, y + h//2)
            until(lambda: str(call(button, "cget", "-state")) == "normal"
                  and root.tk.splitlist(call(box, "curselection")) == (str(i),))
            text = str(call(detail, "get", "1.0", "end-1c"))
            self.assertIn("完整标题：", text)
            return text.splitlines()[-1]
        # Same titles can be legitimate. Click each row and use precisely the
        # full ID shown in the review pane (not a list prefix or opaque index).
        if not frozen_inputs and not scenario:
            for step in ("older", "newer", "older", "older"):
                self.assertEqual(len(rows), 16)
                # Select deliberately, then navigate rather than confirming.
                # A prior choice must not carry over even after returning.
                choose(0)
                previous = box.rsplit(".", 1)[0]
                nav = previous + ".pages." + step
                self.assertEqual(str(call(nav, "cget", "-state")), "normal")
                user_click(nav, int(call("winfo", "width", nav))//2,
                           int(call("winfo", "height", nav))//2)
                def mapped_page():
                    for child in root.tk.splitlist(call("winfo", "children", ".")):
                        prefix = str(child)
                        if (prefix != previous and int(call("winfo", "exists", prefix + ".chats")) and
                                int(call("winfo", "viewable", prefix + ".chats")) and
                                int(call("winfo", "viewable", prefix + ".!frame.confirm"))):
                            return prefix
                page = until(mapped_page)
                box, detail, button = page + ".chats", page + ".!frame2.selected_chat", page + ".!frame.confirm"
                self.assertEqual(str(call(box, "curselection")), "")
                self.assertEqual(str(call(button, "cget", "-state")), "disabled")
                self.assertFalse(target.exists())
                rows = root.tk.splitlist(call(box, "get", 0, "end"))
            self.assertEqual(len(rows), 3)
            self.assertEqual(str(call(page + ".pages.older", "cget", "-state")), "disabled")
        reviewed = [choose(i) for i in range(len(rows))]
        wanted_id = "完整会话编号：" + _SECOND
        self.assertEqual(reviewed.count(wanted_id), 1)
        self.assertIn("完整会话编号：" + _FIRST, reviewed)
        self.assertEqual(choose(reviewed.index(wanted_id)), wanted_id)
        self.assertFalse(target.exists())
        if scenario == "late_collision":
            # A different writer takes the leaf after review, before final confirmation.
            target.mkdir(mode=0o700)
            (target / "original-note").write_bytes(b"late arrival")
        user_click(button, int(call("winfo", "width", button))//2,
                   int(call("winfo", "height", button))//2)
        wait_for(dialog + ".ok")
        if scenario == "late_collision":
            self.assertEqual(call("wm", "title", dialog), "未确认恢复成功")
            self.assertIn("可能的暂存目录", str(call(dialog + ".msg", "cget", "-text")))
            click(dialog + ".ok")
            out, err = proc.communicate(timeout=6)
            self.assertEqual((proc.returncode, out, err), (2, b"", b""))
            self.assertEqual(original.read_bytes(), before)
            self.assertEqual(set(target.parent.iterdir()), listing | {target, decoy})
            self.assertEqual(list(target.iterdir()), [target / "original-note"])
            self.assertEqual((target / "original-note").read_bytes(), b"late arrival")
            return
        self.assertEqual(call("wm", "title", dialog), "已取回一段聊天")
        click(dialog + ".ok")
        out, err = proc.communicate(timeout=6)
        self.assertEqual((proc.returncode, out, err), (0, b"", b""))
        self.assertEqual(list(target.iterdir()), [target / "assistant.sqlite"])
        with self.app(target / "assistant.sqlite") as port:
            self.assertEqual([t["id"] for t in query(port, BASE)["threads"]], [_SECOND])
            chat = query(port, BASE + "/threads/" + _SECOND)
            self.assertEqual([m["id"] for m in chat["messages"]], [_MSGS[1]])
        self.assertEqual(original.read_bytes(), before)
        self.check(self.managed("status"))

    def test_installed_run_rejects_ambiguous_workspace_or_port_before_startup(self):
        self.check(self.source("install"))
        other = self.data / "another.sqlite"
        before = self.dist_tree()
        for args in (
            ("--db", self.db, "--db=" + str(other)),
            ("--db", other, "--db", self.db),
            ("--db", self.db, "--db", self.db),
            ("--db", self.db, "--port", "0", "--port=8752"),
            ("--db", self.db, "--port", "0", "--port", "0"),
        ):
            with self.subTest(args=args):
                result = self.managed("run", *args, display=False)
                self.check(result, code=2, detail="各自只能指定一次")
                self.assertNotIn(str(self.data), result.stderr)
                self.assertNotIn("Local Assistant:", result.stdout)
                self.assertEqual(list(self.data.iterdir()), [])
        self.assertEqual(self.dist_tree(), before)

    def test_verified_ordinary_run_ignores_ambient_python_user_site(self):
        # Discover the actual interpreter's standard per-user site, only under
        # the disposable HOME. A harmless .pth hook is a real Python startup
        # action, not a mocked import or a modification to the real profile.
        probe = command((sys.executable, "-BE", "-c",
                         "import site; print(site.getusersitepackages())"), self.home)
        self.check(probe)
        entry_python = shutil.which("python3")
        self.assertIsNotNone(entry_python)
        # The direct installed shebang still chooses python3 from the user's
        # PATH. Prepare the known disposable site for that interpreter too.
        direct = command((entry_python, "-BE", "-c",
                          "import site; print(site.getusersitepackages())"), self.home)
        self.check(direct)
        marker = self.home / "synthetic-site-hook-ran"
        for site in {Path(probe.stdout.strip()), Path(direct.stdout.strip())}:
            self.assertTrue(site.is_absolute() and site.is_relative_to(self.home))
            site.mkdir(parents=True, exist_ok=True)
            (site / "fixture.pth").write_text("import pathlib; pathlib.Path("
                                           + repr(str(marker)) + ").write_text('synthetic')\n",
                                           encoding="utf-8")
        # Positive control without isolation; a correctly configured venv may
        # already disable user sites. Never change it to manufacture a failure.
        for interpreter in {sys.executable, entry_python}:
            enabled = command((interpreter, "-BE", "-c",
                               "import site; print(site.ENABLE_USER_SITE)"), self.home)
            self.check(enabled)
            self.assertIn(enabled.stdout.strip(), ("True", "False"))
            self.assertEqual(marker.exists(), enabled.stdout.strip() == "True")
            if marker.exists():
                self.assertEqual(marker.read_text(), "synthetic")
                marker.unlink()

        source_manager = (sys.executable, "-IBS", INSTALL)
        self.check(command((*source_manager, "install"), self.home))
        before = self.dist_tree()
        self.assertFalse(marker.exists())
        db = self.data / "missing-directory" / "synthetic.sqlite"
        # The real installed launcher must reach its ordinary path validation
        # before Tk or SQLite; no display, product service or model is needed.
        result = command((*source_manager, "run", "--db", db, "--port", "0"),
                         self.home, display=False)
        self.check(result, code=1, detail="找不到数据目录")
        self.assertFalse(marker.exists(), "installed child ran ambient user site startup")
        self.assertFalse(db.parent.exists())
        self.check(self.managed("status"))
        self.assertFalse(marker.exists(), "new fixed entry ran the site hook before validation")
        self.check(self.managed("run", "--db", db, "--port", "0", display=False),
                   code=1, detail="找不到数据目录")
        self.assertFalse(marker.exists())
        self.assertFalse(db.parent.exists())
        self.assertEqual(self.dist_tree(), before)
        self.check(self.managed("remove"))
        self.assertFalse(marker.exists())

    def test_duplicate_source_pins_refused_before_install_or_code_switch(self):
        flag = "--expect-source-sha256"
        old = self.source("source-id").stdout.strip()
        self.db.write_bytes(b"synthetic unmodified data")
        for first in ("0" * 64, old):
            result = self.source("install", flag, first, flag + "=" + old)
            self.check(result, code=2, detail="只能指定一次")
            self.assertNotIn(old, result.stderr)
            self.assertFalse(self.program.exists())
        self.check(self.source("install", flag, old))
        before = self.dist_tree()
        updated = self.release_source("alternate snapshot", altered=True)
        new = self.source("source-id", root=updated).stdout.strip()
        self.assertNotEqual(old, new)
        for first, last in ((old, new), (new, old), (new, new)):
            result = self.source("update", flag, first, flag, last, root=updated)
            self.check(result, code=2, detail="只能指定一次")
            self.assertNotIn(first, result.stderr)
            self.assertEqual(self.dist_tree(), before)
        self.assertEqual(self.db.read_bytes(), b"synthetic unmodified data")

    def test_installed_chat_flags_reject_partial_duplicate_and_invalid_choices_before_launch(self):
        self.check(self.source("install"))
        name, port = ("--chat-model", "synthetic:2"), ("--chat-model-port", "11434")
        before = self.dist_tree()
        for options, message in (
            (name, "必须一起指定"), (port, "必须一起指定"),
            ((*name, *name, *port), "只能指定一次"), ((*name, *port, *port), "只能指定一次"),
            (("--chat-model", "https://example.invalid", *port), "模型服务显示的名称"),
            ((*name, "--chat-model-port", "http://127.0.0.1"), "端口应为"),
            ((*name, "--chat-model-port", "8765"), "不能与当前助理端口相同"),
        ):
            with self.subTest(options=options):
                self.check(self.managed("run", "--db", self.db, *options), code=2, detail=message)
                self.assertFalse(self.db.exists())
        self.check(self.managed("run", "--db", self.db, *name, "--chat-model-p", "1234"), code=2)
        self.assertEqual(self.dist_tree(), before)

    @unittest.skipUnless(sys.platform == "darwin" or (sys.platform == "linux" and os.getenv("DISPLAY")),
                         "installed owner chat needs a real display")
    def test_installed_chat_flags_alone_never_probe_or_authorize_model(self):
        self.check(self.source("install"))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as trap:
            trap.bind((HOST, 0))
            trap.listen(4)
            trap.setblocking(False)
            flags = ("--chat-model", "synthetic:2", "--chat-model-port", str(trap.getsockname()[1]))
            for options in (flags, ()):  # Pending prompt, then ordinary restart.
                with self.app(self.db, options=options) as port:
                    self.assertFalse(query(port, BASE)["model_enabled"])
                    self.assertEqual(json.loads(query(port, "/api/config"))["mode"], "offline")
                    self.check(self.managed("remove"), code=1, detail="正常关闭")
                self.assertFalse(select.select([trap], [], [], 0)[0], "model port was contacted")
        self.assertFalse((self.data / "model-preferences").exists())
        before = self.db.read_bytes()
        self.check(self.managed("remove"))
        self.assertEqual(self.db.read_bytes(), before)

    @unittest.skipUnless(sys.platform == "darwin" or (sys.platform == "linux" and os.getenv("DISPLAY")),
                         "installed owner chat needs a real display")
    def test_installed_runtime_native_confirmation_new_turn_and_restart(self):
        self.check(self.source("install"))
        # Run the real Tk controls and synthetic provider fixture separately
        # against the installed payload only. -I excludes checkout, user site
        # and PYTHONPATH. No test driver is part of the installed application.
        driver = (
            "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
            "sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        result = command((sys.executable, "-IB", "-c", driver, self.installed_version(),
                          ROOT / "test_unix_chat_model.py", "-v",
                          "UnixChatModelNativeTest.test_real_owner_approval_native_send_only_and_offline_queue_and_web",
                          "UnixChatModelNativeTest.test_fresh_owned_profile_decline_close_and_no_decision_stay_offline"),
                         self.home, timeout=60)
        self.check(result, detail="Ran 2 tests")
        self.assertNotIn("skipped", result.stderr)
        self.check(self.managed("remove"))

    def test_source_id_covers_installer_and_only_required_payload_without_installing(self):
        copy = self.release_source("reviewed copy")
        reference = self.source("source-id")
        self.check(reference)
        self.assertRegex(reference.stdout, r"^[a-f0-9]{64}\n\Z")
        (copy / "unrelated.sqlite").write_bytes(b"not part of program")
        self.assertEqual(self.source("source-id", root=copy).stdout, reference.stdout)
        installer = copy / "unix" / "install.py"
        installer.write_bytes(installer.read_bytes() + b"\n# synthetic change\n")
        changed = self.source("source-id", root=copy)
        self.check(changed)
        self.assertNotEqual(changed.stdout, reference.stdout)
        for expected in ("", "f" * 63, reference.stdout.strip().upper(), reference.stdout.strip()):
            with self.subTest(expected=expected):
                self.check(self.source("install", "--expect-source-sha256", expected, root=copy),
                           code=1, detail="源码摘要")
                self.assertFalse(self.program.exists())
        self.assertFalse(self.db.exists())

    def test_pinned_update_rejects_changed_asset_without_writes_and_permits_rollback(self):
        self.db.write_bytes(b"existing synthetic profile")
        option = "--expect-source-sha256"
        original = self.source("source-id").stdout.strip()
        self.check(self.source("install", option, original))
        old = self.doc()["active"]
        updated = self.release_source("edited source", altered=True)
        new = self.source("source-id", root=updated).stdout.strip()
        self.assertNotEqual(original, new)
        before = self.dist_tree()
        self.check(self.source("update", option, original, root=updated), code=1, detail="源码摘要")
        self.assertEqual(self.dist_tree(), before)
        self.check(self.source("update", option, new, root=updated))
        self.assertNotEqual(old, self.doc()["active"])
        self.assertEqual(self.doc()["previous"], old)
        self.check(self.managed("rollback"))
        self.assertEqual(old, self.doc()["active"])
        self.check(self.managed("status"), detail=old)
        self.assertEqual(self.db.read_bytes(), b"existing synthetic profile")

    def test_installed_status_distinguishes_verified_payload_from_retained_entry(self):
        flag = "--expect-source-sha256"
        self.db.write_bytes(b"synthetic data never opened by status")
        old_source = self.source("source-id").stdout.strip()
        self.check(self.source("install", flag, old_source))
        self.check(self.managed("status", flag, old_source), detail="源码摘要一致")
        old_state = self.doc()
        old_entry = self.entry.read_bytes()
        update = self.release_source("updated entry and runtime", altered=True)
        manager = update / "unix" / "install.py"
        manager.write_bytes(manager.read_bytes() + b"\n# isolated manager version change\n")
        new_source = self.source("source-id", root=update).stdout.strip()
        self.assertNotEqual(old_source, new_source)
        self.check(self.source("update", flag, new_source, root=update),
                   detail="固定入口仍为原版")
        self.assertEqual(self.entry.read_bytes(), old_entry)
        state = self.doc()
        self.assertNotEqual(old_state["active"], state["active"])
        # Derive the identity independently from the actual installed manager
        # and the actual active manifest, not the fixture's claimed new digest.
        real = sha256(json.dumps({
            "schema": 1, "manager": sha256(self.entry.read_bytes()).hexdigest(),
            "payload": sha256((self.installed_version() / "payload.json").read_bytes()).hexdigest(),
        }, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n").hexdigest()
        self.assertNotEqual(real, new_source)
        before = self.dist_tree()
        self.check(self.managed("status", flag, new_source), code=1, detail="安装身份与指定源码摘要不同")
        observed = self.source("status", flag, real, root=update)
        self.check(observed, detail=f"安装身份（固定入口及当前运行文件）：{real}")
        self.assertIn("源码摘要一致", observed.stdout)
        for invalid in ((flag, old_source, flag, real), (flag, "not-a-digest")):
            self.check(self.managed("status", *invalid), code=2)
        self.assertEqual(self.dist_tree(), before)
        self.assertEqual(self.db.read_bytes(), b"synthetic data never opened by status")
        # The digest comparison isn't only against state metadata; corrupt a
        # byte under the active manifest and verify the receipt disappears.
        active = self.installed_version() / "assistant_web.html"
        active.write_bytes(active.read_bytes() + b"\n<!-- changed after installation -->")
        before = self.dist_tree()
        result = self.managed("status", flag, real)
        self.check(result, code=1, detail="校验失败")
        self.assertNotIn("安装身份", result.stdout)
        self.assertNotIn("源码摘要一致", result.stdout)
        self.assertEqual(self.dist_tree(), before)
        self.assertEqual(self.db.read_bytes(), b"synthetic data never opened by status")

    def test_installed_status_never_advertises_unverified_rollback(self):
        self.db.write_bytes(b"synthetic original bytes")
        self.check(self.source("install"))
        old = self.doc()["active"]
        self.check(self.managed("status"), detail="可回退代码版号：无")
        source = self.release_source("different payload", altered=True)
        self.check(self.source("update", root=source))
        self.check(self.managed("status"), detail=f"可回退代码版号：{old}")
        previous = self.program / ("v-" + old)
        candidate = previous / "web.html"
        data = candidate.read_bytes()
        candidate.write_bytes(data + b"\n<!-- damaged prior candidate -->\n")
        before = self.dist_tree()
        result = self.managed("status")
        self.check(result, detail=f"登记的上一版：{old}（校验未通过；不能回退）")
        self.assertIn("可回退代码版号：无", result.stdout)
        self.assertNotIn(f"可回退代码版号：{old}", result.stdout)
        self.check(self.managed("rollback"), code=1, detail="校验失败")
        self.assertEqual(self.dist_tree(), before)
        self.assertEqual(self.db.read_bytes(), b"synthetic original bytes")
        # Missing or wrong-shaped previous files also cannot be advertised.
        candidate.unlink()
        self.check(self.managed("status"), detail="不能回退")
        candidate.symlink_to(self.db)
        self.check(self.managed("status"), detail="不能回退")
        self.assertTrue(candidate.is_symlink())
        self.assertEqual(self.db.read_bytes(), b"synthetic original bytes")

    def test_packaged_runtime_is_explicit_and_matches_product_dependencies(self):
        local = {path.stem for path in ROOT.glob("*.py")}
        actual = {Path(name).stem for name in FILES if name.endswith(".py")}
        waiting, implied = ["unix_launcher", *(["linux_recover_chat"] if sys.platform == "linux" else [])], set()
        while waiting:
            module = waiting.pop()
            if module not in implied:
                implied.add(module)
                for node in ast.walk(ast.parse((ROOT / (module + ".py")).read_bytes())):
                    if isinstance(node, ast.ImportFrom) and node.module in local:
                        waiting.append(node.module)
                    elif isinstance(node, ast.Import):
                        waiting += [name.name for name in node.names if name.name in local]
        self.assertEqual(actual, implied, "review the exact positive allowlist after adding a runtime dependency")
        self.check(self.source("install"))
        installed = self.installed_version()
        self.assertEqual(sorted(item.name for item in installed.iterdir()), sorted((*FILES, "payload.json")))
        self.assertFalse(self.db.exists())
        self.assertFalse((self.home / ".local").exists())
        self.assertEqual(self.entry.stat().st_mode & 0o777, 0o700)

    @unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and
                         all(os.getenv(k) for k in ("DOT_TEST_PARENT_NETNS","DOT_TEST_PARENT_MNTNS")),
                         "private Linux native display and isolated loopback required")
    def test_no_argument_installed_source_mounts_only_current_text_entry_and_retires(self):
        # Only source-distribution bytes are importable (not the checkout).
        # Drive the real first-workspace prompt and inspect the new ordinary
        # window without configuring or contacting any provider.
        for ns in ("net","mnt"):
            self.assertNotEqual(os.readlink("/proc/self/ns/"+ns),os.environ["DOT_TEST_PARENT_"+ns.upper()+"NS"])
        self.check(self.source("install"))
        self.assertLessEqual(len(FILES),113)
        version=self.installed_version()
        script=r"""
import sys,tkinter as tk
from pathlib import Path
from unittest.mock import patch
base=Path(sys.argv.pop(1)).resolve(); sys.path.insert(0,str(base))
import unix_frozen_entry as package, unix_launcher, ordinary_native_text_owner as own
from assistant_store import AssistantStore
import ordinary_native_text_entry as view, ordinary_history_archive as archive, ordinary_history_snapshot as snapshot
assert all(Path(mod.__file__).resolve().parent==base for mod in (package,unix_launcher,own,view,archive,snapshot))
assert sys.argv==['-c']
errors=[]; marks=[]; old_loop=tk.Tk.mainloop; old_window=unix_launcher._window
old_close=own.NativeTextOwner.close; old_pin_close=own.NativeWorkspacePin.close
old_store_close=AssistantStore.close
def gui_loop(root,*args):
    if root.title().startswith('创建本地工作区'):
        def approve():
            def walk(w):
                for c in w.winfo_children():
                    yield c;yield from walk(c)
            buttons=[c for c in walk(root) if c.winfo_class()=='TButton' and c.cget('text')=='创建并打开']
            if len(buttons)==1:
                marks.append('first workspace');buttons[0].invoke()
            else:
                errors.append('missing workspace prompt');root.quit()
        root.after(40,approve)
    return old_loop(root,*args)
def snapshot(root,port,**kw):
    app=old_window(root,port,**kw)
    def inspect():
        # The scheduled timer can expire before any native Map event or
        # the first real overview callback (root is still being launched).
        # Wait for those independent prerequisites, not for the assertion's
        # actual child button/label. The enclosing process timeout is unchanged.
        if not root.winfo_viewable() or 'snapshot' in app.active:
            root.after(15,inspect)
            return
        root.update_idletasks()
        try:
            assert app.snapshot and app._intro_snapshot_ok
            entry=app._native_text_entry
            assert entry is app._ordinary_native_text and entry.app is app
            assert type(entry) is view.NativeTextEntry and type(entry.owner) is own.NativeTextOwner
            assert entry.button.winfo_viewable() and entry.button.cget('text')=='本机模型目标…'
            assert entry.dialog is None and not hasattr(app,'_owned_window_identity')
            # On a stock first launch these must coexist on the *visible* menubar:
            # merely constructing a codec or creating a subsequently replaced menu isn't usable.
            bar=root.nametowidget(str(root.cget('menu')))
            cascades=[(str(bar.entrycget(i,'label')),root.nametowidget(str(bar.entrycget(i,'menu'))))
                      for i in range((bar.index('end') or 0)+1) if bar.type(i)=='cascade']
            for section, required in (('聊天存档',('导出当前聊天记录…','打开聊天存档（只读）…')),
                                      ('本机服务',('本机模型设置…',))):
                matches=[menu for label,menu in cascades if label==section]
                assert len(matches)==1,(section,[label for label,_ in cascades])
                menu=matches[0]
                labels=[str(menu.entrycget(i,'label')) for i in range((menu.index('end') or 0)+1)
                        if menu.type(i)=='command']
                assert all(labels.count(label)==1 for label in required),(section,labels)
            entry.button.invoke()
            assert entry.dialog.title()=='本机模型目标' and entry.offer is None
            assert (entry.model_var.get(), entry.port_var.get()) == ('','')
            root.tk.call(entry.dialog.protocol('WM_DELETE_WINDOW'))
            assert entry.dialog is None and entry.offer is None
            assert not (Path.home()/'.local/share/dottttt/native-text-endpoint').exists()
            store=kw['_text_service'].server.assistant.store
            assert entry.owner._store is store and store._ordinary_native_text_pin.current()
            assert not app.api.request('/api/assistant')['model_enabled']
            assert app.api.request('/api/config')['mode']=='offline'
            marks.append('visible native entry')
        except BaseException as e:
            import traceback
            errors.append(traceback.format_exc())
        root.tk.call(root.protocol('WM_DELETE_WINDOW'))
    root.after(180,inspect)
    return app
def ownerclose(owner):
    marks.append('owner retired');return old_close(owner)
def pinclose(pin):
    marks.append('pin closed');return old_pin_close(pin)
def storeclose(store):
    marks.append('store closed');return old_store_close(store)
with patch.object(tk.Tk,'mainloop',gui_loop), patch.object(unix_launcher,'_window',snapshot), \
     patch.object(own.NativeTextOwner,'close',ownerclose),patch.object(own.NativeWorkspacePin,'close',pinclose), \
     patch.object(AssistantStore,'close',storeclose):
    code=package.main([])
assert code==0 and not errors, (code,errors)
assert 'first workspace' in marks and 'visible native entry' in marks,marks
assert marks.index('owner retired') < marks.index('store closed') < marks.index('pin closed'),marks
assert not (Path.home()/'.local/share/dottttt/model-preferences').exists()
print('installed-no-argument-native-text-offline')
"""
        run=command((sys.executable,"-IBS","-c",script,version),self.home,timeout=24)
        self.check(run,detail="installed-no-argument-native-text-offline")

    @unittest.skipUnless(sys.platform == "linux", "ordinary Linux recovery distribution")
    def test_installed_recovery_keeps_live_v3_separate_from_inert_candidate(self):
        # Verify through an isolated installed import path, not a checkout
        # import. A staged experiment is not permission to change the old reader.
        self.check(self.source("install"))
        release = self.installed_version()
        from unix import build_frozen
        candidates = ("linux_inert_chat_recovery", "inert_history_store")
        for platform in ("linux", "darwin"):
            files, _, hidden, _ = build_frozen.take_sources(ROOT, target=platform)
            for candidate in candidates:
                self.assertNotIn(candidate + ".py", files)
                self.assertNotIn(candidate, hidden)
        script = r"""
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
import os,sqlite3,sys,uuid
base=Path(sys.argv.pop(1)).resolve(); sys.path.insert(0,str(base)); os.umask(0o077)
assert all(find_spec(n) is None for n in ("linux_inert_chat_recovery","inert_history_store"))
import linux_recover_chat as flow
from server import Workbench, AssistantStore, MarkdownActions
from windows_ordinary_backup import _schema
from windows_ordinary_backup_schema import V3
assert Path(flow.__file__).resolve().parent==base
home=Path.home(); live=home/"live.sqlite"; cold=home/"cold"; cold.mkdir(mode=0o700)
src=cold/"assistant.sqlite"; target=home/"recovered-example"
with closing(Workbench(live, _defer_worker=True)) as wb, closing(AssistantStore(live)) as st, closing(MarkdownActions(live)):
    assert _schema(wb.db)==V3
    assert all(name!="assistant_inert_history_v1" for _,name,_,_ in V3)
    thread=st.new_thread("same title")["id"]
    st.append(thread, "user", "ordinary synthetic row")
    with closing(sqlite3.connect(src)) as con: wb.db.backup(con)
    clean=flow.inspect(src,target)
    assert [r.id for r in clean.rows]==[thread]
    op=str(uuid.uuid4()); k=b"X"*32
    assert st.begin_native_model_turn(thread,op,"one-shot text",origin_binding=k)["created"]
    attempt=st.claim_native_model_turn(thread,op,origin_binding=k)["attempt_id"]
    st.complete_native_model_turn(thread,op,attempt,"synthetic answer",origin_binding=k)
    with closing(sqlite3.connect(src)) as con: wb.db.backup(con)
    raw=src.read_bytes()
    try: flow.inspect(src,target)
    except ValueError: pass
    else: raise AssertionError("legacy recovery accepted nonempty native origins")
    assert src.read_bytes()==raw and not target.exists()
print("installed-v3-inert-boundary")
"""
        run = command((sys.executable, "-IBS", "-c", script, release), self.home, timeout=20)
        self.check(run, detail="installed-v3-inert-boundary")

    def test_first_install_and_unchanged_install_writes_no_profile_or_unrelated_entry(self):
        self.db.write_bytes(b"synthetic existing bytes, not opened by installer")
        separate = self.home / ".bashrc"
        separate.write_bytes(b"unchanged")
        self.check(self.source("install"), detail="已安装")
        exact = self.dist_tree()
        self.check(self.source("install"), detail="相同程序版本")
        self.assertEqual(self.dist_tree(), exact)
        self.assertEqual(self.db.read_bytes(), b"synthetic existing bytes, not opened by installer")
        self.assertEqual(separate.read_bytes(), b"unchanged")
        self.assertEqual(sorted(item.name for item in self.home.iterdir()),
                         [".bashrc", PROGRAM, "original profiles"])

    def test_foreign_root_links_lock_and_extras_are_never_adopted_or_removed(self):
        foreign = self.work / "foreign"
        foreign.mkdir(mode=0o700)
        marker = foreign / "unaltered"
        marker.write_bytes(b"foreign")
        self.program.symlink_to(foreign, target_is_directory=True)
        for action in ("install", "update", "remove"):
            self.check(self.source(action), code=1)
        self.assertTrue(self.program.is_symlink())
        self.assertEqual(marker.read_bytes(), b"foreign")
        self.program.unlink()
        self.program.mkdir(mode=0o700)
        self.check(self.source("install"), code=1)
        self.assertEqual(list(self.program.iterdir()), [])
        self.program.rmdir()

        self.check(self.source("install"))
        lock = self.program / "use.lock"
        lock.unlink()
        lock.symlink_to(marker)
        self.check(self.managed("remove"), code=1)
        self.assertTrue(lock.is_symlink())
        self.assertEqual(marker.read_bytes(), b"foreign")
        # Make a fresh owned installation under a second synthetic HOME.
        quarantined = self.home / "quarantined-test-root"
        self.program.rename(quarantined)
        self.check(self.source("install"))
        for item in (self.program / "extra", self.installed_version() / "extra"):
            item.write_bytes(b"not owned by installer")
            before = self.dist_tree()
            self.check(self.managed("remove"), code=1)
            self.assertEqual(self.dist_tree(), before)
            item.unlink()
        self.check(self.managed("remove"))
        self.assertEqual(marker.read_bytes(), b"foreign")

    def test_payload_symlink_hardlink_and_untrusted_source_are_denied(self):
        source = self.release_source("fresh source")
        original = self.data / "external"
        original.write_bytes(b"not packaging data")
        unsafe = source / "web.html"
        unsafe.unlink()
        unsafe.symlink_to(original)
        self.check(self.source("install", root=source), code=1)
        self.assertFalse(self.program.exists())
        unsafe.unlink()
        os.link(original, unsafe)
        self.check(self.source("install", root=source), code=1)
        self.assertFalse(self.program.exists())
        unsafe.unlink()
        self.check(self.source("install"))
        installed = self.installed_version() / "web.html"
        installed.unlink()
        os.link(original, installed)
        self.check(self.managed("status"), code=1)
        self.check(self.managed("remove"), code=1)
        self.assertEqual(original.read_bytes(), b"not packaging data")
        self.assertTrue(installed.exists())

    def test_mutable_home_ancestor_refused_before_any_program_or_profile_write(self):
        outer = self.work / "unsafe-ancestor"
        inner = outer / "private-parent"
        unsafe_home = inner / "private-home"
        unsafe_home.mkdir(mode=0o700, parents=True)
        before = unsafe_home / "keep.sqlite"
        before.write_bytes(b"synthetic existing bytes")
        for access in (0o777, 0o770, 0o1777):
            with self.subTest(access=oct(access)):
                outer.chmod(access)
                self.check(self.source("install", home=unsafe_home), code=1, detail="HOME")
                self.assertEqual(list(unsafe_home.iterdir()), [before])
                self.assertEqual(before.read_bytes(), b"synthetic existing bytes")
        outer.chmod(0o700)

    def test_sticky_exception_is_for_root_owned_system_temp_ancestors_only(self):
        check = CONTRACT["check_home_component"]
        error = CONTRACT["InstallError"]
        check(Path("/tmp"), SimpleNamespace(st_uid=0, st_mode=0o1777), 1000, final=False)
        check(Path("/private/var/folders"), SimpleNamespace(st_uid=0, st_mode=0o1777), 1000, final=False)
        check(Path("/private/var/folders/owned"), SimpleNamespace(st_uid=1000, st_mode=0o700),
              1000, final=True)
        for path, uid, mode, final in (("/tmp", 0, 0o777, False), ("/tmp", 1000, 0o1777, False),
                                       ("/tmp", 0, 0o1777, True), ("/custom-sticky", 0, 0o1777, False),
                                       ("/tmp/third-party", 998, 0o755, False)):
            with self.subTest(path=path, uid=uid, mode=oct(mode), final=final):
                with self.assertRaisesRegex(error, "HOME"):
                    check(Path(path), SimpleNamespace(st_uid=uid, st_mode=mode), 1000, final=final)

    def test_launch_refuses_unsafe_ancestor_even_if_initial_install_was_safe(self):
        self.check(self.source("install"))
        before = self.dist_tree()
        old = self.work.stat().st_mode & 0o777
        try:
            self.work.chmod(0o770)
            self.check(self.managed("run", "--db", self.db, "--port", "0"), code=1, detail="HOME")
            self.check(self.source("status"), code=1, detail="HOME")
        finally:
            self.work.chmod(old)
        self.assertEqual(self.dist_tree(), before)
        self.assertFalse(self.db.exists())
        self.check(self.managed("status"))

    def test_interruption_after_first_publication_retains_verified_installed_code(self):
        package = CONTRACT["payload"](ROOT)
        new_file = CONTRACT["new_file"]
        observed = []

        def interrupt_after(root, name, content, *args, **kwargs):
            new_file(root, name, content, *args, **kwargs)
            if name == STATE:
                # Even an already executable entry cannot acquire shared use
                # before the writer leaves the initial publication lock.
                observed.append(self.managed("status"))
                raise KeyboardInterrupt

        with CONTRACT["directory"](self.home, owner=True) as home_fd:
            with patch.dict(CONTRACT["first_install"].__globals__, new_file=interrupt_after):
                with self.assertRaises(KeyboardInterrupt):
                    CONTRACT["first_install"](home_fd, package)
        self.assertEqual(len(observed), 1)
        self.check(observed[0], code=1, detail="正常关闭")
        self.check(self.managed("status"), detail=package[0])
        self.assertEqual(self.doc()["active"], package[0])
        self.assertFalse(self.db.exists())

    def test_unpublished_first_install_cleans_own_files_while_excludes_other_process(self):
        package = CONTRACT["payload"](ROOT)
        new_file, unmaterialize = CONTRACT["new_file"], CONTRACT["unmaterialize"]
        observed = []
        self.db.write_bytes(b"untouched synthetic preexisting profile")

        def fail_before(root, name, content, *args, **kwargs):
            if name == STATE:
                raise OSError("simulated initial publication failure")
            new_file(root, name, content, *args, **kwargs)

        def observe_delete(root, version, files):
            observed.append(self.managed("status"))
            unmaterialize(root, version, files)

        with CONTRACT["directory"](self.home, owner=True) as home_fd:
            with patch.dict(CONTRACT["first_install"].__globals__, new_file=fail_before,
                            unmaterialize=observe_delete):
                with self.assertRaisesRegex(OSError, "initial publication failure"):
                    CONTRACT["first_install"](home_fd, package)
        self.assertEqual(len(observed), 1)
        self.check(observed[0], code=1, detail="正常关闭")
        self.assertFalse(self.program.exists(), "unpublished files must not leave an orphan")
        self.assertEqual(self.db.read_bytes(), b"untouched synthetic preexisting profile")
        self.check(self.source("install"))

    def test_first_install_cleanup_does_not_take_over_replaced_directory_identity(self):
        package = CONTRACT["payload"](ROOT)
        new_file = CONTRACT["new_file"]
        parked = self.home / "preserved moved reservation"
        external = self.program / "untouched-other-file"

        def substitute_before_publish(root, name, content, *args, **kwargs):
            if name == STATE:
                self.program.rename(parked)
                self.program.mkdir(mode=0o700)
                external.write_bytes(b"synthetic foreign program directory")
                raise OSError("the reserved path changed")
            new_file(root, name, content, *args, **kwargs)

        with CONTRACT["directory"](self.home, owner=True) as home_fd:
            with patch.dict(CONTRACT["first_install"].__globals__, new_file=substitute_before_publish):
                with self.assertRaisesRegex(OSError, "reserved path changed"):
                    CONTRACT["first_install"](home_fd, package)
        self.assertEqual(list(self.program.iterdir()), [external])
        self.assertEqual(external.read_bytes(), b"synthetic foreign program directory")
        self.assertTrue((parked / ("v-" + package[0]) / "unix_launcher.py").is_file())
        self.assertFalse((parked / STATE).exists())
        self.assertFalse(self.db.exists())

    def test_new_profile_cannot_be_created_inside_program_trees(self):
        self.check(self.source("install"))
        linked = self.home / "alias-install"
        linked.symlink_to(self.program, target_is_directory=True)
        for path in (self.program / "not.sqlite", linked / "not.sqlite", self.installed_version() / "not.sqlite"):
            self.check(self.managed("run", "--db", path), code=1, detail="程序目录之外")
        self.assertFalse((self.program / "not.sqlite").exists())
        self.assertFalse(self.db.exists())

    def test_upgrade_collision_preserves_old_version_no_partial_program_publish(self):
        self.check(self.source("install"))
        new = self.release_source("updated source", altered=True)
        expected, _, _, _ = CONTRACT["payload"](new)
        conflict = self.program / ("v-" + expected)
        conflict.mkdir(mode=0o700)
        (conflict / "foreign").write_bytes(b"leave me alone")
        before = self.dist_tree()
        self.check(self.source("update", root=new), code=1)
        self.check(self.managed("remove"), code=1)
        self.assertEqual(self.dist_tree(), before)
        self.assertFalse(self.db.exists())

    def test_failed_publication_discards_only_unpublished_code_and_preserves_profile(self):
        self.check(self.source("install"))
        planned = self.release_source("local release", altered=True)
        package = CONTRACT["payload"](planned)
        self.db.write_bytes(b"original profile bytes")
        initial = self.dist_tree()
        with CONTRACT["directory"](self.home, owner=True) as home_fd:
            with CONTRACT["subdir"](home_fd, PROGRAM) as app, CONTRACT["locked"](app):
                previous = CONTRACT["state_doc"](app)
                with patch.object(os, "replace", side_effect=OSError("simulated local publication failure")):
                    with self.assertRaises(OSError):
                        CONTRACT["update"](app, previous, package)
        self.assertEqual(self.dist_tree(), initial)
        self.check(self.managed("status"), detail=previous["active"])
        self.assertEqual(self.db.read_bytes(), b"original profile bytes")

    def test_interruption_after_publication_does_not_delete_active_code(self):
        self.check(self.source("install"))
        planned = self.release_source("local release", altered=True)
        package = CONTRACT["payload"](planned)
        rename = os.replace

        def interrupt_after(*args, **kwargs):
            rename(*args, **kwargs)
            raise KeyboardInterrupt

        with CONTRACT["directory"](self.home, owner=True) as home_fd:
            with CONTRACT["subdir"](home_fd, PROGRAM) as app, CONTRACT["locked"](app):
                previous = CONTRACT["state_doc"](app)
                with patch.object(os, "replace", side_effect=interrupt_after):
                    with self.assertRaises(KeyboardInterrupt):
                        CONTRACT["update"](app, previous, package)
        self.check(self.managed("status"), detail=package[0])
        self.assertEqual(self.doc()["previous"], previous["active"])
        self.assertTrue(self.installed_version().is_dir())
        self.assertFalse(self.db.exists())

    def test_row_witness_exceeds_preceding_linux_entry_capacity_without_touching_profile(self):
        if sys.platform != "linux":
            self.skipTest("preceding Linux source manager limit")
        self.assertEqual(len(FILES), 113)
        self.assertIn("attachment_row_witness.py", FILES)
        older = self.release_source("pre-row-witness-capacity")
        manager = older / "unix" / "install.py"
        manager.write_text(manager.read_text().replace(
            "MAX_RELEASE_FILES = 113\n", "MAX_RELEASE_FILES = 112\n"
        ).replace(" attachment_row_witness\n", "\n"))
        self.db.write_bytes(b"unchanged previous profile")
        self.check(self.source("install", root=older))
        previous = self.dist_tree()
        self.assertFalse((self.installed_version() / "attachment_row_witness.py").exists())
        self.check(self.source("update"), code=1, detail="清单容量")
        self.assertEqual(self.dist_tree(), previous)
        self.assertEqual(self.db.read_bytes(), b"unchanged previous profile")
        self.check(self.managed("status"))

    def test_exact_installed_row_witness_import_uses_only_verified_payload(self):
        self.check(self.source("install"))
        version = self.installed_version()
        manifest = json.loads((version / "payload.json").read_bytes())
        target = version / "attachment_row_witness.py"
        self.assertEqual(manifest[target.name], sha256(target.read_bytes()).hexdigest())
        self.assertEqual(target.read_bytes(), (ROOT / target.name).read_bytes())
        # Import strictly from the verified installed release, with no
        # checkout, ambient Python startup hook, provider or open workspace.
        code = """import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
import attachment_row_witness as witness
for name in ('attachment_row_witness', 'attachment_typed_field',
             'attachment_typed_sources', 'literal_fields'):
    assert Path(sys.modules[name].__file__).parent == root
assert witness.RowWitnessPlan.parse('请逐份核对这两份附件中「姓名」为「甲」的「金额」原文值') is not None
"""
        self.check(command((sys.executable, "-IBS", "-c", code, version), self.home))
        self.check(self.managed("status"))
        self.assertFalse(self.db.exists())

    def test_update_refuses_older_entry_capacity_without_touching_program_or_data(self):
        if len(FILES) <= 96:
            self.skipTest("the full Linux payload exceeds the historical manager limit")
        legacy = self.release_source("legacy-capacity")
        manager = legacy / "unix" / "install.py"
        text = manager.read_text()
        # Synthetic old-format manager with the former 96-file cap and no
        # capacity declaration. Its own installed payload fits that cap.
        text = text.replace("MAX_RELEASE_FILES = 113\n", "").replace("MAX_RELEASE_FILES", "96")
        text = text.replace("    ordinary_history_archive ordinary_history_snapshot\n", "")
        text = text.replace("    ordinary_native_text_entry ordinary_native_text_owner\n", "")
        text = text.replace("    native_attachment_review ordinary_attachment_model_entry attachment_model_workbench\n"
            "    attachment_model_transport attachment_model_owner attachment_model_projection openqa_physical_evidence\n"
            "    attachment_office_sources attachment_typed_sources attachment_typed_projection attachment_typed_field attachment_row_witness\n"
            "    desktop_local_model_dialog desktop_local_model_probe\n", "    native_attachment_review\n")
        manager.write_text(text)
        self.db.write_bytes(b"untouched legacy profile")
        self.check(self.source("install", root=legacy))
        before = self.dist_tree()
        self.check(self.source("update"), code=1, detail="清单容量")
        self.assertEqual(self.dist_tree(), before)
        self.assertEqual(self.db.read_bytes(), b"untouched legacy profile")
        self.check(self.managed("status"))

    def test_rollback_from_damaged_current_code_only_if_previous_bytes_are_verified(self):
        new = self.release_source("updated source", altered=True)
        self.check(self.source("install"))
        old = self.doc()["active"]
        self.check(self.source("install", root=new), code=1, detail="update")
        self.check(self.source("update", root=new))
        current = self.installed_version()
        (current / "web.html").write_bytes(b"unexpected replacement")
        self.check(self.managed("status"), code=1, detail="校验失败")
        self.check(self.managed("rollback"), detail="未恢复或修改资料")
        self.assertEqual(self.doc()["active"], old)
        self.check(self.managed("status"))
        self.check(self.managed("rollback"), code=1, detail="校验失败")
        self.check(self.managed("remove"), code=1, detail="校验失败")
        self.assertEqual((current / "web.html").read_bytes(), b"unexpected replacement")
        self.assertFalse(self.db.exists())

    @unittest.skipUnless(sys.platform == "linux", "Linux can force a missing display")
    def test_installed_launch_without_native_display_does_not_create_sqlite(self):
        self.check(self.source("install"))
        self.check(self.managed("run", "--db", self.db, "--port", "0", display=False), code=1, detail="Tk 窗口")
        self.assertFalse(self.db.exists())
        self.check(self.managed("remove"))

    @unittest.skipUnless(sys.platform == "darwin" or (sys.platform == "linux" and os.getenv("DISPLAY")),
                         "installed recovery needs a real display")
    def test_installed_recovery_never_adopts_foreign_port_or_resets_corrupt_profile(self):
        self.check(self.source("install"))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as foreign:
            foreign.bind((HOST, 0))
            foreign.listen(1)
            foreign.setblocking(False)
            port = foreign.getsockname()[1]
            self.check(self.managed("run", "--db", self.db, "--port", str(port)), code=1, detail="不会连接或关闭")
            self.assertFalse(self.db.exists())
            with self.assertRaises(BlockingIOError):
                foreign.accept()
            confirm_own_loopback_connection(foreign)
        self.db.write_bytes(b"not sqlite; keep these synthetic bytes")
        self.check(self.managed("run", "--db", self.db, "--port", "0"), code=1, detail="未重置数据")
        self.assertEqual(self.db.read_bytes(), b"not sqlite; keep these synthetic bytes")
        self.check(self.managed("remove"))
        self.assertEqual(self.db.read_bytes(), b"not sqlite; keep these synthetic bytes")

    @unittest.skipUnless(sys.platform == "darwin" or (sys.platform == "linux" and os.getenv("DISPLAY")),
                         "native launch needs a real display")
    def test_real_installed_offline_desktop_update_same_db_restore_copy_and_remove(self):
        old_source = self.release_source("original source")
        new_source = self.release_source("new inspected source", altered=True)
        self.check(self.source("install", root=old_source))
        old = self.doc()["active"]
        old_source.rename(self.work / "original source moved")
        with self.app(self.db) as port:
            self.assertNotIn(CHANGE, query(port, "/assistant"))
            self.assertIn(b"<!doctype html>", query(port, "/").lower())
            original = query(port, BASE + "/threads", {"title": "Synthetic old profile"})
            memory = query(port, BASE + "/memory", {"text": "Synthetic retained ordinary preference"})
            before = self.dist_tree()
            self.check(self.source("update", root=new_source), code=1, detail="正常关闭")
            self.check(self.managed("remove"), code=1, detail="正常关闭")
            self.assertEqual(self.dist_tree(), before)
            self.assertEqual(query(port, BASE)["threads"], [original])
        # Close before copying all profile files. Keep this copy immutable.
        snapshot = self.work / "offline-profile-backup"
        shutil.copytree(self.data, snapshot)
        before_upgrade = self.db.read_bytes()
        self.check(self.source("update", root=new_source), detail="未修改资料")
        self.assertEqual(self.db.read_bytes(), before_upgrade)
        self.assertEqual(self.doc()["previous"], old)
        self.assertNotEqual(self.doc()["active"], old)
        new_source.rename(self.work / "new inspected source moved")
        with self.app(self.db) as port:
            self.assertIn(CHANGE, query(port, "/assistant"))
            saved = query(port, BASE)
            self.assertFalse(saved["model_enabled"])
            self.assertEqual(saved["threads"], [original])
            self.assertEqual(saved["memory"], [memory])
            query(port, BASE + "/memory", {"text": "only after update"})
            self.check(self.managed("rollback"), code=1, detail="正常关闭")
        live = self.db.read_bytes()
        self.check(self.managed("rollback"))
        self.assertEqual(self.db.read_bytes(), live)
        self.assertEqual(self.doc()["active"], old)
        restored = self.work / "profile backup copy to verify"
        shutil.copytree(snapshot, restored)
        with self.app(restored / self.db.name) as port:
            self.assertNotIn(CHANGE, query(port, "/assistant"))
            saved = query(port, BASE)
            self.assertEqual(saved["threads"], [original])
            self.assertEqual(saved["memory"], [memory])
        self.assertEqual(self.db.read_bytes(), live)
        self.check(self.managed("remove"))
        self.assertFalse(self.program.exists())
        self.assertEqual(self.db.read_bytes(), live)
        self.assertEqual((snapshot / self.db.name).read_bytes(), before_upgrade)
        with closing(sqlite3.connect(self.db)) as database:
            self.assertEqual(database.execute("PRAGMA integrity_check").fetchone(), ("ok",))


if __name__ == "__main__":
    unittest.main()
