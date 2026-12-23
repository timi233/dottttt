"""Actual launcher menu and real Tk; in-memory synthetic backup, no NTFS/real profile."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import tkinter as tk
from tkinter import ttk
from unittest import TestCase
from unittest.mock import patch

from test_windows_ordinary_backup_chat_catalog import CatalogBoundary, _fixture, _DECOY, _SECOND, _LEAF, _MAIN
import windows_ordinary_backup_chat_catalog as catalog_api
import windows_launcher as launcher
import windows_ordinary_backup_desktop_entry as entry

MENU = "预览指定聊天备份（只读）…"


def children(owner):
    for w in owner.winfo_children():
        yield w
        yield from children(w)


class InstalledMenuReview(TestCase):
    def read_inventory(self, image):
        with CatalogBoundary(self, image).native():
            return catalog_api.catalog_selected_backup(_LEAF, confirmed=True)

    def read_projection(self, image, page, ident, *, change=None):
        with CatalogBoundary(self, image, change=change).native():
            return catalog_api.project_catalog_selection(page, ident, confirmed=True)

    def run_desktop(self, scenario, *, review=True, catalog=None, chat=None):
        with TemporaryDirectory() as d:
            db = Path(d) / "assistant.sqlite"
            service = launcher.Backend(db, 0)
            port = service.start()
            self.root = root = tk.Tk()
            errors = []
            self.errors = errors
            def interrupted(typ, exc, _):
                errors.append(exc)
                root.quit()
            root.report_callback_exception = interrupted
            def inspect():
                if not root.winfo_viewable():
                    root.after(15, inspect)
                    return
                bar = root.nametowidget(str(root.cget("menu")))
                self.menu = root.nametowidget(str(bar.entrycget("本机服务", "menu")))
                self.assertTrue(root.winfo_viewable())
                scenario()
            def abort():
                self.fail("menu review did not exit")
            with (patch.object(entry, "catalog_selected_backup", side_effect=catalog) as cat,
                  patch.object(entry, "project_catalog_selection", side_effect=chat) as project):
                self.cat, self.project = cat, project
                root.after(20, inspect)
                root.after(6500, abort)
                try:
                    launcher.run_gui(port, root=root, phone_setup_context=service.phone_setup_context,
                                     model_setup=(None, None), _review_backup_preview=review)
                finally:
                    service.close()
            self.root = self.menu = self.cat = self.project = None
            gc.collect()
            if errors:
                raise errors[0]

    def widgets(self, typ, owner=None, text=None):
        return [w for w in children(owner or self.root) if isinstance(w, typ)
                and (text is None or str(w["text"]) == text)]

    def top(self, title):
        return next(w for w in self.widgets(tk.Toplevel) if w.title() == title)

    def button(self, label, owner=None):
        buttons = self.widgets(ttk.Button, owner, label)
        self.assertEqual(len(buttons), 1)
        return buttons[0]

    def until(self, condition):
        end = monotonic() + 2.5
        while monotonic() < end:
            self.root.update()
            if condition():
                return
            sleep(.004)
        self.fail("expected visible Tk state")

    def choose(self, leaf, *, open_menu=True):
        if open_menu:
            self.menu.invoke(MENU)
        picker = self.top("选择聊天备份（只读）")
        field, = self.widgets(ttk.Entry, picker)
        field.delete(0, "end")
        field.insert(0, leaf)
        self.button("继续", picker).invoke()
        return picker

    def open_catalog(self):
        self.choose(_LEAF)
        win = self.top("聊天备份预览（只读，未恢复）")
        self.button("查看会话目录", win).invoke()
        tree, = self.widgets(ttk.Treeview, win)
        self.until(lambda: _SECOND in tree.get_children())
        return win, tree

    def test_os_refused_first_preview_worker_does_not_trap_service_exit(self):
        def exercise():
            self.choose(_LEAF)
            win = self.top("聊天备份预览（只读，未恢复）")
            start = Thread.start
            attempts = []
            def reject_preview(thread):
                if thread.name.startswith("backup-preview"):
                    attempts.append(thread)
                    raise RuntimeError("synthetic native thread capacity exhausted")
                return start(thread)
            with patch.object(Thread, "start", reject_preview):
                self.button("查看会话目录", win).invoke()
                self.until(lambda: self.widgets(ttk.Label, win, "无法查看这份备份的目录。请重新确认；工作区未更改。"))
                self.menu.invoke("退出本机服务")
            self.assertEqual(len(attempts), 1)
            self.assertFalse(attempts[0].is_alive())
            self.cat.assert_not_called()
            self.project.assert_not_called()
        self.run_desktop(exercise)

    def test_review_never_on_in_ordinary_default(self):
        def exercise():
            labels = [self.menu.entrycget(i, "label") for i in range(self.menu.index("end")+1)
                      if self.menu.type(i) == "command"]
            self.assertIn("备份与恢复说明…", labels)
            self.assertNotIn(MENU, labels)
            self.menu.invoke("退出本机服务")
        self.run_desktop(exercise, review=False)

    def test_cancel_bad_path_and_close_without_catalog_never_read(self):
        def exercise():
            for name in ("data", "../backup-staging", "C:/fake/backup-staging", ""):
                picker = self.choose(name)
                self.assertTrue(picker.winfo_exists())
                self.assertTrue(self.widgets(ttk.Label, picker, "请输入完整的 backup- 名称，不要填写路径。"))
                self.button("取消", picker).invoke()
            self.choose(_LEAF)
            win = self.top("聊天备份预览（只读，未恢复）")
            self.menu.invoke(MENU)  # raises the same flow without reading
            self.assertIs(self.top(win.title()), win)
            self.button("关闭", win).invoke()
            self.cat.assert_not_called()
            self.project.assert_not_called()
            self.menu.invoke("退出本机服务")
        self.run_desktop(exercise)

    def test_real_sqlite_catalog_opens_only_exact_same_named_chat(self):
        image = _fixture()
        def catalog(leaf, *, confirmed):
            self.assertEqual((leaf, confirmed), (_LEAF, True))
            return self.read_inventory(image)
        def chat(page, ident, *, confirmed):
            self.assertEqual((ident, confirmed), (_SECOND, True))
            return self.read_projection(image, page, ident)
        def exercise():
            win, tree = self.open_catalog()
            self.assertEqual(tree.set(_DECOY, "title"), tree.set(_SECOND, "title"))
            tree.selection_set(_SECOND)
            self.root.update()
            self.project.assert_not_called()
            self.button("查看所选会话", win).invoke()
            self.until(lambda: any("只在第二条里" in x.get("1.0", "end") for x in self.widgets(tk.Text, win)))
            self.assertEqual(self.cat.call_count, 1)
            self.assertEqual(self.project.call_count, 1)
            self.menu.invoke("收起到服务窗口")
            self.assertFalse(win.winfo_exists())
            self.assertEqual(self.widgets(tk.Text, self.top(launcher.CONTROL_TITLE)), [])
            self.button("退出本机服务", self.top(launcher.CONTROL_TITLE)).invoke()
        self.run_desktop(exercise, catalog=catalog, chat=chat)

    def test_close_and_reselect_retires_a_pending_body_without_showing_it(self):
        image = _fixture()
        entered, release = Event(), Event()
        def chat(page, ident, *, confirmed):
            entered.set()
            if not release.wait(4):
                raise AssertionError("expected explicit release")
            return self.read_projection(image, page, ident)
        def exercise():
            win, tree = self.open_catalog()
            tree.selection_set(_SECOND)
            self.button("查看所选会话", win).invoke()
            self.until(entered.is_set)
            tree.selection_set(_DECOY)
            self.button("关闭", win).invoke()
            picker = self.choose("backup-another")
            self.assertTrue(picker.winfo_exists())
            release.set()
            # Only explicit confirmation can open a replacement. It must not
            # show old results nor implicitly request the replacement catalog.
            def new_offer():
                if picker.winfo_exists():
                    self.button("继续", picker).invoke()
                return not picker.winfo_exists()
            self.until(new_offer)
            new = self.top("聊天备份预览（只读，未恢复）")
            self.assertTrue(self.widgets(ttk.Label, new, "已选择：backup-another"))
            self.assertEqual(self.widgets(tk.Text, new), [])
            self.assertEqual(self.widgets(ttk.Treeview, new)[0].get_children(), ())
            self.assertEqual((self.cat.call_count, self.project.call_count), (1, 1))
            self.menu.invoke("退出本机服务")
        try:
            self.run_desktop(exercise, catalog=lambda *a, **k: self.read_inventory(image),
                             chat=chat)
        finally:
            release.set()

    def test_changed_file_identity_refused_between_catalog_and_body(self):
        image = _fixture()
        def exercise():
            win, tree = self.open_catalog()
            tree.selection_set(_SECOND)
            self.button("查看所选会话", win).invoke()
            self.until(lambda: self.widgets(ttk.Label, win, "备份无法再次核对。请重新查看目录；工作区未更改。"))
            self.assertEqual(tree.get_children(), ())
            self.assertEqual(self.widgets(tk.Text, win), [])
            self.menu.invoke("退出本机服务")
        self.run_desktop(exercise, catalog=lambda *a, **k: self.read_inventory(image),
                         chat=lambda page, ident, **k: self.read_projection(image, page, ident, change=_MAIN))

    def test_active_read_revoked_on_close_blocks_reselection_and_exit_until_worker_leaves(self):
        entered, release = Event(), Event()
        image = _fixture()
        def read(leaf, *, confirmed):
            entered.set()
            if not release.wait(5):
                raise AssertionError("test failed to release worker")
            return self.read_inventory(image)
        def exercise():
            self.choose(_LEAF)
            win = self.top("聊天备份预览（只读，未恢复）")
            self.button("查看会话目录", win).invoke()
            self.until(entered.is_set)
            self.button("关闭", win).invoke()
            picker = self.choose("backup-another")
            self.assertTrue(self.widgets(ttk.Label, picker, "上一份预览尚未关闭完毕。请稍后再确认；不会自动读取。"))
            self.assertEqual(self.cat.call_count, 1)
            self.menu.invoke("退出本机服务")
            self.assertTrue(self.widgets(ttk.Label, self.top(launcher.CONTROL_TITLE),
                                        "正在结束只读预览，读取结束后将退出。"))
            self.assertFalse(picker.winfo_exists())
            self.root.after(50, release.set)
            self.project.assert_not_called()
        try:
            self.run_desktop(exercise, catalog=read)
            self.assertTrue(release.is_set())
        finally:
            release.set()

    def test_nonordinary_modes_rejected_before_tk(self):
        for args in ({"web": True}, {"mobile_owner": object()}, {"desktop_outbound_owner": object()},
                     {"_ordinary_shutdown": object()}, {"model_setup": None}, {"phone_setup_context": None},
                     {"_review_backup_preview": 1}):
            options = dict(phone_setup_context=lambda: None, model_setup=(None, None), _review_backup_preview=True)
            options.update(args)
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "ordinary desktop"):
                launcher.run_gui(8765, **options)
