"""Native renderer/menu and choosers (dialog return patched) over a synthetic offline chat."""
import gc
import os
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path
from ordinary_native_text_entry import NativeHistoryArchiveEntry
from ordinary_history_archive import read_archive, write_archive, encode_history
from test_task_alerts import running_service


@unittest.skipUnless(sys.platform == "linux", "native Linux archive file I/O")
class NativeArchiveUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        enabled = gc.isenabled()
        gc.disable()
        if enabled:
            cls.addClassCleanup(gc.enable)
        cls.addClassCleanup(gc.collect)

    def wait(self, done):
        limit = monotonic() + 6
        while monotonic() < limit:
            self.root.update()
            if done():
                return
            sleep(.012)
        self.fail("native archive test window did not settle")

    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("isolated native display required")
        self.addCleanup(self.close_root)
        self.dir = Path(self.enterContext(TemporaryDirectory(prefix="archive-native-ui-")))
        port = self.enterContext(running_service(self.dir / "workspace.sqlite"))
        api = AssistantAPI(port)
        self.title = "同名的记录"
        self.first, self.second = [api.request(BASE + "/threads", {"title": self.title})["id"] for _ in range(2)]
        api.chat(self.first, "A 的当前原话")
        api.chat(self.second, "B 的私有原话")
        self.app = AssistantWindow(self.root, api)
        self.wait(lambda: self.app.snapshot and not self.app.active)
        self.events = []
        self.alive = True
        outer = self
        class Projection:
            def __init__(self, selected):
                outer.events.append("create")
                self.selected = selected
            def capture(self):
                outer.events.append("capture")
                _, _, title, rows = self.selected()
                return SimpleNamespace(title=title, messages=rows)
            def current(self, snap):
                outer.events.append("revalidate")
                return self.selected()[2:] == (snap.title, snap.messages)
            def close(self):
                outer.events.append("released")
        self.entry = NativeHistoryArchiveEntry(self.app, Projection, alive=lambda: self.alive)
        self.app.activate(self.first)
        self.wait(lambda: not self.app.active and self.entry.selection() is not None)
        self.path = self.dir / "手动选取.json"

    def close_root(self):
        if hasattr(self, "entry"):
            self.entry.close()
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(job)
        self.root.destroy()

    @staticmethod
    def descendants(w):
        for c in w.winfo_children():
            yield c
            yield from NativeArchiveUITest.descendants(c)

    def click(self, window, label):
        button = next(c for c in self.descendants(window) if c.winfo_class() == "TButton" and c.cget("text") == label)
        button.invoke()

    def test_cancel_review_or_destination_does_not_even_create_projection(self):
        for cancel in ("review", "file"):
            self.entry.menu.invoke(0)
            self.assertEqual(self.events, [])
            texts = [w.cget("text") for w in self.descendants(self.entry.review) if w.winfo_class() == "TLabel"]
            self.assertTrue(any("未加密" in v for v in texts))
            self.assertTrue(any("不是工作区备份" in v for v in texts))
            if cancel == "review":
                self.click(self.entry.review, "取消")
            else:
                with patch("tkinter.filedialog.asksaveasfilename", return_value=""):
                    self.click(self.entry.review, "另存为…")
            self.assertEqual(self.events, [])
            self.assertIsNone(self.entry.review)

    def test_exact_export_and_second_save_never_overwrites(self):
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(self.path)):
            self.entry.menu.invoke(0)
            self.click(self.entry.review, "另存为…")
            title, rows = read_archive(self.path)
            self.assertEqual(title, self.title)
            self.assertIn(("user", "A 的当前原话"), rows)
            self.assertNotIn("B 的私有原话", str(rows))
            self.assertEqual(self.events, ["create", "capture", "revalidate", "released"])
            self.path.write_bytes(b"intact")
            self.entry.menu.invoke(0)
            self.click(self.entry.review, "另存为…")
            self.assertEqual(self.path.read_bytes(), b"intact")
            self.assertIn("未覆盖", self.app.status.get())

    def test_unsafe_destination_has_a_concrete_next_step_without_retry(self):
        shared = self.dir / "private-marker-do-not-echo"
        shared.mkdir(mode=0o700)
        shared.chmod(0o770)
        dest = shared / "private-name.json"
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(dest)) as chooser:
            self.entry.menu.invoke(0)
            self.click(self.entry.review, "另存为…")
        chooser.assert_called_once()
        self.assertFalse(dest.exists())
        self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o770)
        self.assertIn("未创建存档", self.app.status.get())
        self.assertIn("本人", self.app.status.get())
        self.assertNotIn(shared.name, self.app.status.get())
        self.assertNotIn("未能确认导出成功", self.app.status.get())
        self.assertEqual(self.events, ["create", "capture", "revalidate", "released"])

    def test_refused_copy_is_not_misreported_as_corrupt_or_read(self):
        self.path.write_bytes(encode_history(self.title, (("user", "私有正文"),)))
        self.path.chmod(0o644)
        with patch("tkinter.filedialog.askopenfilename", return_value=str(self.path)), \
                patch("ordinary_history_archive._read_fd", side_effect=AssertionError("public copy read")):
            self.entry.menu.invoke(1)
        self.assertIsNone(self.entry.viewer)
        self.assertIn("本人独享", self.app.status.get())
        self.assertNotIn(self.path.name, self.app.status.get())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o644)
        self.assertEqual(self.events, [])
        # A private but malformed record has a different diagnosis.
        self.path.chmod(0o600)
        self.path.write_bytes(b"not an archive")
        with patch("tkinter.filedialog.askopenfilename", return_value=str(self.path)):
            self.entry.menu.invoke(1)
        self.assertIsNone(self.entry.viewer)
        self.assertNotIn("本人独享", self.app.status.get())
        self.assertIn("完整", self.app.status.get())

    def test_uncertain_final_sync_does_not_report_definite_refusal_or_auto_retry(self):
        real = os.fsync
        def fail_directory_sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("do-not-show-raw-marker")
            return real(fd)
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(self.path)) as chooser, \
                patch("os.fsync", side_effect=fail_directory_sync):
            self.entry.menu.invoke(0)
            self.click(self.entry.review, "另存为…")
        self.assertTrue(self.path.is_file())
        self.assertEqual(read_archive(self.path)[0], self.title)
        chooser.assert_called_once()
        self.assertIn("先核对", self.app.status.get())
        for disallowed in ("未创建存档", "do-not-show-raw-marker", str(self.path)):
            self.assertNotIn(disallowed, self.app.status.get())

    def test_changed_and_returned_selection_inside_destination_chooser(self):
        def change(**_):
            self.app.activate(self.second)
            self.app.activate(self.first)
            return str(self.path)
        self.entry.menu.invoke(0)
        with patch("tkinter.filedialog.asksaveasfilename", side_effect=change):
            self.click(self.entry.review, "另存为…")
        self.assertEqual(self.events, [])
        self.assertFalse(self.path.exists())

    def test_workspace_replaced_during_open_chooser_never_reads(self):
        def retire(**_):
            self.alive = False
            return str(self.path)
        with patch("tkinter.filedialog.askopenfilename", side_effect=retire), patch("ordinary_history_archive.read_archive") as read:
            self.entry.menu.invoke(1)
            read.assert_not_called()
        self.assertIsNone(self.entry.viewer)

    def test_external_read_only_inert_view_preserves_original_chat_and_editor(self):
        marker = "https://example.invalid/actions\n[exec fake] ; set fake"
        write_archive(self.path, encode_history("外部样例", (("user", marker),)))
        self.app.compose.insert("1.0", "留在原会话的草稿")
        before = self.app.api.request(thread_path(self.first))
        original_view = self.app.history.get("1.0", "end-1c")
        with patch("tkinter.filedialog.askopenfilename", return_value=str(self.path)):
            self.entry.menu.invoke(1)
        viewer = self.entry.viewer
        self.assertEqual(viewer.title(), "聊天存档 · 只读")
        box, = [w for w in self.descendants(viewer) if w.winfo_class() == "Text"]
        self.assertEqual(box.cget("state"), "disabled")
        self.assertIn(marker, box.get("1.0", "end-1c"))
        box.insert("1.0", "未授权编辑")
        self.assertNotIn("未授权编辑", box.get("1.0", "end-1c"))
        self.assertEqual([w.cget("text") for w in self.descendants(viewer) if w.winfo_class() == "TButton"], ["关闭"])
        self.assertEqual(self.app.api.request(thread_path(self.first)), before)
        self.assertEqual(self.app.history.get("1.0", "end-1c"), original_view)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "留在原会话的草稿")
        self.assertEqual(self.events, [])
        self.click(viewer, "关闭")

    def test_readonly_archive_keyboard_selection_starts_at_visible_title(self):
        title = "归档核对样例"
        message = "\n".join(f"合成记录 {n:03d}" for n in range(80))
        write_archive(self.path, encode_history(title, (("user", message),)))
        original_bytes = self.path.read_bytes()
        self.app.compose.insert("1.0", "保留草稿")
        with patch("tkinter.filedialog.askopenfilename", return_value=str(self.path)), \
                patch.object(self.app.api, "request", wraps=self.app.api.request) as request:
            self.entry.menu.invoke(1)
            viewer = self.entry.viewer
            box, = [w for w in self.descendants(viewer) if w.winfo_class() == "Text"]
            viewer.geometry("400x280")
            self.root.update()
            viewer.focus_force()
            box.focus_set()
            self.root.update()
            self.assertIs(viewer.focus_get(), box)
            self.assertEqual(box.yview()[0], 0)
            self.assertLess(box.yview()[1], 1)
            box.event_generate("<Shift-Right>")
            self.root.update()
            selection = box.tag_ranges("sel")
            self.assertEqual(box.get(*selection) if selection else "", title[0],
                             (box.index("insert"), box.yview()))
            self.assertEqual(box.yview()[0], 0)
            self.assertEqual(box.cget("state"), "disabled")
            box.event_generate("<Escape>")
            self.root.update()
            self.assertFalse(viewer.winfo_exists())
            self.assertEqual(request.call_count, 0)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "保留草稿")
        self.assertEqual(self.path.read_bytes(), original_bytes)
        self.assertEqual(self.events, [])

    def test_desktop_close_during_save_chooser_retires_callbacks(self):
        def shutdown(**_):
            self.entry.close()
            return str(self.path)
        self.entry.menu.invoke(0)
        with patch("tkinter.filedialog.asksaveasfilename", side_effect=shutdown):
            self.click(self.entry.review, "另存为…")
        self.assertEqual(self.events, [])
        self.assertFalse(self.path.exists())

    def test_archive_witness_excludes_system_and_rejects_fallback_or_foreign_rows(self):
        a, thread = self.app, self.first
        a.write_history([{"role": "system", "thread_id": thread, "text": "not-for-archive"},
                         {"role": "user", "thread_id": thread, "text": "normal"}])
        self.assertEqual(self.entry.selection()[3], (("user", "normal"),))
        for bad in ({"role": "user", "thread_id": thread, "content": "fallback-only"},
                    {"role": "assistant", "thread_id": self.second, "text": "another-thread"},
                    {"role": "tool", "thread_id": thread, "text": "unknown-role"}):
            a.write_history([bad])
            self.assertIsNone(self.entry.selection())
        self.assertEqual(self.events, [])

    def test_shared_service_menubar_survives_clean_archive_retirement(self):
        a = self.app
        self.entry.close()
        bar = a.tk.Menu(a.root, tearoff=False)
        sibling = a.tk.Menu(bar, tearoff=False)
        sibling.add_command(label="本机模型设置…", command=lambda: self.events.append("sibling"))
        bar.add_cascade(label="本机服务", menu=sibling)
        a.root.configure(menu=bar)
        self.entry = NativeHistoryArchiveEntry(a, self.fail, alive=lambda: True)
        self.assertEqual(str(a.root.cget("menu")), str(bar))
        self.assertEqual([bar.entrycget(i, "label") for i in (0, 1)], ["本机服务", "聊天存档"])
        self.entry.close()
        self.assertEqual(str(a.root.cget("menu")), str(bar))
        self.assertEqual(bar.index("end"), 0)
        sibling.invoke(0)
        self.assertEqual(self.events, ["sibling"])

    def test_attachment_context_and_unrendered_title_are_not_exported(self):
        self.app.attachment_history_rows = (("a"*32, "complete"),)
        self.entry.menu.invoke(0)
        self.assertIsNone(self.entry.review)
        self.assertIn("纯文字会话", self.app.status.get())
        self.app.attachment_history_rows = ()
        self.app.chat_title.set("仅显示短标题")
        self.entry.menu.invoke(0)
        self.assertIsNone(self.entry.review)
        self.assertEqual(self.events, [])
