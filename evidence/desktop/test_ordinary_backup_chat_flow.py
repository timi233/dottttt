"""Named synthetic native Tk test; does not call any native backup reader."""
from dataclasses import replace
from threading import Thread
from time import monotonic, sleep
import gc
import tkinter as tk
import unittest

from windows_ordinary_backup_chat_catalog import _ChatCatalog, _ChatCatalogRow
from windows_ordinary_backup_chat_flow import BackupChatFlow
from windows_ordinary_backup_chat_projection import _ChatMessage, _ChatProjection, _ChatThread
from windows_ordinary_backup_preflight import _SelectedSnapshotBinding


A, B = "a" * 32, "b" * 32
T = "2026-01-01T00:00:00.000000+00:00"


def page(leaf):
    binding = _SelectedSnapshotBinding(leaf, "synthetic", (), (), (), (), 1, bytes(32))
    return _ChatCatalog((_ChatCatalogRow(A, "同名", T, 1), _ChatCatalogRow(B, "同名", T, 1)), False, binding)


def projection(ident, body):
    msg = _ChatMessage(1, "1" * 32, ident, "user", body, T)
    return _ChatProjection((_ChatThread(1, ident, "同名", T),), (msg,))


class ControlledScheduler:
    def __init__(self):
        self.waiting = {}

    def after_idle(self, f):
        key = object()
        self.waiting[key] = f
        return key

    def after_cancel(self, key):
        self.waiting.pop(key)

    def pop(self):
        _, task = self.waiting.popitem()
        return task


class BackupChatFlowTk(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.errors = []
        self.root.report_callback_exception = lambda _, exc, __: self.errors.append(repr(exc))
        self.editor = tk.Entry(self.root)
        self.editor.insert(0, "别动原来的草稿")
        self.editor.pack()
        self.root.update()
        self.catalogs, self.reveals = [], []
        self.flow = None

    def mount(self, scheduler=None):
        def read_catalog(leaf, *, confirmed, done):
            self.catalogs.append((leaf, confirmed, done))

        def read_chat(catalog, ident, *, confirmed, done):
            self.reveals.append((catalog, ident, confirmed, done))

        self.flow = BackupChatFlow(self.root, read_catalog=read_catalog, read_chat=read_chat, scheduler=scheduler)
        self.flow.window.geometry("390x260+0+0")
        self.root.update()
        self.flow.window.focus_force()
        self.flow.action.focus_set()
        self.root.update()
        return self.flow

    def tearDown(self):
        try:
            self.assertEqual(self.editor.get(), "别动原来的草稿")
            self.assertEqual(self.errors, [])
        finally:
            if self.flow is not None:
                self.flow.close()
            self.root.destroy()
            del self.root.report_callback_exception
            self.flow = self.editor = self.root = None
            gc.collect()

    def key(self, sequence):
        widget = self.root.focus_get()
        self.assertIsNotNone(widget)
        widget.event_generate(sequence, when="tail")
        self.root.update()

    def wait(self, predicate):
        deadline = monotonic() + 2
        while monotonic() < deadline:
            self.root.update()
            if predicate():
                return
            sleep(.005)
        self.fail("expected visible Tk state not reached")

    def test_two_confirmations_and_native_keys_open_only_exact_same_title_row(self):
        v = self.mount()
        v.offer("backup-a")
        self.assertEqual(self.catalogs, [])
        self.assertEqual(self.reveals, [])
        self.assertEqual(v.tree.get_children(), ())
        self.assertIn("只读，未恢复", v.heading["text"])
        self.key("<Return>")
        self.assertEqual(len(self.catalogs), 1)
        self.assertEqual(self.catalogs[0][:2], ("backup-a", True))
        chosen = page("backup-a")
        self.catalogs[0][-1](chosen)
        self.wait(lambda: self.root.focus_get() is v.tree)
        self.assertEqual(v.tree.get_children(), (A, B))
        self.assertEqual(v.tree.set(A, "title"), v.tree.set(B, "title"))
        self.assertEqual(self.reveals, [])
        self.key("<Down>")
        self.assertEqual(v.tree.selection(), (B,))
        self.key("<Return>")
        self.assertEqual(len(self.reveals), 1)
        self.assertIs(self.reveals[0][0], chosen)
        self.assertEqual(self.reveals[0][1:3], (B, True))
        self.assertIsNone(v.preview)
        self.reveals[0][-1](projection(B, '<b>只属于 B</b>\n[set ::bad 1]'))
        self.wait(lambda: v.preview is not None and v.preview.text.winfo_viewable()
                  and self.root.focus_get() is v.preview.text)
        contents = v.preview.text.get("1.0", "end-1c")
        self.assertIn("<b>只属于 B</b>\n[set ::bad 1]", contents)
        self.assertEqual(str(v.preview.text["state"]), "disabled")
        self.assertIn("只读，未恢复", v.preview.heading["text"])
        old = v.preview
        v.offer("backup-b")
        self.assertTrue(old.closed)
        self.assertIsNone(v.preview)
        self.assertEqual(v.tree.get_children(), ())
        self.reveals[0][-1](projection(B, "旧内容不应回来"))
        self.assertIsNone(v.preview)

    def test_changing_same_title_row_retires_reveal_even_after_return_to_original(self):
        v = self.mount()
        v.offer("backup-a")
        v.action.invoke()
        self.wait(lambda: len(self.catalogs) == 1)
        catalog = page("backup-a")
        self.catalogs[0][-1](catalog)
        self.wait(lambda: self.root.focus_get() is v.tree)
        self.key("<Return>")
        self.assertEqual([entry[1] for entry in self.reveals], [A])
        delayed_a = self.reveals[0][-1]
        self.key("<Down>")
        self.assertEqual(v.tree.selection(), (B,))
        self.key("<Up>")
        self.assertEqual(v.tree.selection(), (A,))
        # A new visit to A is not the previous confirmation of A.
        delayed_a(projection(A, "旧的 A 正文不应显示"))
        self.assertIsNone(v.preview)
        self.assertEqual(v.tree.get_children(), (A, B))
        self.assertEqual(self.root.focus_get(), v.tree)
        self.key("<Down>")
        self.key("<Return>")
        self.assertEqual([entry[1] for entry in self.reveals], [A, B])
        self.reveals[-1][-1](projection(B, "重新确认的 B 正文"))
        self.wait(lambda: v.preview is not None and v.preview.text.winfo_viewable())
        self.assertIn("重新确认的 B 正文", v.preview.text.get("1.0", "end-1c"))
        self.assertNotIn("旧的 A", v.preview.text.get("1.0", "end-1c"))
        old = v.preview
        v.tree.selection_set(A)
        self.root.update()
        self.assertTrue(old.closed)
        self.assertIsNone(v.preview)
        self.assertEqual([entry[1] for entry in self.reveals], [A, B])

    def test_reselection_before_queued_dispatch_and_before_event_delivery(self):
        sched = ControlledScheduler()
        v = self.mount(sched)
        v.offer("backup-a")
        v.action.invoke()
        sched.pop()()
        self.catalogs[0][-1](page("backup-a"))
        self.root.update()
        v.action.invoke()  # A consented; selection changes before the idle read.
        v.tree.selection_set(B)
        sched.pop()()  # Even before <<TreeviewSelect>> has been delivered.
        self.assertEqual(self.reveals, [])
        self.assertIsNone(v.preview)
        self.assertEqual(v.tree.selection(), (B,))
        self.root.update()
        v.action.invoke()
        sched.pop()()
        self.assertEqual([entry[1] for entry in self.reveals], [B])
        v.tree.selection_set(A)
        self.reveals[-1][-1](None)  # Stale B failure before Tk delivers selection event.
        self.root.update()
        self.assertEqual(v.tree.get_children(), (A, B))
        self.assertEqual(v.tree.selection(), (A,))
        self.assertFalse(v.action.instate(["disabled"]))
        self.assertIsNone(v.preview)
        self.assertEqual(len(self.catalogs), 1)

    def test_pending_wrong_source_cancelled_dispatch_late_wrong_thread_and_failure(self):
        sched = ControlledScheduler()
        v = self.mount(sched)
        v.offer("backup-a")
        v.action.invoke()
        stale = next(iter(sched.waiting.values()))
        v.offer("backup-b")
        self.assertEqual(sched.waiting, {})
        stale()
        self.assertEqual(self.catalogs, [])
        v.action.invoke()
        sched.pop()()
        wrong_source = self.catalogs[-1][-1]
        wrong_source(page("backup-a"))
        self.assertEqual(v.tree.get_children(), ())
        self.assertIn("重新确认", v.note["text"])
        wrong_source(page("backup-b"))
        self.assertEqual(v.tree.get_children(), ())

        v.action.invoke()
        sched.pop()()
        done = self.catalogs[-1][-1]
        wrong_thread = Thread(target=done, args=(page("backup-b"),))
        wrong_thread.start()
        wrong_thread.join()
        self.assertEqual(v.tree.get_children(), ())
        done(page("backup-b"))
        self.assertEqual(v.tree.get_children(), (A, B))
        v.action.invoke()
        sched.pop()()
        selected = self.reveals[-1][-1]
        self.assertEqual(self.reveals[-1][1], A)
        selected(projection(B, "不是所选会话"))
        self.assertIsNone(v.preview)
        self.assertEqual(v.tree.get_children(), ())
        self.assertIn("重新查看目录", v.note["text"])
        selected(projection(A, "重复回执"))
        self.assertIsNone(v.preview)

    def test_late_catalog_and_reveal_across_a_b_and_close(self):
        sched = ControlledScheduler()
        v = self.mount(sched)
        v.offer("backup-a")
        v.action.invoke()
        sched.pop()()
        first_catalog = self.catalogs[-1][-1]
        v.offer("backup-b")
        v.action.invoke()
        sched.pop()()
        current_catalog = self.catalogs[-1][-1]
        first_catalog(page("backup-a"))
        self.assertEqual(v.tree.get_children(), ())
        current_catalog(page("backup-b"))
        self.assertEqual(v.tree.get_children(), (A, B))
        v.action.invoke()
        sched.pop()()
        old_reveal = self.reveals[-1][-1]

        v.offer("backup-a")
        v.action.invoke()
        sched.pop()()
        self.catalogs[-1][-1](page("backup-a"))
        v.action.invoke()
        sched.pop()()
        current_reveal = self.reveals[-1][-1]
        old_reveal(projection(A, "虽同 ID 但来自旧备份"))
        self.assertIsNone(v.preview)
        self.root.tk.call(v.window.protocol("WM_DELETE_WINDOW"))
        current_reveal(projection(A, "已关闭，不接收"))
        self.assertTrue(v.closed)
        self.assertIsNone(v.preview)

    def test_empty_and_bounded_catalog_without_body_or_cap_overflow(self):
        v = self.mount()
        v.offer("backup-a")
        v.action.invoke()
        self.wait(lambda: len(self.catalogs) == 1)
        self.catalogs[-1][-1](replace(page("backup-a"), rows=()))
        self.assertIn("没有会话", v.note["text"])
        v.offer("backup-a")
        v.action.invoke()
        self.wait(lambda: len(self.catalogs) == 2)
        sample = page("backup-a")
        rows = tuple(replace(sample.rows[0], id=f"{index:032x}") for index in range(16))
        self.catalogs[-1][-1](replace(sample, rows=rows, has_more=True))
        self.assertEqual(len(v.tree.get_children()), 16)
        self.assertIn("最近 16 段", v.note["text"])
        self.assertEqual(self.reveals, [])
        v.offer("backup-a")
        v.action.invoke()
        self.wait(lambda: len(self.catalogs) == 3)
        self.catalogs[-1][-1](replace(sample, rows=rows + (sample.rows[0],), has_more=True))
        self.assertEqual(v.tree.get_children(), ())
        self.assertIsNone(v.preview)


if __name__ == "__main__":
    unittest.main()
