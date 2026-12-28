"""Synthetic ordinary first-start ordering. The real desktop server owns only loopback."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
import subprocess
from types import SimpleNamespace
import sys
from tempfile import TemporaryDirectory
from threading import current_thread
import unittest
from unittest.mock import patch

import server
import windows_launcher as launcher


def exclusive(sock):
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind(("127.0.0.1", 0))
    return sock.getsockname()[1]


class OrdinaryDirectoryFirstStart(unittest.TestCase):
    def setUp(self):
        profile = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(profile)}))
        self.vendor = profile / "Dottttt"
        self.data = self.vendor / "data"
        self.dialog = self.enterContext(patch("tkinter.messagebox.showerror"))
        self.gui = self.enterContext(patch.object(launcher, "run_gui", side_effect=self.inspect_gui))
        self.sources = []

    def inspect_gui(self, port, web, *, model_setup, phone_setup_context):
        self.assertFalse(web)
        self.assertTrue((self.data / "assistant.sqlite").is_file())
        self.assertTrue((self.data / "assistant.sqlite.service-lock").is_file())
        with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
            conn.request("GET", "/api/assistant")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertFalse(json.loads(response.read())["model_enabled"])
        self.sources.append(model_setup[1].source)

    def test_blocked_first_launch_leaves_no_vendor_then_retry_creates_ordinary_database(self):
        with socket.socket() as occupied:
            port = exclusive(occupied)
            occupied.listen(1)
            self.assertEqual(launcher.main(["--port", str(port)]), 1)
            self.assertFalse(self.vendor.exists())
            self.gui.assert_not_called()
            self.assertEqual(self.dialog.call_args.args[0], "Dottttt · 本机端口不可用")
            occupied.setblocking(False)
            with self.assertRaises(BlockingIOError):
                occupied.accept()
        self.assertEqual(launcher.main(["--port", str(port)]), 0)
        self.assertEqual(self.sources, ["missing"])
        self.dialog.assert_called_once()

    def test_new_directory_contested_after_bind_does_not_open_sqlite_or_report_ready(self):
        with socket.socket() as probe:
            port = exclusive(probe)
        original_bind = server.ThreadingHTTPServer.server_bind
        marker = self.data / "other-owner.txt"
        def competing_creation(httpd):
            original_bind(httpd)
            self.assertEqual(current_thread().name, "owned-loopback-server")
            self.data.mkdir(parents=True)
            marker.write_bytes(b"preserve this independent directory")
        with patch.object(server.ThreadingHTTPServer, "server_bind", competing_creation), \
             patch.object(launcher.LocalModelPreferences, "load", side_effect=AssertionError("no pre-creation read")):
            self.assertEqual(launcher.main(["--port", str(port)]), 1)
        self.gui.assert_not_called()
        self.assertEqual(list(self.data.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"preserve this independent directory")
        # Failure after bind must relinquish exactly this launcher's port.
        with socket.socket() as probe:
            if sys.platform == "win32":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", port))

    def test_missing_main_with_service_lock_preserves_workspace_until_explicit_restore(self):
        # The lock alone cannot tell a partial first run from an incomplete restore.
        # Use the ordinary launcher + its real desktop HTTP client on both good runs.
        created = []
        def new_thread(port, web, **_settings):
            api = launcher.AssistantAPI(port)
            created.append(api.request("/api/assistant/threads", {"title": "fixture-original-thread"}))
        self.gui.side_effect = new_thread
        with socket.socket() as probe:
            port = exclusive(probe)
        args = ["--port", str(port)]
        self.assertEqual(launcher.main(args), 0)
        self.assertEqual(len(created), 1)
        db = self.data / "assistant.sqlite"
        saved = self.vendor.parent / "fixture-backup.sqlite"
        db.rename(saved)  # Simulated incomplete restore, only inside TemporaryDirectory.
        before = {p.name: p.read_bytes() for p in self.data.iterdir() if p.is_file()}
        self.assertIn("assistant.sqlite.service-lock", before)
        with patch.object(launcher, "Backend", wraps=launcher.Backend) as backend:
            self.assertEqual(launcher.main(args), 1)
            backend.assert_not_called()
        self.assertEqual(self.gui.call_count, 1)
        title, detail = self.dialog.call_args.args
        self.assertEqual(title, "Dottttt · 本机数据目录不完整")
        self.assertIn("不会新建空数据库", detail)
        self.assertNotIn(str(self.data), detail)
        self.assertEqual({p.name: p.read_bytes() for p in self.data.iterdir() if p.is_file()}, before)
        saved.rename(db)
        observed = []
        def read_threads(port, web, **_settings):
            observed.extend(launcher.AssistantAPI(port).request("/api/assistant")["threads"])
        self.gui.side_effect = read_threads
        self.assertEqual(launcher.main(args), 0)
        self.assertEqual([(v["id"], v["title"]) for v in observed],
                         [(created[0]["id"], "fixture-original-thread")])

    def test_readonly_primary_refuses_before_adding_a_lease_and_writable_copy_resumes(self):
        # Exercise the ordinary entry + real HTTP/SQLite, not just the path helper.
        # Use wholly separate synthetic profiles for the original, cold read-only
        # backup and explicitly prepared working copy.
        profile = self.vendor.parent
        with socket.socket() as probe:
            args = ["--port", str(exclusive(probe))]
        created = []
        def create(port, web, **_settings):
            created.append(launcher.AssistantAPI(port).request(
                "/api/assistant/threads", {"title": "synthetic read-only backup"}))
        self.gui.side_effect = create
        self.assertEqual(launcher.main(args), 0)
        db = self.data / "assistant.sqlite"
        cold_profile = profile / "cold"
        cold_data = cold_profile / "Dottttt" / "data"
        cold_data.mkdir(parents=True)
        cold = cold_data / db.name
        original = db.read_bytes()
        cold.write_bytes(original)
        cold.chmod(stat.S_IREAD)
        try:
            meta = cold.stat()
            with patch.dict(os.environ, {"LOCALAPPDATA": str(cold_profile)}):
                # Wrap, don't stub, so a regression also exercises lease creation.
                with patch.object(launcher, "Backend", wraps=launcher.Backend) as backend:
                    self.assertEqual(launcher.main(args), 1)
                    backend.assert_not_called()
            self.assertEqual(self.gui.call_count, 1)
            self.assertEqual(self.dialog.call_args.args[0], "Dottttt · 本机数据文件只读")
            self.assertIn("完整副本", self.dialog.call_args.args[1])
            self.assertNotIn(str(cold), self.dialog.call_args.args[1])
            self.assertEqual(set(cold_data.iterdir()), {cold})
            self.assertEqual(cold.read_bytes(), original)
            self.assertEqual((cold.stat().st_mode, cold.stat().st_mtime_ns), (meta.st_mode, meta.st_mtime_ns))
            work_profile = profile / "working-copy"
            work_data = work_profile / "Dottttt" / "data"
            work_data.mkdir(parents=True)
            (work_data / db.name).write_bytes(cold.read_bytes())
            observed = []
            def read(port, web, **_settings):
                observed.extend(launcher.AssistantAPI(port).request("/api/assistant")["threads"])
            self.gui.side_effect = read
            with patch.dict(os.environ, {"LOCALAPPDATA": str(work_profile)}):
                self.assertEqual(launcher.main(args), 0)
            self.assertEqual([(r["id"], r["title"]) for r in observed],
                             [(created[0]["id"], "synthetic read-only backup")])
            self.dialog.assert_called_once()
            self.assertEqual(set(cold_data.iterdir()), {cold})
        finally:
            # Fixture cleanup on Windows; the launcher may not change permissions.
            cold.chmod(stat.S_IWRITE | stat.S_IREAD)

    def test_explicit_windows_readonly_attribute_refuses_each_known_leaf(self):
        # Portable stat contract only. No ACL/handle-custody inference.
        self.data.mkdir(parents=True)
        primary = self.data / "assistant.sqlite"
        self._make_unrelated_database(primary)
        lstat = Path.lstat
        for suffix in ("", ".service-lock", "-wal", "-shm", "-journal",
                       ".service-lock-wal", ".service-lock-shm", ".service-lock-journal"):
            leaf = self.data / (primary.name + suffix)
            if suffix:
                leaf.touch()
            with self.subTest(suffix=suffix):
                def marked(path, *args, **kw):
                    value = lstat(path, *args, **kw)
                    if path != leaf:
                        return value
                    return SimpleNamespace(st_mode=value.st_mode | stat.S_IWRITE,
                                           st_nlink=value.st_nlink, st_size=value.st_size,
                                           st_file_attributes=stat.FILE_ATTRIBUTE_READONLY)
                try:
                    with patch.object(Path, "lstat", marked), patch.object(launcher, "Backend") as backend:
                        self.assertEqual(launcher.main(["--port", "8765"]), 1)
                        backend.assert_not_called()
                    self.assertEqual(self.dialog.call_args.args[0], "Dottttt · 本机数据文件只读")
                    self.assertIn("相关文件" if suffix else "主数据库", self.dialog.call_args.args[1])
                finally:
                    if suffix:
                        leaf.unlink()  # Only this synthetic fixture.

    def test_empty_main_alone_is_not_initialized_or_called_missing(self):
        # An interrupted first launch and a partial restore both look like
        # this; neither observation authorizes replacing an existing file.
        self.data.mkdir(parents=True)
        db = self.data / "assistant.sqlite"
        db.touch()
        with patch.object(launcher, "Backend", wraps=launcher.Backend) as backend:
            self.assertEqual(launcher.main(["--port", "8765"]), 1)
            backend.assert_not_called()
        self.assertEqual(list(self.data.iterdir()), [db])
        self.assertEqual(db.read_bytes(), b"")
        self.gui.assert_not_called()
        title, detail = self.dialog.call_args.args
        self.assertEqual(title, "Dottttt · 本机数据目录不完整")
        self.assertIn("主数据库是空文件", detail)
        self.assertNotIn("找不到主数据库", detail)
        self.assertNotIn(str(self.data), detail)

    def test_positive_short_primary_refuses_before_touching_any_service_lease(self):
        # Use real SQLite bytes from a closed synthetic fixture. A nonempty
        # primary shorter than its 100-byte header cannot be a complete copy;
        # it must not reach even the separate service-lease database.
        self.gui.side_effect = None  # Observe an unintended successful startup too.
        fixture = self.vendor.parent / "closed-fixture.sqlite"
        original = self._make_unrelated_database(fixture)
        self.assertGreaterEqual(len(original), 100)

        def snapshot(data):
            return {leaf.name: (sha256(leaf.read_bytes()).hexdigest(), leaf.stat().st_mode,
                                leaf.stat().st_size, leaf.stat().st_mtime_ns)
                    for leaf in data.iterdir()}

        for length, with_companions in ((1, False), (99, False), (99, True)):
            with self.subTest(length=length, with_companions=with_companions):
                profile = self.vendor.parent / f"short-{length}-{with_companions}"
                data = profile / "Dottttt" / "data"
                data.mkdir(parents=True)
                primary = data / "assistant.sqlite"
                primary.write_bytes(original[:length])
                if with_companions:
                    # Preserve existing ordinary leaves without guessing
                    # whether this was an interrupted restore or startup.
                    (data / "assistant.sqlite.service-lock").write_bytes(original)
                    (data / "assistant.sqlite-wal").write_bytes(b"synthetic partial companion")
                before = snapshot(data)
                with socket.socket() as probe:
                    port = exclusive(probe)
                self.dialog.reset_mock()
                with patch.dict(os.environ, {"LOCALAPPDATA": str(profile)}), \
                     patch.object(launcher, "Backend", wraps=launcher.Backend) as backend:
                    rc = launcher.main(["--port", str(port)])
                self.assertEqual(snapshot(data), before, "short primary must not create or change companions")
                self.assertEqual(rc, 1)
                backend.assert_not_called()
                self.gui.assert_not_called()
                self.dialog.assert_called_once()
                title, detail = self.dialog.call_args.args
                self.assertEqual(title, "Dottttt · 本机数据目录不完整")
                self.assertIn("不足完整 SQLite 头（100 字节）", detail)
                self.assertIn("未启动服务", detail)
                self.assertIn("未创建服务锁", detail)
                self.assertIn("备份整个数据目录", detail)
                self.assertIn("不要删除锁文件或数据库日志", detail)
                self.assertNotIn(str(profile), detail)
        self.assertEqual(fixture.read_bytes(), original)

    def test_full_header_length_is_not_classified_as_definitely_short(self):
        # Exactly 100 bytes is not evidence of a valid database either.
        # Leave larger/equal-size content validation to the existing path.
        self.data.mkdir(parents=True)
        fixture = self.vendor.parent / "closed-fixture.sqlite"
        original = self._make_unrelated_database(fixture)
        primary = self.data / "assistant.sqlite"
        for length in (100, len(original)):
            with self.subTest(length=length):
                primary.write_bytes(original[:length])
                launcher._check_ordinary_database_companions(self.data)
                self.assertEqual(set(self.data.iterdir()), {primary})
                self.assertEqual(primary.read_bytes(), original[:length])

    def test_empty_main_with_original_lock_is_preserved_until_explicit_restore(self):
        created = []
        def create_thread(port, web, **_settings):
            api = launcher.AssistantAPI(port)
            created.append(api.request("/api/assistant/threads", {"title": "fixture-restore-empty-primary"}))
        self.gui.side_effect = create_thread
        with socket.socket() as probe:
            port = exclusive(probe)
        args = ["--port", str(port)]
        self.assertEqual(launcher.main(args), 0)
        self.assertEqual(len(created), 1)
        db = self.data / "assistant.sqlite"
        saved = self.vendor.parent / "fixture-saved.sqlite"
        db.rename(saved)
        db.touch()  # Synthetic placeholder in a temporary profile, not a repair.
        before = {p.name: p.read_bytes() for p in self.data.iterdir() if p.is_file()}
        self.assertIn("assistant.sqlite.service-lock", before)
        with patch.object(launcher, "Backend", wraps=launcher.Backend) as backend:
            self.assertEqual(launcher.main(args), 1)
            backend.assert_not_called()
        self.assertEqual(self.gui.call_count, 1)
        title, detail = self.dialog.call_args.args
        self.assertEqual(title, "Dottttt · 本机数据目录不完整")
        self.assertIn("本次不会新建空数据库", detail)
        self.assertEqual({p.name: p.read_bytes() for p in self.data.iterdir() if p.is_file()}, before)
        saved.replace(db)  # Only the fixture owner restores; the program never does.
        observed = []
        def read_threads(port, web, **_settings):
            observed.extend(launcher.AssistantAPI(port).request("/api/assistant")["threads"])
        self.gui.side_effect = read_threads
        self.assertEqual(launcher.main(args), 0)
        self.assertEqual([(v["id"], v["title"]) for v in observed],
                         [(created[0]["id"], "fixture-restore-empty-primary")])

    def test_failed_desktop_releases_own_port_and_store_before_modal(self):
        # The modal may stay open indefinitely. Check the ordinary entry
        # point's actual listener and service lease *inside* its notifier.
        with socket.socket() as probe:
            port = exclusive(probe)
        self.gui.side_effect = RuntimeError("private-window-detail")

        def inspect_modal(title, note):
            available = []
            with socket.socket() as replacement:
                if sys.platform == "win32":
                    replacement.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    replacement.bind(("127.0.0.1", port))
                    replacement.listen(1)
                except OSError:
                    pass
                else:
                    available.append("listener")
            lease = self.data / "assistant.sqlite.service-lock"
            self.assertTrue(lease.is_file())
            with closing(sqlite3.connect(lease, timeout=0)) as store:
                try:
                    store.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    pass
                else:
                    available.append("service lease")
                    store.rollback()
            self.assertEqual(available, ["listener", "service lease"])
            self.assertIn("窗口", title)
            self.assertNotIn("private-window-detail", note)

        self.dialog.side_effect = inspect_modal
        self.assertEqual(launcher.main(["--port", str(port)]), 1)
        self.dialog.assert_called_once()
        self.gui.assert_called_once()

    def test_failed_desktop_and_close_preserve_failure_without_claiming_release(self):
        self.gui.side_effect = RuntimeError("private-window-detail")
        with patch.object(launcher, "Backend") as factory:
            backend = factory.return_value
            backend.start.return_value = 8765
            backend.close.side_effect = OSError("private-close-detail")
            self.assertEqual(launcher.main(["--port", "8765"]), 1)
        backend.close.assert_called_once_with()
        self.dialog.assert_called_once()
        title, note = self.dialog.call_args.args
        self.assertIn("窗口", title)
        self.assertIn("未能确认本机服务已退出", note)
        self.assertNotIn("private-", title + note)

    def test_successful_desktop_does_not_swallow_a_close_exception(self):
        self.gui.side_effect = None
        with patch.object(launcher, "Backend") as factory:
            backend = factory.return_value
            backend.start.return_value = 8765
            fault = RuntimeError("close not confirmed")
            backend.close.side_effect = fault
            with self.assertRaises(RuntimeError) as raised:
                launcher.main(["--port", "8765"])
        self.assertIs(raised.exception, fault)
        backend.close.assert_called_once_with()
        self.dialog.assert_not_called()

    def test_precreated_empty_directory_can_finish_a_normal_first_run(self):
        self.data.mkdir(parents=True)
        with socket.socket() as probe:
            port = exclusive(probe)
        self.assertEqual(launcher.main(["--port", str(port)]), 0)
        self.assertEqual(self.sources, ["missing"])
        self.dialog.assert_not_called()

    def _make_unrelated_database(self, path):
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("CREATE TABLE unrelated(value TEXT)")
            conn.execute("INSERT INTO unrelated VALUES('synthetic sentinel')")
            conn.commit()
        return path.read_bytes()

    def _create_fixture_symlink(self, link, target, *, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (NotImplementedError, OSError) as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                self.skipTest("actual Windows symlink privilege unavailable")
            raise

    def _refuse_static_path(self, title):
        with patch.object(launcher, "Backend", wraps=launcher.Backend) as backend:
            self.assertEqual(launcher.main(["--port", "8765"]), 1)
            backend.assert_not_called()
        self.gui.assert_not_called()
        observed_title, note = self.dialog.call_args.args
        self.assertEqual(observed_title, title)
        self.assertNotIn(str(self.vendor.parent), note)

    def test_direct_primary_symlink_cannot_open_or_mutate_unrelated_database(self):
        self.data.mkdir(parents=True)
        target = self.vendor.parent / "unrelated.sqlite"
        before = self._make_unrelated_database(target)
        link = self.data / "assistant.sqlite"
        self._create_fixture_symlink(link, target)
        self._refuse_static_path("Dottttt · 本机数据目录不完整")
        self.assertTrue(link.is_symlink())
        self.assertEqual(list(self.data.iterdir()), [link])
        self.assertEqual(target.read_bytes(), before)
        self.assertFalse(target.with_name(target.name + ".service-lock").exists())

    def test_direct_data_directory_symlink_never_opens_target(self):
        self.vendor.mkdir()
        target = self.vendor.parent / "separate"
        target.mkdir()
        primary = target / "assistant.sqlite"
        before = self._make_unrelated_database(primary)
        self._create_fixture_symlink(self.data, target, directory=True)
        self._refuse_static_path("Dottttt · 本机数据路径无法核对")
        self.assertTrue(self.data.is_symlink())
        self.assertEqual(list(target.iterdir()), [primary])
        self.assertEqual(primary.read_bytes(), before)

    def test_direct_vendor_symlink_never_opens_target_child(self):
        other = self.vendor.parent / "separate"
        target = other / "data"
        target.mkdir(parents=True)
        primary = target / "assistant.sqlite"
        before = self._make_unrelated_database(primary)
        self._create_fixture_symlink(self.vendor, other, directory=True)
        self._refuse_static_path("Dottttt · 本机数据路径无法核对")
        self.assertTrue(self.vendor.is_symlink())
        self.assertEqual(list(target.iterdir()), [primary])
        self.assertEqual(primary.read_bytes(), before)

    def test_nonregular_primary_is_refused_without_opening_or_resetting(self):
        primary = self.data / "assistant.sqlite"
        primary.mkdir(parents=True)
        sentinel = primary / "synthetic.txt"
        sentinel.write_bytes(b"preserve marker")
        self._refuse_static_path("Dottttt · 本机数据目录不完整")
        self.assertEqual(list(self.data.iterdir()), [primary])
        self.assertEqual(sentinel.read_bytes(), b"preserve marker")

    def test_direct_windows_reparse_attribute_refused_even_on_regular_shape(self):
        # Portable metadata contract only; actual NTFS reparse measurement
        # remains a separate native gate.
        self.data.mkdir(parents=True)
        primary = self.data / "assistant.sqlite"
        before = self._make_unrelated_database(primary)
        original_lstat = Path.lstat
        for path, expected, mode in (
                (self.vendor, "Dottttt · 本机数据路径无法核对", stat.S_IFDIR),
                (self.data, "Dottttt · 本机数据路径无法核对", stat.S_IFDIR),
                (primary, "Dottttt · 本机数据目录不完整", stat.S_IFREG)):
            with self.subTest(path=path.name):
                def reparse(candidate, *args, **kwargs):
                    if candidate == path:
                        return SimpleNamespace(st_mode=mode, st_size=1,
                                               st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                    return original_lstat(candidate,*args,**kwargs)
                with patch.object(Path,"lstat",reparse):
                    self._refuse_static_path(expected)
        self.assertEqual(primary.read_bytes(), before)
        self.assertEqual(list(self.data.iterdir()), [primary])

    def test_existing_main_requires_direct_regular_sqlite_companions_before_start(self):
        self.gui.side_effect = None
        self.data.mkdir(parents=True)
        primary = self.data / "assistant.sqlite"
        before = self._make_unrelated_database(primary)
        for suffix in (".service-lock", "-journal", "-wal", "-shm",
                       ".service-lock-journal", ".service-lock-wal", ".service-lock-shm"):
            with self.subTest(suffix=suffix):
                leaf = self.data / ("assistant.sqlite" + suffix)
                leaf.mkdir()  # A directory in a partial restore, not a database file.
                try:
                    with patch.object(launcher, "Backend") as backend:
                        self.assertEqual(launcher.main(["--port", "8765"]), 1)
                        backend.assert_not_called()
                    title, note = self.dialog.call_args.args
                    self.assertEqual(title, "Dottttt · 本机数据目录不完整")
                    self.assertIn("相关文件", note)
                    self.assertNotIn(str(self.data), note)
                    self.assertEqual(primary.read_bytes(), before)
                    self.assertEqual(set(self.data.iterdir()), {primary, leaf})
                finally:
                    leaf.rmdir()
        self.gui.assert_not_called()

    def test_observed_multiple_names_for_main_or_companion_prevent_open(self):
        self.gui.side_effect = None
        self.data.mkdir(parents=True)
        primary = self.data / "assistant.sqlite"
        before = self._make_unrelated_database(primary)
        lease = self.data / "assistant.sqlite.service-lock"
        lease.touch()  # An empty plain service-lock is valid.
        real_lstat = Path.lstat
        for leaf in (primary, lease):
            with self.subTest(leaf=leaf.name):
                def sampled(path, *args, **kw):
                    actual = real_lstat(path, *args, **kw)
                    if path != leaf:
                        return actual
                    return SimpleNamespace(st_mode=actual.st_mode, st_size=actual.st_size,
                                           st_nlink=2, st_file_attributes=0)
                with patch.object(Path, "lstat", sampled), patch.object(launcher, "Backend") as backend:
                    self.assertEqual(launcher.main(["--port", "8765"]), 1)
                    backend.assert_not_called()
                self.assertIn("硬链接", self.dialog.call_args.args[1])
        self.assertEqual(primary.read_bytes(), before)
        self.assertEqual(lease.read_bytes(), b"")
        self.assertEqual(set(self.data.iterdir()), {primary, lease})
        self.gui.assert_not_called()

    def test_absent_primary_with_only_detached_lease_journal_is_not_first_run(self):
        self.gui.side_effect = None
        self.data.mkdir(parents=True)
        leaf = self.data / "assistant.sqlite.service-lock-journal"
        leaf.write_bytes(b"partial synthetic restore")
        with patch.object(launcher, "Backend") as backend:
            self.assertEqual(launcher.main(["--port", "8765"]), 1)
            backend.assert_not_called()
        self.assertIn("找不到主数据库", self.dialog.call_args.args[1])
        self.assertEqual(list(self.data.iterdir()), [leaf])
        self.assertEqual(leaf.read_bytes(), b"partial synthetic restore")
        self.gui.assert_not_called()

    def test_regular_hot_journal_allows_sqlite_to_recover_committed_conversation(self):
        created = []
        def create(port, web, **_settings):
            created.append(launcher.AssistantAPI(port).request(
                "/api/assistant/threads", {"title": "synthetic committed title"}))
        self.gui.side_effect = create
        with socket.socket() as probe:
            port = exclusive(probe)
        args = ["--port", str(port)]
        self.assertEqual(launcher.main(args), 0)
        primary = self.data / "assistant.sqlite"
        # A synthetic interrupted write. A small cache spills dirty pages,
        # giving ordinary SQLite a genuine rollback journal to recover.
        child = """import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
assert db.execute('PRAGMA journal_mode').fetchone() == ('delete',)
db.execute('PRAGMA cache_size=2')
db.execute('BEGIN IMMEDIATE')
db.execute('UPDATE assistant_threads SET title=? WHERE id=?', ('uncommitted', sys.argv[2]))
db.execute('CREATE TABLE transient_fixture(data BLOB)')
db.execute('INSERT INTO transient_fixture VALUES(zeroblob(524288))')
os._exit(73)
"""
        proc = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", child,
                               str(primary), created[0]["id"]], capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 73, proc.stderr)
        journal = self.data / "assistant.sqlite-journal"
        with journal.open("rb") as stream:
            self.assertEqual(stream.read(8), bytes.fromhex("d9d505f920a163d7"))
        observed = []
        def read(port, web, **_settings):
            observed.extend(launcher.AssistantAPI(port).request("/api/assistant")["threads"])
        self.gui.side_effect = read
        self.assertEqual(launcher.main(args), 0)
        self.assertEqual([(row["id"], row["title"]) for row in observed],
                         [(created[0]["id"], "synthetic committed title")])
        with closing(sqlite3.connect(primary.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE name='transient_fixture'").fetchall(), [])
        self.assertFalse(journal.exists())
        self.dialog.assert_not_called()

    def test_unreadable_companion_status_is_not_treated_as_missing(self):
        self.data.mkdir(parents=True)
        original_lstat = Path.lstat
        def denied_wal(path, *args, **kwargs):
            if path == self.data / "assistant.sqlite-wal":
                raise PermissionError("synthetic-private-path")
            return original_lstat(path, *args, **kwargs)
        with patch.object(Path, "lstat", denied_wal), patch.object(launcher, "Backend") as backend:
            self.assertEqual(launcher.main(["--port", "8765"]), 1)
            backend.assert_not_called()
        self.assertEqual(list(self.data.iterdir()), [])
        title, note = self.dialog.call_args.args
        self.assertEqual(title, "Dottttt · 无法检查本机数据目录")
        self.assertNotIn("synthetic-private-path", note)

    def test_detached_sqlite_companions_never_initialize_an_empty_db(self):
        self.data.mkdir(parents=True)
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                leaf = self.data / ("assistant.sqlite" + suffix)
                leaf.write_bytes(b"synthetic detached companion")
                with patch.object(launcher, "Backend", wraps=launcher.Backend) as backend:
                    self.assertEqual(launcher.main(["--port", "8765"]), 1)
                    backend.assert_not_called()
                self.assertEqual(list(self.data.iterdir()), [leaf])
                self.assertEqual(leaf.read_bytes(), b"synthetic detached companion")
                leaf.unlink()  # Only our synthetic file in TemporaryDirectory.
        self.gui.assert_not_called()

    def test_existing_profile_does_not_relabel_unavailable_settings_as_missing(self):
        self.data.mkdir(parents=True)
        (self.data / "model-preferences").write_bytes(b"not a settings directory")
        with socket.socket() as probe:
            port = exclusive(probe)
        self.assertEqual(launcher.main(["--port", str(port)]), 0)
        self.assertEqual(self.sources, ["unavailable"])
        self.assertEqual((self.data / "model-preferences").read_bytes(), b"not a settings directory")


if __name__ == "__main__":
    unittest.main()
