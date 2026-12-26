"""Explicit native owner surface; isolated development profile only."""
from datetime import datetime
import sqlite3
import tkinter as tk
from tkinter import ttk
from zoneinfo import ZoneInfoNotFoundError

if __package__:
    from . import recurring_profile as engine
else:
    import recurring_profile as engine

WEEK = ("每天", "每周一", "每周二", "每周三", "每周四", "每周五", "每周六", "每周日")


class Window:
    def __init__(self, root, profile):
        self.root, self.profile = root, profile
        self.running, self.timer = False, None
        self.row_data = {}
        root.title("本机周期提醒 · 独立开发版")
        f = ttk.Frame(root, padding=12)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(5, weight=1)
        ttk.Label(f, text="本机周期提醒", font=("TkDefaultFont", 16)).grid(
            row=0, column=0, columnspan=5, sticky="w")
        ttk.Label(f, text="仅写入所选独立资料夹。此窗口默认不扫描；关闭后不再由此窗口登记通知。",
                  wraplength=540).grid(row=1, column=0,columnspan=5, sticky="w", pady=(2,9))
        self.title, self.zone, self.minute = (tk.StringVar(root) for _ in range(3))
        self.frequency = tk.StringVar(root, WEEK[0])
        ttk.Label(f, text="提醒内容").grid(row=2, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.title).grid(row=2, column=1, columnspan=4, sticky="ew")
        ttk.Combobox(f, textvariable=self.frequency, values=WEEK, state="readonly",
                     width=7).grid(row=3,column=0)
        ttk.Entry(f, textvariable=self.zone, width=19).grid(row=3,column=1,sticky="ew")
        ttk.Entry(f, textvariable=self.minute, width=7).grid(row=3,column=2)
        self.add_button = ttk.Button(f, text="保存并启用规则", command=self.add_rule)
        self.add_button.grid(row=3,column=3,columnspan=2,sticky="e")
        ttk.Label(f, text="填写时区（如 Asia/Shanghai）和 24 小时时间（如 09:30）").grid(
            row=4,column=0,columnspan=5,sticky="w")
        tabs = ttk.Notebook(f)
        tabs.grid(row=5,column=0,columnspan=5,sticky="nsew", pady=8)
        self.rules = self.tree(tabs, "规则", ("事项", "周期", "时间", "时区", "状态"))
        self.notices = self.tree(tabs, "已登记通知", ("事项", "当地日期", "当地时间", "时区", "登记时间（UTC）"))
        self.change_button = ttk.Button(f, text="停用 / 恢复选中规则", command=self.change)
        self.change_button.grid(row=6,column=0,columnspan=2,sticky="w")
        self.rules.bind("<<TreeviewSelect>>", lambda _: self.selection_changed())
        self.poll_button = ttk.Button(f, text="启动本窗口扫描", command=self.toggle)
        self.poll_button.grid(row=6,column=3,sticky="e")
        ttk.Button(f, text="刷新列表", command=self.refresh).grid(row=6,column=4)
        self.status = tk.StringVar(root, "当前窗口未启动扫描。")
        ttk.Label(f, textvariable=self.status, wraplength=540).grid(
            row=7,column=0,columnspan=5,sticky="w", pady=(6,0))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    def tree(self, tabs, title, labels):
        frame = ttk.Frame(tabs)
        tabs.add(frame, text=title)
        cols = tuple(str(i) for i in range(len(labels)))
        tree = ttk.Treeview(frame, show="headings", columns=cols, height=8, selectmode="browse")
        for key, label, width in zip(cols, labels, (190,95,75,140,145)):
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=42)
        scrolly = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        scrollx = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=scrolly.set, xscrollcommand=scrollx.set)
        tree.grid(row=0,column=0,sticky="nsew")
        scrolly.grid(row=0,column=1,sticky="ns")
        scrollx.grid(row=1,column=0,sticky="ew")
        frame.columnconfigure(0,weight=1)
        frame.rowconfigure(0,weight=1)
        return tree

    @staticmethod
    def update(tree, rows):
        wanted = {key for key, _ in rows}
        for old in tree.get_children():
            if old not in wanted:
                tree.delete(old)
        for i, (key, values) in enumerate(rows):
            if tree.exists(key):
                tree.item(key, values=values)
                tree.move(key, "", i)
            else:
                tree.insert("", i, iid=key, values=values)

    def guarded(self, fn):
        try:
            fn()
        except (ValueError, OSError, sqlite3.Error, ZoneInfoNotFoundError) as exc:
            self.status.set(f"未完成：{exc}")

    def refresh(self):
        def act():
            rules = engine.records(self.profile, "rules")
            notices = engine.records(self.profile, "notices")
            self.row_data = {r["id"]:r for r in rules}
            self.update(self.rules, [(r["id"], (r["title"], WEEK[0 if r["weekday"] is None
                else r["weekday"] + 1], r["minute"], r["zone"], "启用" if r["enabled"] else "已停用"))
                for r in rules])
            self.update(self.notices, [(n["rule_id"]+":"+n["day"], (n["title"], n["day"],
                n["minute"], n["zone"], datetime.fromisoformat(n["delivered"]).strftime("%Y-%m-%d %H:%M:%S")))
                for n in notices])
            self.selection_changed()
        self.guarded(act)

    def add_rule(self):
        def act():
            idx = WEEK.index(self.frequency.get())
            ident = engine.add(self.profile, self.title.get(), self.zone.get(), self.minute.get(),
                               engine.DAYS[idx-1] if idx else None)
            self.status.set("规则已保存。只有扫描运行时才登记到期通知。")
            self.title.set("")
            self.refresh()
            if self.rules.exists(ident):
                self.rules.selection_set(ident)
        self.guarded(act)

    def selection_changed(self):
        sel = self.rules.selection()
        row = self.row_data.get(sel[0]) if len(sel) == 1 else None
        self.change_button.configure(
            text=("停用选中规则" if row["enabled"] else "恢复选中规则") if row else "请先选择规则",
            state="normal" if row else "disabled")

    def change(self):
        selected = self.rules.selection()
        if len(selected) != 1:
            self.status.set("请先选择一条规则。")
            return
        key = selected[0]
        enabled = not self.row_data[key]["enabled"]
        def act():
            engine.enable(self.profile, key, enabled)
            self.status.set("已恢复，从现在起生效。" if enabled else "已停用，已登记的历史通知保留。")
            self.refresh()
        self.guarded(act)

    def step(self):
        if not self.running:
            return
        try:
            count = engine.tick(self.profile)
            if count:
                self.status.set(f"新登记 {count} 条提醒，请查看「已登记通知」。")
        except (ValueError, OSError, sqlite3.Error, ZoneInfoNotFoundError) as exc:
            self.running = False
            self.poll_button.configure(text="启动本窗口扫描")
            self.status.set(f"本窗口扫描已停止：{exc}")
            return
        self.refresh()
        self.timer = self.root.after(5000, self.step)

    def toggle(self):
        if self.running:
            self.running = False
            if self.timer is not None:
                self.root.after_cancel(self.timer)
                self.timer = None
            self.poll_button.configure(text="启动本窗口扫描")
            self.status.set("本窗口已停止扫描；规则与历史记录保留。")
        else:
            self.running = True
            self.poll_button.configure(text="暂停本窗口扫描")
            self.status.set("本窗口正在每 5 秒检查一次。")
            self.step()

    def close(self):
        self.running = False
        if self.timer is not None:
            self.root.after_cancel(self.timer)
        self.root.destroy()


def open_window(p):
    with engine.db(p):
        pass  # Refuse invalid/snapshot profiles before presenting any controls.
    root = tk.Tk()
    Window(root, p)
    root.mainloop()
