"""Explicit local backup selection for an opt-in, ordinary desktop review only."""
import tkinter as tk
from tkinter import ttk

from windows_ordinary_backup import _BACKUP_NAME
from windows_ordinary_backup_chat_catalog import catalog_selected_backup, project_catalog_selection
from windows_ordinary_backup_preview_session import BackupPreviewSession


class LocalBackupPreviewEntry:
    """Own at most one picker and one read session; no backup discovery."""

    def __init__(self, root):
        self.root = root
        self.picker = self.session = None
        self.sealed = False

    def open(self):
        if self.sealed:
            return
        if self.session is not None:
            if self.session.present():
                return
            if self.session.closed_and_stopped():
                self.session = None
        if self.picker is not None:
            self.picker.lift()
            return
        win = self.picker = tk.Toplevel(self.root)
        win.title("选择聊天备份（只读）")
        win.transient(self.root)
        box = ttk.Frame(win, padding=16)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="输入已知的专用备份文件夹名，例如 backup-trip。",
                  wraplength=355).pack(anchor="w")
        ttk.Label(box, text="只接受当前用户的 Dottttt 专用快照。手动复制的数据目录不适用。"
                  "不会搜索文件、恢复数据或改动当前会话。", wraplength=355).pack(anchor="w", pady=(4, 8))
        entry = ttk.Entry(box, width=33)
        entry.pack(fill="x")
        note = ttk.Label(box, text="", wraplength=355)
        note.pack(anchor="w")
        buttons = ttk.Frame(box)
        buttons.pack(fill="x", pady=(8, 0))

        def choose():
            if self.sealed or self.picker is not win:
                return
            leaf = entry.get()
            if not _BACKUP_NAME.fullmatch(leaf):
                note.configure(text="请输入完整的 backup- 名称，不要填写路径。")
                return
            if self.session is not None and not self.session.closed_and_stopped():
                note.configure(text="上一份预览尚未关闭完毕。请稍后再确认；不会自动读取。")
                return
            self.dismiss()
            self.session = BackupPreviewSession(self.root, leaf, confirmed=True,
                                               catalog_reader=catalog_selected_backup,
                                               chat_reader=project_catalog_selection)

        ttk.Button(buttons, text="继续", command=choose).pack(side="left")
        ttk.Button(buttons, text="取消", command=self.dismiss).pack(side="right")
        for key in ("<Return>", "<KP_Enter>"):
            entry.bind(key, lambda _: (choose(), "break")[1])
        win.bind("<Escape>", lambda _: (self.dismiss(), "break")[1])
        win.protocol("WM_DELETE_WINDOW", self.dismiss)
        def destroyed(event):
            if event.widget is win and self.picker is win:
                self.picker = None
        win.bind("<Destroy>", destroyed)
        entry.focus_set()

    def dismiss(self):
        win, self.picker = self.picker, None
        if win is not None:
            win.destroy()

    def close(self, *, seal=False):
        self.sealed |= seal
        self.dismiss()
        if self.session is not None:
            self.session.close()

    def stopped(self):
        return self.session is None or self.session.closed_and_stopped()

    def quit_when_stopped(self):
        # Method, not a self-referencing Tk closure: even an ordinary desktop
        # that never enabled preview must release its Tk owner on return.
        if self.sealed:
            if self.stopped():
                self.root.quit()
            else:
                self.root.after(75, self.quit_when_stopped)
