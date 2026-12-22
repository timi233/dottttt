"""Temporary synthetic profile only; real SQL/HTTP with POSIX native stand-ins."""
from contextlib import closing, contextmanager
from dataclasses import replace
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from evidence.desktop.test_windows_ordinary_fresh_storage import _PortableOperations, _SID
from test_windows_ordinary_backup_chat_projection import _FIRST, _SECOND, _BODY, _MSGS, _fixture
import windows_ordinary_backup_chat_catalog as cat
import windows_ordinary_backup_preflight as reader
import windows_ordinary_fresh_storage as storage
import windows_selected_chat_recovery as recovery


def install_portable_native(test, profile, vendor, ops):
    @contextmanager
    def anchor(api, path, *, checked_close, include_parent_handle, create_right):
        test.assertIn(path, (profile, vendor))
        test.assertIs(api, ops)
        test.assertEqual((checked_close, include_parent_handle, create_right), (True, True, 4))
        fd = api.open_directory(str(path), read_acl=True)
        stamp = api.identity(fd)
        def review():
            test.assertEqual((path.stat().st_dev, path.stat().st_ino), stamp)
            test.assertFalse(path.stat().st_mode & 0o077)
        try:
            review()
            yield _SID, stamp[0], review, fd
            review()
        finally:
            api.close(fd)
    for module in (reader, recovery):
        test.enterContext(patch.object(module, "_held_creation_parent", anchor))
        test.enterContext(patch.object(module, "_held_vendor", anchor))
    for module in (reader, storage):
        test.enterContext(patch.object(module, "_local_shape"))
    for module in (cat, recovery):
        test.enterContext(patch.object(module, "os", SimpleNamespace(name="nt")))
        test.enterContext(patch.object(module, "_local_vendor", return_value=vendor))
    test.enterContext(patch.object(cat, "_BackupReader", return_value=ops))
    test.enterContext(patch.object(recovery, "_NativeCreation", return_value=ops))


class SelectionBoundary(TestCase):
    def test_absent_confirmation_wrong_platform_or_bad_choice_has_no_disk_effect(self):
        with patch.object(recovery, "_local_vendor", side_effect=AssertionError("unexpected disk access")):
            for a, b, name in ((False, True, "recovered-ok"), (True, 1, "recovered-ok"),
                               (True, True, "data"), (True, True, "recovered-a/../data"),
                               (True, True, "recovered-ok")):
                self.assertIs(recovery.recover_selected_chat(None, _FIRST, name, confirm_chat=a,
                              confirm_new_workspace=b), recovery.ChatRecovery.NOT_CONFIRMED)


@skipIf(os.name == "nt", "POSIX mechanics fixture must never open a real Windows profile")
class NewWorkspaceRecovery(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.vendor = self.home / "Dottttt"
        self.vendor.mkdir(mode=0o700)
        self.live = self.vendor / "data"
        self.live.mkdir(mode=0o700)
        self.live_marker = self.live / "sentinel"
        self.live_marker.write_bytes(b"synthetic original remains untouched")
        self.src = self.vendor / "backup-one"
        self.src.mkdir(mode=0o700)
        self.main = self.src / "assistant.sqlite"
        self.main.write_bytes(_fixture())
        self.ops = _PortableOperations()
        self.addCleanup(lambda: self.assertFalse(self.ops.paths))
        self.ops.open_selected = self.ops.open_app
        self.ops.read_image = lambda fd, limit: os.read(fd, reader._MAX_BYTES + 1)
        self.target = self.vendor / "recovered-one"

        install_portable_native(self, self.home, self.vendor, self.ops)
        self.page = cat.catalog_selected_backup(self.src.name, confirmed=True)
        self.assertIsNotNone(self.page)

    @staticmethod
    def stamp(path):
        st = path.stat()
        return st.st_ino, st.st_mtime_ns, st.st_mode, path.read_bytes()

    def copy(self, **kwargs):
        args = dict(confirm_chat=True, confirm_new_workspace=True)
        args.update(kwargs)
        with patch.object(Thread, "start", side_effect=AssertionError("no recovery workers")), \
                patch("socket.socket", side_effect=AssertionError("no recovery listener")):
            return recovery.recover_selected_chat(self.page, _FIRST, self.target.name, **args)

    def test_only_exact_chat_restored_and_reopened_by_real_offline_service(self):
        from server import LoopbackPortUnavailable, serve
        from unix_launcher import _OwnedService
        before = self.stamp(self.main), self.stamp(self.live_marker)
        self.assertEqual(self.copy(), recovery.ChatRecovery.COPIED_ONE_CHAT)
        self.assertEqual({p.name for p in self.target.iterdir()}, {"assistant.sqlite", "assistant.sqlite.service-lock"})
        self.assertEqual({p.name for p in self.vendor.iterdir()}, {"data", "backup-one", "recovered-one"})
        self.assertEqual(self.stamp(self.main), before[0])
        self.assertEqual(self.stamp(self.live_marker), before[1])
        db = self.target / "assistant.sqlite"
        self.assertNotEqual(db.stat().st_ino, self.main.stat().st_ino)
        self.assertFalse(db.stat().st_mode & 0o077)
        self.assertFalse(self.target.stat().st_mode & 0o077)
        target_before = self.stamp(db)
        self.assertEqual(self.copy(), recovery.ChatRecovery.NOT_CONFIRMED)  # Existing is never adopted.
        self.assertEqual(self.stamp(db), target_before)
        for _ in range(2):
            service = _OwnedService(db, 0, serve, LoopbackPortUnavailable)
            service.worker.start()
            try:
                self.assertTrue(service.available.wait(5))
                self.assertIsNotNone(service.server)
                self.assertIsNone(service.server.assistant.model)
                api = AssistantAPI(service.server.server_port)
                self.assertEqual([row["id"] for row in api.request("/api/assistant")["threads"]], [_FIRST])
                hist = api.request("/api/assistant/threads/" + _FIRST)["messages"]
                self.assertEqual([(r["id"], r["thread_id"], r["role"], r["text"]) for r in hist],
                                 [(_MSGS[0], _FIRST, "user", _BODY),
                                  (_MSGS[3], _FIRST, "assistant", "这是更晚插入的重复时间")])
            finally:
                service.close()
        with closing(sqlite3.connect(db)) as check:
            self.assertTrue(recovery._empty(check, recovery._TABLES - recovery._CHAT))
        self.assertEqual(self.stamp(self.main), before[0])
        self.assertEqual(self.stamp(self.live_marker), before[1])

    def test_both_confirmations_really_required_on_available_platform(self):
        for field in ("confirm_chat", "confirm_new_workspace"):
            for value in (False, None, 1):
                with self.subTest(field=field, value=value), patch.object(cat, "_BackupReader",
                          side_effect=AssertionError("unconfirmed source read")):
                    self.assertIs(self.copy(**{field: value}), recovery.ChatRecovery.NOT_CONFIRMED)
        self.assertFalse(self.target.exists())

    def test_changed_source_bytes_preserving_filename_refuses_before_staging(self):
        with closing(sqlite3.connect(self.main)) as db:
            db.execute("UPDATE assistant_threads SET title='替换内容' WHERE id=?", (_SECOND,))
            db.commit()
        before = self.stamp(self.main)
        self.assertIs(self.copy(), recovery.ChatRecovery.NOT_CONFIRMED)
        self.assertEqual(self.stamp(self.main), before)
        self.assertEqual({p.name for p in self.vendor.iterdir()}, {"data", "backup-one"})

    def test_other_parent_or_destination_alias_is_never_used(self):
        for leaf in ("data", "backup-one", "recovered-one/../data", r"recovered-one\..\data"):
            with self.subTest(leaf=leaf), patch.object(cat, "_BackupReader",
                       side_effect=AssertionError("unexpected personal read")):
                self.assertIs(recovery.recover_selected_chat(self.page, _FIRST, leaf, confirm_chat=True,
                              confirm_new_workspace=True), recovery.ChatRecovery.NOT_CONFIRMED)
        self.page = replace(self.page, _binding=replace(self.page._binding, vendor=("wrong", "profile")))
        with patch.object(cat, "_BackupReader", side_effect=AssertionError("unexpected personal read")):
            self.assertIs(self.copy(), recovery.ChatRecovery.NOT_CONFIRMED)
        self.assertFalse(self.target.exists())

    def test_no_staging_after_failed_final_source_handle_close(self):
        close = self.ops.close
        def close_selected(fd):
            path = self.ops.paths[fd]
            close(fd)
            if path == self.main:
                raise OSError("synthetic close failure")
            return True
        with patch.object(self.ops, "close", side_effect=close_selected):
            self.assertIs(self.copy(), recovery.ChatRecovery.NOT_CONFIRMED)
        self.assertEqual({p.name for p in self.vendor.iterdir()}, {"data", "backup-one"})

    def test_destination_race_never_overwrites(self):
        original = self.ops.publish
        def collide(staged, final):
            self.target.mkdir(mode=0o700)
            (self.target / "sentinel").write_bytes(b"another local owner")
            original(staged, final)
        with patch.object(self.ops, "publish", side_effect=collide):
            self.assertIs(self.copy(), recovery.ChatRecovery.NOT_CONFIRMED)
        self.assertEqual([p.name for p in self.target.iterdir()], ["sentinel"])
        self.assertEqual((self.target / "sentinel").read_bytes(), b"another local owner")

    def test_changed_post_move_file_content_never_reports_success(self):
        original = self.ops.publish
        def different(staged, final):
            original(staged, final)
            with closing(sqlite3.connect(self.target / "assistant.sqlite")) as db:
                db.execute("UPDATE assistant_messages SET text='different' WHERE id=?", (_MSGS[0],))
                db.commit()
        with patch.object(self.ops, "publish", side_effect=different):
            self.assertIs(self.copy(), recovery.ChatRecovery.NOT_CONFIRMED)
        self.assertTrue(self.target.exists())  # Never delete or silently retry an uncertain target.


class ProducerToFreshWorkspace(TestCase):
    """Same synthetic live producer/controlled shutdown as tested by the Windows backend."""
    def test_live_backup_to_new_workspace_and_two_offline_backend_lifetimes(self):
        from test_windows_ordinary_backup import OrdinaryBackupAcceptance
        from windows_ordinary_owned_runtime import OrdinaryBackupState
        from windows_launcher import Backend

        # Reuse the isolated producer fixture, not its assertions or a fabricated success receipt.
        fixture = OrdinaryBackupAcceptance()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        with fixture.running() as (app, client):
            a, b = fixture.create_pair(client)
            expected = client.request(fixture.endpoint + "/" + b)["messages"]
            self.assertTrue(app.request_backup_and_close(fixture.leaf, confirmed=True))
        self.assertIs(app.backup_state, OrdinaryBackupState.COPIED)
        vendor, original = fixture.vendor, fixture.data / "assistant.sqlite"
        source = vendor / fixture.leaf / "assistant.sqlite"
        def untouched():
            return NewWorkspaceRecovery.stamp(source), NewWorkspaceRecovery.stamp(original)
        before = untouched()
        if os.name != "nt":
            ops = fixture.actual
            ops.open_selected = ops.open_app
            ops.read_image = lambda fd, limit: os.read(fd, reader._MAX_BYTES + 1)
            install_portable_native(self, fixture.profile, vendor, ops)
        page = cat.catalog_selected_backup(fixture.leaf, confirmed=True)
        self.assertEqual({row.id for row in page.rows}, {a, b})
        name = "recovered-live-chat"
        self.assertIs(recovery.recover_selected_chat(page, b, name, confirm_chat=True,
                     confirm_new_workspace=True), recovery.ChatRecovery.COPIED_ONE_CHAT)
        path = vendor / name / "assistant.sqlite"
        for n in range(2):
            backend = Backend(path, 0)
            try:
                api = AssistantAPI(backend.start())
                overview = api.request("/api/assistant")
                self.assertFalse(overview["model_enabled"])
                self.assertEqual([t["id"] for t in overview["threads"]], [b])
                self.assertEqual(api.request(fixture.endpoint + "/" + b)["messages"], expected)
                if not n:
                    expected = api.request(fixture.endpoint + "/" + b, {"text": "仅向新工作区续聊"})["messages"]
                    self.assertGreater(len(expected), 1)
            finally:
                backend.close()
        self.assertEqual(before, untouched())
