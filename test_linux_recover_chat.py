"""Synthetic data; Linux no-replace + actual X11/Tk and HTTP/SQLite service."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import linux_recover_chat as flow
from test_windows_ordinary_backup_chat_projection import _FIRST, _SECOND, _TITLE, _MSGS, _fixture


@unittest.skipUnless(sys.platform == "linux", "Linux native no-replace publication")
class PersonalRecovery(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        src, dst = self.home / "备份", self.home / "目标"
        src.mkdir(mode=0o700)
        dst.mkdir(mode=0o700)
        self.source = src / "assistant.sqlite"
        self.source.write_bytes(_fixture())  # V1, includes real-shaped unrelated and pending records.
        self.source.chmod(0o600)
        self.target = dst / "recovered-weekend"
        self.page = flow.inspect(self.source, self.target)

    def copy(self, **kwargs):
        return flow.recover(self.page, _SECOND, **kwargs)

    def crowded_backup(self, filler=32):
        from test_windows_ordinary_backup_chat_projection import _EARLY
        with closing(sqlite3.connect(self.source)) as db:
            db.executemany("INSERT INTO assistant_threads VALUES(?,?,?)",
                           ((f"{i:032x}", _TITLE, _EARLY) for i in range(1, filler + 1)))
            db.commit()
        return flow.inspect(self.source, self.target)

    def test_catalog_pages_keep_exact_order_and_limit_across_boundaries(self):
        from test_windows_ordinary_backup_chat_projection import _DECOY
        older, newer = flow._PageStep.OLDER, flow._PageStep.NEWER
        original = self.source.read_bytes()
        for total in (16, 17, 32, 33, 49):
            with self.subTest(total=total):
                self.source.write_bytes(original)
                first = self.crowded_backup(total - 3)
                before = self.state(self.source)
                expected = [f"{i:032x}" for i in range(total - 3, 0, -1)] + [_SECOND, _DECOY, _FIRST]
                current, pages = first, []
                with self.assertRaises(ValueError):
                    flow._change_page(first, newer)
                for pos in range(0, total, 16):
                    self.assertEqual([r.id for r in current.rows], expected[pos:pos+16])
                    self.assertEqual(current.number, pos // 16 + 1)
                    self.assertEqual(current.more, pos + 16 < total)
                    pages.append(current)
                    if current.more:
                        current = flow._change_page(current, older)
                with self.assertRaises(ValueError):
                    flow._change_page(current, older)
                for page in reversed(pages[:-1]):
                    current = flow._change_page(current, newer)
                    self.assertEqual(current, page)
                self.assertEqual(current, first)
                self.assertEqual(before, self.state(self.source))
                self.assertFalse(self.target.exists())

    def test_page_change_preserves_original_binding_and_denies_cross_page_recovery(self):
        first = self.crowded_backup(16)
        second = flow._change_page(first, flow._PageStep.OLDER)
        self.assertFalse(flow.recover(first, _SECOND, confirmed=True))
        self.assertFalse(flow.recover(second, first.rows[-1].id, confirmed=True))
        self.assertFalse(self.target.exists())
        # Exact bytes but different inode do not let an older page silently
        # replace the backup selected when the recovery window first opened.
        saved = self.home / "original"
        self.source.rename(saved)
        self.source.write_bytes(saved.read_bytes())
        self.source.chmod(0o600)
        with self.assertRaises(ValueError):
            flow._change_page(first, flow._PageStep.OLDER)
        self.assertFalse(flow.recover(second, _SECOND, confirmed=True))
        self.assertFalse(self.target.exists())
        self.source.unlink()
        saved.rename(self.source)
        first = flow.inspect(self.source, self.target)
        # Destination change between explicit page clicks cannot rebind it.
        self.target.parent.rename(self.home / "saved-parent")
        self.target.parent.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            flow._change_page(first, flow._PageStep.OLDER)
        self.assertFalse(self.target.exists())

    def test_no_confirmation_or_unknown_id_writes_nothing(self):
        for value in (False, None, 1):
            self.assertFalse(self.copy(confirmed=value))
        self.assertFalse(flow.recover(self.page, "nonexistent", confirmed=True))
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def _target_with_db_bytes(self, root, total):
        target = root / "recovered-path"
        extra = total - len(os.fsencode(target / flow._MAIN))
        self.assertGreaterEqual(extra, 2)
        remaining = extra
        while remaining > 160:
            root /= "d" * 159
            remaining -= 160
        if remaining == 1:
            target = root / "recovered-patha"
        elif remaining:
            root /= "d" * (remaining - 1)
            target = root / "recovered-path"
        else:
            target = root / "recovered-path"
        target.parent.mkdir(mode=0o700, parents=True)
        self.assertEqual(len(os.fsencode(target / flow._MAIN)), total)
        return target

    def _real_sqlite_lease_path_works(self, total):
        # Independent actual database path (not the new target). Exercise a
        # write transaction using the same interpreter, no product probe.
        witness = self._target_with_db_bytes(self.home / f"witness-{total}", total)
        witness.mkdir(mode=0o700)
        lease = witness / (flow._MAIN + ".service-lock")
        try:
            with closing(sqlite3.connect(lease, isolation_level=None)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE witness(value INTEGER)")
                db.execute("INSERT INTO witness VALUES(1)")
                db.commit()
                self.assertEqual(db.execute("SELECT value FROM witness").fetchall(), [(1,)])
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_CANTOPEN:
                raise
            return False
        return True

    def test_runtime_rejects_overlong_destination_without_publishing(self):
        # A stock VFS rejects the lease path at 492 main bytes. Pick a
        # demonstrably rejected path at runtime rather than hard-coding a
        # product cutoff; standard Linux PATH_MAX permits these fixtures.
        total = next((n for n in (492, 1024, 2048, 3000)
                      if not self._real_sqlite_lease_path_works(n)), None)
        self.assertIsNotNone(total, "fixture did not reach SQLite native path refusal")
        target = self._target_with_db_bytes(self.home / "overlong", total)
        before = self.state(self.source)
        plan = flow.inspect(self.source, target)
        self.assertFalse(flow.recover(plan, _SECOND, confirmed=True))
        self.assertFalse(target.exists())
        self.assertEqual(list(target.parent.iterdir()), [])
        self.assertEqual(before, self.state(self.source))

    def test_near_lease_boundary_recovery_can_reopen_the_original_chat(self):
        total = next((n for n in (491, 480, 440, 350, 250)
                      if self._real_sqlite_lease_path_works(n)), None)
        self.assertIsNotNone(total)
        target = self._target_with_db_bytes(self.home / "near-boundary", total)
        before = self.state(self.source)
        with patch.object(flow, "_probe_recovery_path", side_effect=AssertionError("probe before consent")):
            plan = flow.inspect(self.source, target)
            self.assertFalse(flow.recover(plan, _SECOND, confirmed=False))
            self.assertFalse(flow.recover(plan, "unknown-id", confirmed=True))
        self.assertEqual(list(target.parent.iterdir()), [])
        self.assertTrue(flow.recover(plan, _SECOND, confirmed=True))
        for _ in range(2):
            service, api = self.start(target / flow._MAIN)
            try:
                self.assertEqual([r["id"] for r in api.request("/api/assistant")["threads"]], [_SECOND])
                self.assertEqual([m["id"] for m in api.request("/api/assistant/threads/" + _SECOND)["messages"]],
                                 [_MSGS[1]])
            finally:
                service.close()
        self.assertEqual(before, self.state(self.source))

    def test_changed_source_and_changed_destination_parent_are_refused(self):
        (self.source.parent / "assistant.sqlite-wal").write_text("never open")
        self.assertFalse(self.copy(confirmed=True))
        (self.source.parent / "assistant.sqlite-wal").unlink()
        copy = self.source.with_suffix(".tmp")
        copy.write_bytes(self.source.read_bytes())
        copy.chmod(0o600)
        copy.replace(self.source)
        self.assertFalse(self.copy(confirmed=True))
        self.page = flow.inspect(self.source, self.target)
        self.target.parent.rename(self.home / "old")
        self.target.parent.mkdir(mode=0o700)
        self.assertFalse(self.copy(confirmed=True))
        self.assertFalse(self.target.exists())

    def test_nonprivate_and_aliased_source_refused(self):
        self.source.chmod(0o640)
        with self.assertRaises(ValueError):
            flow.inspect(self.source, self.target)
        self.source.chmod(0o600)
        (self.home / "alias").symlink_to(self.source.parent, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            flow.inspect(self.home / "alias" / "assistant.sqlite", self.target)
        os.link(self.source, self.home / "second-name")
        with self.assertRaises(ValueError):
            flow.inspect(self.source, self.target)

    def _observe_source_opens(self, *, exchange=None):
        # Only the synthetic source leaf in this test's own private directory.
        # The child opens a nonblocking FIFO writer (never writes bytes). It
        # succeeds only if the kernel has a live data-bearing read endpoint.
        genuine = os.open
        parent = self.source.parent.stat()
        opened_fifo, exchanged = [], []
        paths = self.source, self.home / "saved-original.sqlite"
        def observed(name, flags, *args, **kwargs):
            directory = kwargs.get("dir_fd")
            source = name == flow._MAIN and directory is not None and os.path.samestat(os.fstat(directory), parent)
            proc_inode = isinstance(name, str) and name.startswith("/proc/self/fd/")
            if exchange is not None and not exchanged and ((exchange == "leaf" and source)
                    or (exchange == "pinned" and proc_inode)):
                paths[0].rename(paths[1])
                os.mkfifo(paths[0], 0o600)
                exchanged.append(True)
            fd = genuine(name, flags, *args, **kwargs)
            if ((source or proc_inode) and stat.S_ISFIFO(os.fstat(fd).st_mode)
                    and os.path.samestat(os.fstat(fd), self.source.stat()) and not flags & os.O_PATH):
                witness = r"""
import errno, os, sys
try:
    fd = os.open(sys.argv[1], os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
except OSError as exc:
    raise SystemExit(3 if exc.errno == errno.ENXIO else 4)
else:
    os.close(fd)  # no bytes written
    raise SystemExit(0)
"""
                child = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", witness, str(self.source)],
                                       capture_output=True, timeout=4)
                opened_fifo.append(child.returncode)
            return fd
        return observed, opened_fifo, exchanged

    def test_never_acquires_data_endpoint_for_selected_fifo(self):
        self.source.unlink()
        os.mkfifo(self.source, 0o600)
        observe, opened, _ = self._observe_source_opens()
        with patch.object(os, "open", new=observe), self.assertRaises(ValueError):
            flow.inspect(self.source, self.target)
        self.assertEqual(opened, [], "backup refused only after acquiring a real FIFO data-reader")
        self.assertTrue(stat.S_ISFIFO(self.source.stat().st_mode))
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_leaf_swapped_before_data_open_never_acquires_replacement_fifo(self):
        original = self.source.read_bytes()
        observe, opened, exchanged = self._observe_source_opens(exchange="leaf")
        with patch.object(os, "open", new=observe), self.assertRaises(ValueError):
            flow.inspect(self.source, self.target)
        self.assertEqual(exchanged, [True], "fixture did not exercise real replacement")
        self.assertEqual(opened, [], "backup acquisition opened the substituted FIFO for data")
        self.assertTrue(stat.S_ISFIFO(self.source.stat().st_mode))
        self.assertEqual((self.home / "saved-original.sqlite").read_bytes(), original)
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_after_inode_pin_source_replaced_no_recovery_or_fallback(self):
        original = self.source.read_bytes()
        observe, opened, exchanged = self._observe_source_opens(exchange="pinned")
        with patch.object(os, "open", new=observe):
            self.assertFalse(self.copy(confirmed=True), "pathname-only fallback recovered despite replacement")
        self.assertEqual(exchanged, [True], "did not reach pinned reader boundary")
        self.assertEqual(opened, [])
        self.assertTrue(stat.S_ISFIFO(self.source.stat().st_mode))
        self.assertEqual((self.home / "saved-original.sqlite").read_bytes(), original)
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_unavailable_inode_pin_never_falls_back_to_path_read(self):
        genuine = os.open
        parent = self.source.parent.stat()
        calls = []
        def deny(name, flags, *args, **kwargs):
            directory = kwargs.get("dir_fd")
            if name == flow._MAIN and directory is not None and os.path.samestat(os.fstat(directory), parent):
                calls.append(flags)
                if flags & os.O_PATH:
                    raise OSError("synthetic inode pin unavailable")
            return genuine(name, flags, *args, **kwargs)
        before = self.state(self.source)
        with patch.object(os, "open", new=deny):
            self.assertFalse(self.copy(confirmed=True), "path read fallback silently wrote new workspace")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0] & os.O_PATH)
        self.assertEqual(self.state(self.source), before)
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_unavailable_proc_fd_reopen_refuses_without_path_data_read(self):
        genuine = os.open
        parent = self.source.parent.stat()
        flags_seen, proc_seen = [], []
        def deny(name, flags, *args, **kwargs):
            directory = kwargs.get("dir_fd")
            if name == flow._MAIN and directory is not None and os.path.samestat(os.fstat(directory), parent):
                flags_seen.append(flags)
            if isinstance(name, str) and name.startswith("/proc/self/fd/"):
                proc_seen.append(name)
                raise OSError("synthetic proc-fd reopen unavailable")
            return genuine(name, flags, *args, **kwargs)
        before = self.state(self.source)
        with patch.object(os, "open", new=deny):
            self.assertFalse(self.copy(confirmed=True), "missing proc-fd reopen caused an unsafe fallback")
        self.assertEqual(len(proc_seen), 1)
        self.assertEqual(len(flags_seen), 1)
        self.assertTrue(flags_seen[0] & os.O_PATH)
        self.assertEqual(self.state(self.source), before)
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_collision_never_replaces_even_empty_target(self):
        publish = flow._publish
        def collide(parent, stage, target):
            self.target.mkdir(mode=0o700)
            publish(parent, stage, target)
        with patch.object(flow, "_publish", side_effect=collide):
            self.assertFalse(self.copy(confirmed=True))
        self.assertEqual(list(self.target.iterdir()), [])

    def test_source_changed_during_write_does_not_publish(self):
        save = flow._save
        def change(plan, data, check):
            (self.source.parent / "extra").write_text("new")
            save(plan, data, check)
        with patch.object(flow, "_save", side_effect=change):
            self.assertFalse(self.copy(confirmed=True))
        self.assertFalse(self.target.exists())

    def test_changed_publication_never_reports_success(self):
        publish = flow._publish
        def change(parent, stage, target):
            publish(parent, stage, target)
            with closing(sqlite3.connect(self.target / "assistant.sqlite")) as db:
                db.execute("DELETE FROM assistant_messages")
                db.commit()
        with patch.object(flow, "_publish", side_effect=change):
            self.assertFalse(self.copy(confirmed=True))
        self.assertTrue(self.target.is_dir())

    def start(self, path):
        from assistant_desktop import AssistantAPI
        from unix_launcher import _OwnedService
        from server import serve, LoopbackPortUnavailable
        service = _OwnedService(path, 0, serve, LoopbackPortUnavailable)
        service.worker.start()
        self.assertTrue(service.available.wait(5))
        self.assertIsNotNone(service.server)
        return service, AssistantAPI(service.server.server_port)

    @staticmethod
    def state(path):
        return flow._stamp(path.stat()), path.read_bytes()

    def test_current_linux_producer_then_readback_from_new_workspace(self):
        live = self.home / "live.sqlite"
        service, api = self.start(live)
        try:
            route = "/api/assistant/threads"
            a, b = (api.request(route, {"title": "同名"})["id"] for _ in range(2))
            api.request(route + "/" + a, {"text": "只在另一条"})
            expected = api.request(route + "/" + b, {"text": "取回这条"})["messages"]
        finally:
            service.close()
        before_live = self.state(live)
        fresh = self.home / "current-backup"
        fresh.mkdir(mode=0o700)
        source = fresh / "assistant.sqlite"
        with closing(sqlite3.connect(live.as_uri() + "?mode=ro", uri=True)) as orig, \
                closing(sqlite3.connect(source)) as backup:
            orig.backup(backup)
        source.chmod(0o600)
        before_backup = self.state(source)
        plan = flow.inspect(source, self.target)
        self.assertEqual({r.id for r in plan.rows}, {a, b})
        self.assertTrue(flow.recover(plan, b, confirmed=True))
        restored, api = self.start(self.target / "assistant.sqlite")
        try:
            self.assertEqual([t["id"] for t in api.request("/api/assistant")["threads"]], [b])
            self.assertEqual(api.request(route + "/" + b)["messages"], expected)
        finally:
            restored.close()
        self.assertEqual(before_live, self.state(live))
        self.assertEqual(before_backup, self.state(source))

    @staticmethod
    def walk(root):
        for child in root.winfo_children():
            yield child
            yield from PersonalRecovery.walk(child)

    @unittest.skipUnless(os.getenv("DISPLAY"), "requires real X11")
    def test_recovery_picker_reviews_whole_title_and_exact_current_row_before_write(self):
        import tkinter as tk
        from test_windows_ordinary_backup_chat_projection import _DECOY
        same = "很长的会话标题" * 13 + "最终需要核对的末尾\n下一行"
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("UPDATE assistant_threads SET title=? WHERE id IN (?,?)", (same, _SECOND, _DECOY))
            db.commit()
        before = self.state(self.source)
        plan = flow.inspect(self.source, self.target)
        root = tk.Tk()
        errors = []
        completed, pending = False, None
        def act():
            nonlocal completed, pending
            pending = None
            try:
                w = {c.winfo_name(): c for c in self.walk(root)}
                box, field, ok = w["chats"], w["selected_chat"], w["confirm"]
                # Tk can discard generated virtual events for an unmapped
                # listbox. Wait for the actual controls, not elapsed boot
                # time. The watchdog still bounds the entire interaction.
                if not all(c.winfo_viewable() for c in (box, field, ok, w["cancel"])):
                    pending = root.after(10, act)
                    return
                self.assertEqual(box.curselection(), ())
                self.assertTrue(ok.instate(["disabled"]))
                i, j = [next(i for i,r in enumerate(plan.rows) if r.id == ident) for ident in (_SECOND,_DECOY)]
                for ix, ident in ((i,_SECOND), (j,_DECOY)):
                    box.selection_clear(0, "end")
                    box.selection_set(ix)
                    box.event_generate("<<ListboxSelect>>")
                    row = plan.rows[ix]
                    self.assertTrue(box.get(ix).startswith("很长的会话标题"))
                    self.assertNotEqual(box.get(i), box.get(j))
                    self.assertNotIn(ident, box.get(ix))
                    self.assertEqual(field.cget("state"), "disabled")
                    detail = field.get("1.0", "end-1c")
                    self.assertIn(flow._label(same), detail)
                    self.assertIn(row.created_at, detail)
                    self.assertIn(ident, detail)
                    self.assertNotIn("只在第二条里", detail)
                # A selection change whose event has not arrived cannot act on an earlier review.
                box.selection_clear(0, "end")
                box.selection_set(i)
                ok.invoke()
                self.assertTrue(ok.instate(["disabled"]))
                completed = True
                w["cancel"].invoke()
            except BaseException as exc:
                errors.append(exc)
                root.quit()
        pending = root.after_idle(act)
        timer = root.after(3000, root.quit)
        try:
            with patch.object(flow, "_image", side_effect=AssertionError("selection re-read backup")):
                self.assertIsNone(flow.select(root, plan))
            if errors:
                raise errors[0]
            self.assertTrue(completed, "recovery picker never completed the visible-row checks")
        finally:
            if pending is not None:
                root.after_cancel(pending)
            root.after_cancel(timer)
            root.destroy()
        self.assertFalse(self.target.exists())
        self.assertEqual(before, self.state(self.source))

    @unittest.skipUnless(os.getenv("DISPLAY"), "requires real X11")
    def test_long_source_and_destination_keep_exact_review_and_choice_reachable(self):
        import tkinter as tk
        src = self.home / "backup" / Path(*[
            ("long-directory-chunk-" + str(i)) * 8 for i in range(16)]) / "assistant.sqlite"
        dst = self.home / "output" / Path(*[
            ("long-target-chunk-" + str(i)) * 8 for i in range(2)]) / "recovered-weekend"
        for path in (src.parent, dst.parent):
            path.mkdir(parents=True, mode=0o700)
        src.write_bytes(self.source.read_bytes())
        src.chmod(0o600)
        before = self.state(src)
        plan = flow.inspect(src, dst)
        index = next(i for i, row in enumerate(plan.rows) if row.id == _SECOND)
        root = tk.Tk()
        root.geometry("680x440")
        done, errors = [], []
        def drive():
            try:
                root.update_idletasks()
                widgets = {w.winfo_name(): w for w in self.walk(root)}
                # No hidden/one-pixel controls: the real short window must
                # admit the visible selection and both final actions.
                box, field, ok, cancel = (widgets[k] for k in
                                           ("chats", "selected_chat", "confirm", "cancel"))
                for item in (box, field, ok, cancel):
                    self.assertTrue(item.winfo_viewable(), item.winfo_name())
                    self.assertGreater(item.winfo_height(), 18)
                    self.assertLessEqual(item.winfo_rooty() + item.winfo_height(),
                                         root.winfo_rooty() + root.winfo_height())
                paths = widgets["recovery_paths"]
                self.assertEqual(paths.cget("state"), "disabled")
                self.assertEqual(paths.get("1.0", "end-1c"),
                                 f"只读备份：{src}\n新工作区：{dst}")
                paths.see("end")
                root.update_idletasks()
                self.assertEqual(paths.yview()[1], 1.0)
                self.assertTrue(ok.instate(["disabled"]))
                self.assertEqual(box.curselection(), ())
                box.see(index)
                root.update_idletasks()
                _, y, _, h = box.bbox(index)
                self.assertLessEqual(y + h, box.winfo_height())
                box.event_generate("<ButtonPress-1>", x=8, y=y + h//2)
                box.event_generate("<ButtonRelease-1>", x=8, y=y + h//2)
                root.update()
                self.assertEqual(box.curselection(), (index,))
                self.assertIn(_SECOND, field.get("1.0", "end-1c"))
                self.assertFalse(ok.instate(["disabled"]))
                done.append(True)
                ok.invoke()
            except BaseException as exc:
                errors.append(exc)
                root.quit()
        driver = root.after(100, drive)
        watchdog = root.after(3000, root.quit)
        try:
            chosen = flow.select(root, plan)
            if errors:
                raise errors[0]
            self.assertEqual(done, [True])
            self.assertEqual(chosen, _SECOND)
        finally:
            root.after_cancel(driver)
            root.after_cancel(watchdog)
            root.destroy()
        self.assertFalse(dst.exists(), "picker must not write while reviewing")
        self.assertTrue(flow.recover(plan, chosen, confirmed=True))
        with closing(sqlite3.connect((dst / "assistant.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT id FROM assistant_threads").fetchall(), [(_SECOND,)])
        for _ in range(2):
            service, api = self.start(dst / "assistant.sqlite")
            try:
                self.assertEqual([row["id"] for row in api.request("/api/assistant")["threads"]], [_SECOND])
                self.assertEqual([m["id"] for m in api.request("/api/assistant/threads/" + _SECOND)["messages"]],
                                 [_MSGS[1]])
            finally:
                service.close()
        self.assertEqual(before, self.state(src))

    @unittest.skipUnless(os.getenv("DISPLAY"), "requires real X11")
    def test_tk_selection_then_two_offline_service_lifetimes(self):
        import gc
        import tkinter as tk
        from weakref import ref
        original_tk = tk.Tk
        row = next(i for i, r in enumerate(self.page.rows) if r.id == _SECOND)
        source_before = self.state(self.source)
        choices, errors, owners, notices = [], [], [], []
        def make_root():
            win = original_tk()
            owners.append(ref(win))
            pending = None
            def choose():
                nonlocal pending
                pending = None
                try:
                    items = {x.winfo_name(): x for x in self.walk(win)}
                    box, button = items["chats"], items["confirm"]
                    if not all(c.winfo_viewable() for c in (box, button, items["selected_chat"])):
                        pending = win.after(10, choose)
                        return
                    self.assertTrue(button.instate(["disabled"]))
                    self.assertEqual(box.curselection(), ())
                    self.assertTrue(box.get(row).startswith(_TITLE))
                    self.assertNotIn(_SECOND, box.get(row))
                    box.see(row)
                    win.update_idletasks()
                    _, y, _, h = box.bbox(row)
                    box.focus_force()
                    box.event_generate("<ButtonPress-1>", x=8, y=y+h//2)
                    box.event_generate("<ButtonRelease-1>", x=8, y=y+h//2)
                    win.update()
                    self.assertFalse(button.instate(["disabled"]))
                    detail = items["selected_chat"].get("1.0", "end-1c")
                    self.assertIn(_SECOND, detail)
                    self.assertIn(_TITLE, detail)
                    self.assertIn(self.page.rows[row].created_at, detail)
                    self.assertIn("1 条", detail)
                    choices.append(box.get(row))
                    button.invoke()
                except BaseException as e:
                    errors.append(str(e))
                    win.quit()
                finally:
                    # quit leaves the Tcl event loop, not its pending timers.
                    # Do not leave a stale command for the next test's Tk root.
                    # Keep the deadline armed while waiting for Map.
                    if pending is None:
                        win.after_cancel(watchdog)
            def expire():
                nonlocal pending
                if pending is not None:
                    win.after_cancel(pending)
                    pending = None
                win.quit()
            watchdog = win.after(3000, expire)
            pending = win.after_idle(choose)
            return win
        # The fixture needs the notices, not mock call records containing a
        # strong parent=root reference after the owning thread destroys it.
        with patch("tkinter.Tk", new=make_root), \
                patch("tkinter.messagebox.askokcancel", new=lambda *a, **kw: True), \
                patch("tkinter.messagebox.showinfo", new=lambda *a, **kw: notices.append("done")), \
                patch("tkinter.messagebox.showerror", new=lambda *a, **kw: notices.append("fail")):
            try:
                self.assertEqual(flow.main(["--backup", str(self.source), "--new-workspace", str(self.target)]), 0)
            finally:
                gc.collect()
        self.assertTrue(all(owner() is None for owner in owners), "recovery fixture retained its Tk root")
        self.assertEqual(errors, [])
        self.assertEqual((len(choices), notices), (1, ["done"]))
        db = self.target / "assistant.sqlite"
        self.assertEqual((self.target.stat().st_mode & 0o777, db.stat().st_mode & 0o777), (0o700, 0o600))
        with closing(sqlite3.connect(db)) as check:
            for typ, name, _, _ in flow.V3:
                if typ == "table" and name not in ("assistant_threads", "assistant_messages"):
                    self.assertEqual(check.execute(f"SELECT count(*) FROM main.{name}").fetchone(), (0,))
        expected = None
        for turn in range(2):
            service, api = self.start(db)
            try:
                route = "/api/assistant/threads/" + _SECOND
                overview = api.request("/api/assistant")
                self.assertFalse(overview["model_enabled"])
                self.assertEqual([t["id"] for t in overview["threads"]], [_SECOND])
                messages = api.request(route)["messages"]
                if turn == 0:
                    self.assertEqual([m["id"] for m in messages], [_MSGS[1]])
                    expected = api.request(route, {"text": "继续恢复后的同一段聊天"})["messages"]
                else:
                    self.assertEqual(messages, expected)
            finally:
                service.close()
        self.assertEqual(source_before, self.state(self.source))
