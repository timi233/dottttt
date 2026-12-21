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
from unittest.mock import patch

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

    def key(self, seq):
        focused = self.root.focus_get()
        self.assertIsNotNone(focused)
        focused.event_generate(seq, when="tail")
        self.root.update()

    def test_keyboard_dismiss_after_replacing_busy_backup_returns_to_confirmed_row(self):
        # Two different read-only files deliberately share all row IDs and titles.
        folder = Path(self.enterContext(TemporaryDirectory()))
        copies = {leaf: folder / (leaf + ".sqlite") for leaf in ("backup-a", "backup-b")}
        for leaf, copy in copies.items():
            with closing(sqlite3.connect(copy)) as db:
                db.execute("CREATE TABLE chats(id TEXT PRIMARY KEY, title TEXT, body TEXT)")
                db.executemany("INSERT INTO chats VALUES(?,?,?)",
                               [(ident, "同名", leaf + "/" + ident) for ident in (A, B)])
                db.commit()
        original = {p: p.read_bytes() for p in copies.values()}
        calls = []
        def catalog(leaf, *, confirmed):
            self.assertIs(confirmed, True)
            calls.append((leaf, None))
            with closing(sqlite3.connect(copies[leaf].as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("SELECT id,title FROM chats ORDER BY id").fetchall()
            shape = page(leaf)
            return replace(shape, rows=tuple(replace(item, id=i, title=t) for item, (i, t) in zip(shape.rows, rows)))
        def reveal(chosen, ident, *, confirmed):
            self.assertIs(confirmed, True)
            leaf = chosen._binding.leaf
            calls.append((leaf, ident))
            with closing(sqlite3.connect(copies[leaf].as_uri() + "?mode=ro", uri=True)) as db:
                text, = db.execute("SELECT body FROM chats WHERE id=?", (ident,)).fetchone()
            if leaf == "backup-a":
                self.started.set()
                if not self.release.wait(3):
                    raise AssertionError("fixture read not released")
            return projection(ident, text)

        self.view.close()
        v = create_standalone_preview(self.root, self.pool, catalog_reader=catalog, chat_reader=reveal)
        self.addCleanup(v.close)
        v.offer("backup-a")
        self.root.update()
        v.window.focus_force()  # Establish only the test's own X11 window.
        v.action.focus_set()
        self.root.update()
        self.key("<Return>")
        self.wait(lambda: self.root.focus_get() is v.tree)
        self.key("<Down>")
        self.key("<Return>")
        self.wait(self.started.is_set)
        v.offer("backup-b")
        self.root.update()
        self.assertEqual(v.tree.selection(), ())
        self.assertEqual(calls, [("backup-a", None), ("backup-a", B)])
        self.assertIsNone(v.preview)
        # A replacement is neither catalog nor chat consent. Tab to the visible
        # catalog button before explicitly reading. Same original ID is insufficient.
        for _ in range(5):
            if self.root.focus_get() is v.action:
                break
            self.key("<Tab>")
        self.assertIs(self.root.focus_get(), v.action)
        self.key("<Return>")
        self.release.set()
        self.wait(lambda: v.tree.get_children() == (A, B) and self.root.focus_get() is v.tree)
        self.assertEqual(v.tree.set(A, "title"), v.tree.set(B, "title"))
        self.assertIsNone(v.preview)
        self.assertEqual(calls[-1], ("backup-b", None))
        self.key("<Down>")
        self.assertEqual(v.tree.selection(), (B,))
        self.key("<Return>")
        self.wait(lambda: v.preview and self.root.focus_get() is v.preview.text)
        self.assertIn("backup-b/" + B, v.preview.text.get("1.0", "end"))
        self.assertNotIn("backup-a", v.preview.text.get("1.0", "end"))
        child = v.preview
        prior_view = v.tree.yview()
        self.key("<Escape>")  # Back within the preview, not a catalog/body read.
        self.assertIs(self.root.focus_get(), child.tree)
        self.key("<Escape>")  # Dismiss the child; don't require a mouse to continue.
        self.assertTrue(child.closed)
        self.assertIs(self.root.focus_get(), v.tree)
        self.assertFalse(v.closed)
        self.assertEqual(v.tree.selection(), (B,))
        self.assertEqual(v.tree.yview(), prior_view)
        self.key("<Up>")
        self.assertEqual(v.tree.selection(), (A,))
        self.assertIsNone(v.preview)
        self.assertEqual(calls, [("backup-a", None), ("backup-a", B), ("backup-b", None), ("backup-b", B)])
        self.assertEqual(set(folder.iterdir()), set(original))
        self.assertTrue(all(path.read_bytes() == data for path, data in original.items()))
        self.assertEqual(self.errors, [])

    def test_dismiss_does_not_steal_editor_focus_or_restore_a_different_row(self):
        v = self.view
        editor = tk.Entry(self.root)
        editor.insert(0, "保留光标")
        editor.pack()
        v.offer("backup-a")
        self.root.update()
        v.window.focus_force()
        v.action.focus_set()
        self.root.update()
        self.key("<Return>")
        self.wait(lambda: self.root.focus_get() is v.tree)
        self.release.set()
        self.key("<Return>")
        self.wait(lambda: v.preview and self.root.focus_get() is v.preview.text)
        child = v.preview
        # Window-manager close can be delivered without the preview owning focus.
        editor.focus_force()
        self.root.update()
        self.assertIs(self.root.focus_get(), editor)
        self.root.tk.call(child.window.protocol("WM_DELETE_WINDOW"))
        self.root.update()
        self.assertIs(self.root.focus_get(), editor)
        self.assertEqual(editor.get(), "保留光标")
        self.assertIsNone(v.preview)
        v.tree.focus_force()
        self.root.update()
        self.key("<Return>")
        self.wait(lambda: v.preview and self.root.focus_get() is v.preview.text)
        child = v.preview
        # Row change is live but its virtual event has not reached the owner yet.
        v.tree.selection_set(B)
        with patch.object(v.tree, "focus_set", wraps=v.tree.focus_set) as refocus:
            child.dismiss.invoke()
            refocus.assert_not_called()
        self.root.update()
        self.assertTrue(child.closed)
        self.assertIsNone(v.preview)
        self.assertEqual(v.tree.selection(), (B,))
        self.assertEqual([(c[0], c[1]) for c in self.calls[1:]], [("backup-a", A), ("backup-a", A)])
        self.assertEqual(self.errors, [])
