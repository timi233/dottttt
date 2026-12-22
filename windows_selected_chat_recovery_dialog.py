"""Explicit Windows source-only recovery wizard. Never wired into the preview or launcher."""
from concurrent.futures import ThreadPoolExecutor
import os
import tkinter as tk
from tkinter import ttk

from windows_ordinary_backup import _BACKUP_NAME
from windows_ordinary_backup_chat_catalog import catalog_selected_backup
from windows_ordinary_backup_chat_flow import _page_matches
from windows_ordinary_backup_chat_preview import _literal
from windows_selected_chat_recovery import ChatRecovery, _TARGET, recover_selected_chat


class RecoveryWizard:
    """Own one window and at most one worker. Neither read nor write on entry."""
    def __init__(self, window):
        self.window = window
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="selected-chat")
        self.timer = self.future = self.catalog = self.row = self.leaf = self.target = None
        self.page = None
        self.phase = None
        self.token = None
        window.title("恢复一段聊天到新工作区")
        window.minsize(450, 330)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.bind("<Escape>", lambda _: (self.close(), "break")[1])
        window.bind("<Destroy>", self._destroyed, add="+")
        self.source()

    def _destroyed(self, event):
        if event.widget is self.window:
            self.phase, self.token = "closed", None
            if self.timer is not None:
                self.window.after_cancel(self.timer)
                self.timer = None
            self.catalog = self.row = self.future = None
            self.pool.shutdown(wait=False, cancel_futures=True)

    def close(self):
        if self.phase not in ("closed", "writing"):
            self.window.destroy()

    def screen(self, phase, title, detail):
        self.phase, self.token = phase, object()
        if self.page is not None:
            self.page.destroy()
        self.page = ttk.Frame(self.window, padding=16)
        self.page.pack(fill="both", expand=True)
        ttk.Label(self.page, text=title, font="TkHeadingFont").pack(anchor="w")
        ttk.Label(self.page, text=detail, wraplength=410, justify="left").pack(anchor="w", pady=(6, 12))
        self.bar = ttk.Frame(self.page)
        self.bar.pack(side="bottom", fill="x", pady=(12, 0))
        self.note = ttk.Label(self.page, text="", wraplength=410)
        self.note.pack(side="bottom", anchor="w")

    def action(self, title, fn):
        token = self.token
        def invoke():
            if self.token is token:
                fn()
        btn = ttk.Button(self.bar, text=title, command=invoke)
        btn.pack(side="left", padx=(0, 8))
        return btn

    def source(self):
        self.catalog = self.row = self.leaf = self.target = None
        self.screen("source", "选择备份", "输入当前用户已知的专用快照文件夹名，例如 backup-trip。"
                    "只列出会话，不读取消息正文，不搜索其他文件。")
        self.name = ttk.Entry(self.page, width=38)
        self.name.pack(anchor="w")
        self.name.focus_set()
        def read():
            name = self.name.get()
            if not _BACKUP_NAME.fullmatch(name):
                self.note.configure(text="请输入完整的 backup- 名称，不要填写路径。")
                return
            self.leaf = name
            self.screen("reading", "正在核对备份并读取目录…", name)
            self.action("取消", self.close)
            self.run(catalog_selected_backup, (name,), {"confirmed": True}, self.catalog_ready)
        self.action("查看这份备份的会话目录", read)
        self.action("取消", self.close)

    def run(self, fn, args, kwargs, finish):
        # Only published synchronous functions and data enter the worker, never Tk.
        try:
            self.future = self.pool.submit(fn, *args, **kwargs)
        except RuntimeError:
            finish(None)
            return
        token = self.token
        def poll():
            self.timer = None
            if self.token is not token:
                return
            if not self.future.done():
                self.timer = self.window.after(25, poll)
                return
            future, self.future = self.future, None
            try:
                result = future.result()
            except Exception:
                result = None
            finish(result)
        self.timer = self.window.after(25, poll)

    def catalog_ready(self, catalog):
        if not _page_matches(self.leaf, catalog) or not catalog.rows:
            self.screen("empty", "没有可恢复的会话", "目录为空或无法验证这份备份。未创建工作区。")
            self.action("重新选择备份", self.source)
            self.action("关闭", self.close)
            return
        self.catalog = catalog
        self.select()

    def select(self):
        self.row = self.target = None
        self.screen("select", "选择要恢复的一段聊天", f"备份：{self.leaf}\n"
                    + ("只显示最近 16 段。" if self.catalog.has_more else "")
                    + "相同标题可能属于不同会话，请核对编号。")
        frame = ttk.Frame(self.page)
        frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(frame, columns=("title", "id"), show="headings",
                                 selectmode="browse", height=5)
        for name, head, width in (("title", "标题", 150), ("id", "完整会话编号", 280)):
            self.tree.heading(name, text=head)
            self.tree.column(name, width=width, minwidth=75)
        y = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        y.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=y.set)
        self.tree.pack(fill="both", expand=True)
        for r in self.catalog.rows:
            self.tree.insert("", "end", iid=r.id, values=(_literal(r.title, multiline=False), r.id))
        def choose():
            rows = self.tree.selection()
            if len(rows) != 1:
                self.note.configure(text="请先选择一段会话。")
                return
            row = next((r for r in self.catalog.rows if r.id == rows[0]), None)
            if row is not None:
                self.row = row
                self.destination()
        self.action("选定这段聊天", choose)
        self.action("换一份备份", self.source)
        self.action("取消", self.close)

    def selected(self):
        return (f"备份：{self.leaf}\n会话：{_literal(self.row.title, multiline=False)[:100]}\n"
                f"完整编号：{self.row.id}（{self.row.message_count} 条消息）")

    def destination(self):
        self.target = None
        self.screen("destination", "给新的私有工作区命名", self.selected())
        ttk.Label(self.page, text="必须是尚不存在的 recovered- 名称，例如 recovered-trip。"
                  "不会合并、覆盖或打开现有工作区。", wraplength=410).pack(anchor="w")
        self.name = ttk.Entry(self.page, width=38)
        self.name.pack(anchor="w")
        self.name.focus_set()
        def review():
            target = self.name.get()
            if not _TARGET.fullmatch(target):
                self.note.configure(text="请填写 recovered- 后接小写字母或数字的名称，不要使用路径。")
                return
            self.target = target
            self.review()
        self.action("核对恢复内容", review)
        self.action("重选会话", self.select)
        self.action("取消", self.close)

    def review(self):
        self.screen("review", "最后核对：只复制下面这一段聊天",
                    self.selected() + f"\n新工作区：{self.target}\n\n不复制任务、授权、附件或模型设置。"
                    "不改变备份或正在使用的工作区；新副本不会自动打开。")
        def copy():
            self.screen("writing", "正在创建并核验新副本…", "请等待结果。此时不能撤销，请勿重复执行。")
            self.run(recover_selected_chat, (self.catalog, self.row.id, self.target),
                     {"confirm_chat": True, "confirm_new_workspace": True}, self.finished)
        self.action("确认创建这个新工作区", copy)
        self.action("修改名称", self.destination)
        self.action("取消", self.close)

    def finished(self, result):
        self.row = self.catalog = None
        if result is ChatRecovery.COPIED_ONE_CHAT:
            self.screen("done", "已复制并核验这段聊天", f"新工作区：{self.target}。未打开新副本，原工作区未更改。")
        else:
            self.screen("uncertain", "未能确认新副本", f"目标：{self.target}。可能已有同名目录，"
                        "或创建时未通过核验。不会覆盖、删除或自动重试；请保留现有目录。")
        self.action("关闭", self.close)


def main():
    if os.name != "nt":
        raise SystemExit("此源码候选仅适用于 Windows；未创建工作区。")
    root = tk.Tk()
    RecoveryWizard(root)
    root.mainloop()


if __name__ == "__main__":
    main()
