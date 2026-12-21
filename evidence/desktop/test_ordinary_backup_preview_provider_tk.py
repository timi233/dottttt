"""Real standalone widgets and executor; only injected synthetic backups."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic, sleep
import tkinter as tk
from unittest import TestCase

from evidence.desktop.test_ordinary_backup_chat_flow import A, B, page, projection
from windows_ordinary_backup_preview_provider import create_standalone_preview


class NativeTkProvider(TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.update()
        self.errors = []
        self.root.report_callback_exception = lambda _, exc, __: self.errors.append(str(exc))
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.started, self.release = Event(), Event()
        self.addCleanup(self.release.set)
        self.calls = []
        self.owner = get_ident()
        def catalog(leaf, *, confirmed):
            self.calls.append((leaf, confirmed, get_ident()))
            return page(leaf)
        def reveal(catalog, ident, *, confirmed):
            self.calls.append((catalog._binding.leaf, ident, confirmed, get_ident()))
            self.started.set()
            if not self.release.wait(3):
                raise AssertionError("test never released worker")
            return projection(ident, f"{catalog._binding.leaf}: 仅限 {ident}")
        self.view = create_standalone_preview(self.root, self.pool, catalog_reader=catalog, chat_reader=reveal)
        self.addCleanup(self.view.close)

    def wait(self, when):
        end = monotonic() + 2
        while monotonic() < end:
            self.root.update()
            if when():
                return
            sleep(.003)
        self.fail("expected Tk state not reached")

    def test_real_worker_yields_to_ui_and_old_reveal_never_reaches_reselected_window(self):
        v = self.view
        v.offer("backup-a")
        self.assertEqual(self.calls, [])
        v.action.invoke()
        self.wait(lambda: v.tree.get_children() == (A, B))
        self.assertEqual(len(self.calls), 1)
        v.tree.selection_set(B)
        v.action.invoke()
        self.wait(self.started.is_set)
        self.assertIsNone(v.preview)
        # The event loop remains live while the selected chat's read is held.
        tick = []
        self.root.after(0, lambda: tick.append(get_ident()))
        self.wait(lambda: bool(tick))
        self.assertEqual(tick, [self.owner])
        v.offer("backup-b")
        v.action.invoke()
        self.root.update()
        self.assertEqual(len(self.calls), 2)
        self.release.set()
        self.wait(lambda: v.tree.get_children() == (A, B))
        self.assertIsNone(v.preview)
        self.assertEqual([r[0] for r in self.calls], ["backup-a", "backup-a", "backup-b"])
        v.tree.selection_set(B)
        v.action.invoke()
        self.wait(lambda: v.preview is not None)
        body = v.preview.text.get("1.0", "end-1c")
        self.assertIn(f"backup-b: 仅限 {B}", body)
        self.assertNotIn("backup-a:", body)
        self.assertEqual(str(v.preview.text["state"]), "disabled")
        self.assertTrue(all(r[-1] != self.owner for r in self.calls))
        self.assertEqual(self.errors, [])

    def test_row_change_in_same_catalog_ignores_late_body_and_requires_fresh_consent(self):
        # A real worker reads a disposable SQLite copy through a read-only URI.
        # This is not the Windows backup reader or a restoration test.
        folder = self.enterContext(TemporaryDirectory())
        copy = Path(folder) / "synthetic.sqlite"
        with closing(sqlite3.connect(copy)) as db:
            db.execute("CREATE TABLE chats(id TEXT PRIMARY KEY, title TEXT, body TEXT)")
            db.executemany("INSERT INTO chats VALUES(?,?,?)",
                           [(A, "同名", "只给 A 的正文"), (B, "同名", "只给 B 的正文")])
            db.commit()
        initial = copy.read_bytes()
        uri = copy.as_uri() + "?mode=ro"
        read_ids = []
        def catalog(leaf, *, confirmed):
            shape = page(leaf)
            with closing(sqlite3.connect(uri, uri=True)) as db:
                records = db.execute("SELECT id,title FROM chats ORDER BY id").fetchall()
            return replace(shape, rows=tuple(replace(row, id=ident, title=title)
                                              for row, (ident, title) in zip(shape.rows, records)))
        def reveal(chosen, ident, *, confirmed):
            self.assertTrue(confirmed)
            read_ids.append(ident)
            with closing(sqlite3.connect(uri, uri=True)) as db:
                body, = db.execute("SELECT body FROM chats WHERE id=?", (ident,)).fetchone()
            if ident == A:
                self.started.set()
                if not self.release.wait(3):
                    raise AssertionError("test did not release first reader")
            return projection(ident, body)
        self.view.close()
        v = create_standalone_preview(self.root, self.pool, catalog_reader=catalog, chat_reader=reveal)
        self.addCleanup(v.close)
        v.offer("backup-a")
        v.action.invoke()
        self.wait(lambda: v.tree.get_children() == (A, B))
        self.assertEqual(v.tree.set(A, "title"), v.tree.set(B, "title"))
        self.assertEqual(v.tree.selection(), (A,))
        v.action.invoke()
        self.wait(self.started.is_set)
        v.tree.selection_set(B)
        self.root.update()
        self.assertEqual(v.tree.selection(), (B,))
        self.release.set()
        self.wait(lambda: not v.action.instate(["disabled"]))
        self.assertIsNone(v.preview)
        self.assertEqual(read_ids, [A])
        v.action.invoke()
        self.wait(lambda: v.preview is not None)
        body = v.preview.text.get("1.0", "end-1c")
        self.assertIn("只给 B 的正文", body)
        self.assertNotIn("只给 A 的正文", body)
        self.assertEqual(read_ids, [A, B])
        self.assertEqual(copy.read_bytes(), initial)
        self.assertEqual(list(copy.parent.iterdir()), [copy])
        self.assertEqual(self.errors, [])
