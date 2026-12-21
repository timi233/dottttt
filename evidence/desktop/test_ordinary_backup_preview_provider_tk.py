"""Real standalone widgets and executor; only injected synthetic backups."""
from concurrent.futures import ThreadPoolExecutor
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
