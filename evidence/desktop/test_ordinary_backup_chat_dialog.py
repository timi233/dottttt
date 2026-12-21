"""Named real-Tk suite; use a disposable display. No reads, files or workers."""
import gc
from time import monotonic, sleep
import tkinter as tk
import unittest
from dataclasses import replace

from windows_ordinary_backup_chat_dialog import BackupChatDialog
from windows_ordinary_backup_chat_projection import _ChatMessage, _ChatProjection, _ChatThread


A, B = "a" * 32, "b" * 32
T = "2026-01-01T00:00:00.000000+00:00"
LITERAL = '<a href="https://invalid/">open</a>\n[set ::dialog_evaluated 1] $name\x1b\u202e'
ROWS = _ChatProjection(
    (_ChatThread(1, A, "周末", T), _ChatThread(2, B, "周末", T)),
    (_ChatMessage(1, "1" * 32, A, "user", "只属于原会话", T),
     _ChatMessage(2, "2" * 32, B, "assistant", LITERAL, T)))


class NativeBackupChatDialog(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.errors = []
        self.root.report_callback_exception = lambda _, exc, _tb: self.errors.append(repr(exc))
        self.editor = tk.Text(self.root)
        self.editor.insert("1.0", "编辑中的原稿")
        self.editor.pack()
        self.root.update()
        self.dialog = BackupChatDialog(self.root)
        self.root.update()
        self.dialog.window.focus_force()
        self.root.update()
        self.root.tk.call("set", "::dialog_evaluated", "0")

    def tearDown(self):
        try:
            self.assertEqual(self.errors, [])
            self.assertEqual(self.editor.get("1.0", "end-1c"), "编辑中的原稿")
            self.assertEqual(self.root.tk.call("set", "::dialog_evaluated"), "0")
        finally:
            self.dialog.close()
            self.root.update()
            self.root.destroy()
            del self.root.report_callback_exception
            self.root = self.dialog = self.editor = None
            gc.collect()

    def until(self, predicate):
        until = monotonic() + 2
        while monotonic() < until:
            self.root.update()
            if predicate():
                return
            sleep(.003)
        self.fail("native dialog did not reach requested visible state")

    def key(self, sequence):
        focus = self.root.focus_get()
        self.assertIsNotNone(focus)
        focus.event_generate(sequence, when="tail")
        self.root.update()

    def prepare(self):
        t = self.dialog.begin("backup-one", (B, A), confirmed=True)
        self.assertTrue(self.dialog.finish(t, ROWS))
        self.until(lambda: self.dialog.tree.winfo_viewable())
        return t

    def test_keyboard_same_title_back_and_close_keep_exact_row_and_owner(self):
        d = self.dialog
        t = self.prepare()
        self.assertEqual(d.heading["text"], "聊天备份预览（只读，未恢复）")
        self.assertEqual(d.tree.get_children(), (A, B))
        self.assertEqual(d.tree.set(A, "title"), d.tree.set(B, "title"))
        self.assertNotEqual(d.tree.set(A, "detail"), d.tree.set(B, "detail"))
        self.assertIsNone(d.text)
        self.until(lambda: self.root.focus_get() is d.tree)
        self.key("<Down>")
        self.assertEqual(d.tree.selection(), (B,))
        self.key("<Return>")
        self.until(lambda: d.text is not None and d.text.winfo_viewable() and self.root.focus_get() is d.text)
        expected = LITERAL.replace("\x1b", "⟨U+001B⟩").replace("\u202e", "⟨U+202E⟩")
        self.assertEqual(d.text.get("1.0", "end-1c"), "助手  ·  2026-01-01 00:00 UTC\n" + expected + "\n")
        self.assertEqual(str(d.text["state"]), "disabled")
        self.assertEqual(d.text.tag_names("2.0"), ("message",))
        self.assertEqual(d.text.tag_names("1.0"), ("speaker",))
        self.key("<Tab>")
        self.assertIn(self.root.focus_get(), (d.action, d.dismiss))
        self.key("<Escape>")
        self.until(lambda: d.tree is not None and self.root.focus_get() is d.tree)
        self.assertEqual(d.tree.selection(), (B,))
        self.assertIsNone(d.text)
        self.key("<Up>")
        self.key("<Return>")
        self.until(lambda: d.text is not None and d.text.winfo_viewable())
        self.assertIn("只属于原会话", d.text.get("1.0", "end"))
        self.assertNotIn("https:", d.text.get("1.0", "end"))
        self.key("<Escape>")
        self.key("<Escape>")
        self.assertTrue(d.closed)
        self.assertFalse(d.finish(t, ROWS))
        self.assertTrue(self.editor.winfo_viewable())

    def test_reselection_drops_visible_text_and_stale_input_even_same_ids(self):
        d = self.dialog
        t = self.prepare()
        old_tree = d.tree
        d.tree.event_generate("<Return>")
        self.until(lambda: d.text is not None and d.text.winfo_viewable())
        old_text = d.text
        newer = d.begin("backup-two", (B, A), confirmed=True)
        self.assertFalse(old_text.winfo_exists())
        self.assertFalse(old_tree.winfo_exists())
        self.assertIsNone(d.text)
        self.assertIsNone(d.tree)
        self.assertFalse(d.finish(t, ROWS))
        self.assertTrue(d.finish(newer, replace(ROWS, messages=())))
        d._open(old_tree, t, A)
        self.assertIsNone(d.text)
        self.root.update()
        self.key("<Return>")
        self.until(lambda: d.text is not None and d.text.winfo_viewable())
        self.assertEqual(d.text.get("1.0", "end-1c"), "这段会话没有消息。")
        self.assertIsNone(d.begin("backup-two", (A,), confirmed=False))
        self.assertIsNone(d.tree)
        self.assertIsNone(d.text)
        self.assertEqual(d.note["text"], "尚未选择备份。")

    def test_compact_long_chat_scrolls_without_displacing_controls(self):
        d = self.dialog
        d.window.geometry("320x240+0+0")
        many = "\n".join(f"备份中的第 {n} 行" for n in range(120))
        rows = _ChatProjection((replace(ROWS.threads[0], title="长标题" * 80),),
                               (replace(ROWS.messages[0], text=many),))
        t = d.begin("backup-one", (A,), confirmed=True)
        self.assertTrue(d.finish(t, rows))
        self.until(lambda: d.text.winfo_viewable() and self.root.focus_get() is d.text)
        self.assertEqual((d.window.winfo_width(), d.window.winfo_height()), (320, 240))
        for widget in (d.heading, d.action, d.dismiss, d.text):
            self.assertTrue(widget.winfo_viewable())
            self.assertGreater(widget.winfo_height(), 5)
            self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                                 d.window.winfo_rooty() + d.window.winfo_height())
            self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(),
                                 d.window.winfo_rootx() + d.window.winfo_width())
        self.assertEqual(d.text.yview()[0], 0)
        self.key("<Next>")
        self.until(lambda: d.text.yview()[0] > 0)
        self.assertIn(many, d.text.get("1.0", "end"))
        self.key("<Escape>")
        self.assertEqual(d.tree.selection(), (A,))
        self.key("<Escape>")
        self.assertTrue(d.closed)

    def test_invalid_scope_and_parent_editing_do_not_open_or_steal_focus(self):
        d = self.dialog
        self.prepare()
        self.editor.focus_force()
        self.root.update()
        t = d.begin("backup-two", (A,), confirmed=True)
        self.assertFalse(d.finish(t, ROWS))
        self.root.update()
        self.assertIsNone(d.text)
        self.assertIsNone(d.tree)
        self.assertIn("无法预览", d.note["text"])
        self.assertIs(self.root.focus_get(), self.editor)
        self.assertIsNone(self.root.grab_current())
        self.root.tk.call(d.window.protocol("WM_DELETE_WINDOW"))
        self.assertTrue(d.closed)
        self.assertFalse(d.finish(t, ROWS))


if __name__ == "__main__":
    unittest.main()
