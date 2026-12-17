"""Isolated source acceptance for the current reader, never a launch route."""
from threading import Lock, Thread, current_thread, main_thread
from time import monotonic
import re
import unicodedata

import windows_current_private_inspection as reader


_NAME = "current_private_review_trial"
_READ_SECONDS = 3.0
_CATALOG_SECONDS = 30.0
_WAIT = object()
_CLOSED = object()
_ID = re.compile(r"[a-f0-9]{32}\Z")


class _Delivery:
    """One request, one snapshot, no usable authority and no Tk reference."""
    def __init__(self):
        self._gate = Lock()
        self.deadline = monotonic() + _READ_SECONDS
        self._slot = _WAIT

    def offer(self, snapshot):
        with self._gate:
            if self._slot is _WAIT:
                self._slot = snapshot if monotonic() < self.deadline else _CLOSED

    def take(self):
        with self._gate:
            if self._slot is _WAIT and monotonic() < self.deadline:
                return _WAIT
            snapshot = self._slot
            self._slot = _CLOSED
            return snapshot if monotonic() < self.deadline else _CLOSED

    def close(self):
        with self._gate:
            self._slot = _CLOSED


def _read(delivery, key):
    snapshot = None
    try:
        snapshot = reader.inspect_current_windows_private_workspace(confirmed=True, conversation_id=key)
    except Exception:
        pass  # Paths, exceptions and diagnostics never go to the UI.
    delivery.offer(snapshot)


def _valid_id(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _valid_thread(value):
    return (type(value) is reader.CurrentThread and _valid_id(value.id)
            and type(value.title) is str and 1 <= len(value.title) <= 160 and bool(value.title.strip()))


def _row_title(title):
    # Names are plain text, not instructions. Escape controls including bidi
    # overrides so names cannot impersonate the separate row number/consent.
    return "".join(ch if not unicodedata.category(ch).startswith("C") else "�" for ch in title)


class CurrentReviewTrial:
    """Explicit two-stage current-only read, with no retained anchor."""

    def __init__(self, parent):
        import tkinter as tk
        from tkinter import ttk

        if (current_thread() is not main_thread() or type(parent) is not tk.Tk
                or _NAME in parent.children or parent.grab_current() is not None):
            raise ValueError("isolated Tk root required")
        self.stage = "ask_catalog"
        self._timer = self._request = self._worker = self._choice = None
        self._rows = ()
        self._catalog_deadline = 0

        self.window = win = tk.Toplevel(parent, name=_NAME)
        win.title("当前工作区 · 只读验收")
        win.transient(parent)
        box = self.box = ttk.Frame(win, padding=18)
        box.pack(fill="both", expand=True)
        wrap = min(450, max(220, parent.winfo_screenwidth() - 96))
        self.heading = ttk.Label(box, font="TkHeadingFont", wraplength=wrap)
        self.heading.pack(anchor="w")
        self.note = ttk.Label(box, wraplength=wrap, justify="left")
        self.note.pack(anchor="w", pady=(6, 8))
        ttk.Label(box, wraplength=wrap, justify="left",
                  text="仅查看此刻的本机独立工作区。不写入、不连接手机或模型，也不能核实它是否和以前是同一份。"
                  ).pack(anchor="w", pady=(0, 10))
        self.catalog = ttk.Treeview(box, columns=("number", "title"), show="headings", selectmode="browse", height=6)
        self.catalog.heading("number", text="序号")
        self.catalog.heading("title", text="当前目录中的会话")
        self.catalog.column("number", width=46, stretch=False)
        self.catalog.column("title", width=300)
        self.result = ttk.Frame(box)
        scroll = ttk.Scrollbar(self.result, orient="vertical")
        self.text = tk.Text(self.result, height=8, width=42, wrap="word", state="disabled", yscrollcommand=scroll.set)
        scroll.configure(command=self.text.yview)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        buttons = ttk.Frame(box)
        buttons.pack(anchor="e")
        self.back = ttk.Button(buttons, default="active", command=self._back)
        self.back.pack(side="left")
        self.go = ttk.Button(buttons, command=self._advance)
        self.go.pack(side="left", padx=(8, 0))
        for key in ("<Return>", "<KP_Enter>"):
            self.back.bind(key, self._key(self._back))
            self.go.bind(key, self._key(self._advance))
        win.bind("<Escape>", self._key(self._back))
        win.bind("<Destroy>", self._destroy)
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        self.back.bind("<Map>", lambda _: self.back.focus_set())
        self._ask_catalog()

    @staticmethod
    def _key(callback):
        def key(_event):
            callback()
            return "break"
        return key

    def _copy(self, heading, note, back, go=None):
        self.heading.configure(text=heading)
        self.note.configure(text=note)
        self.back.configure(text=back)
        if go is None:
            self.go.pack_forget()
        else:
            self.go.configure(text=go)
            if not self.go.winfo_manager():
                self.go.pack(side="left", padx=(8, 0))
        focus = self.window.focus_get()
        if focus is None or focus.winfo_toplevel() is self.window:
            self.back.focus_set()

    def _cancel_timer(self):
        if self._timer is not None:
            self.window.after_cancel(self._timer)
            self._timer = None

    def _catalog_expiry(self):
        self._timer = None
        if self.stage in ("catalog", "ask_thread"):
            delay = self._catalog_deadline - monotonic()
            if delay <= 0:
                self._ask_catalog()
            else:
                self._timer = self.window.after(max(1, int(delay * 1000)), self._catalog_expiry)

    def _clear(self):
        self._cancel_timer()
        self._rows = ()
        self._choice = None
        self._catalog_deadline = 0
        for item in self.catalog.get_children():
            self.catalog.delete(item)
        self.catalog.pack_forget()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self.result.pack_forget()

    def _ask_catalog(self):
        self._clear()
        self.stage = "ask_catalog"
        self._copy("读取当前独立工作区的目录？", "只读取会话名称。此步不会显示消息正文。", "取消", "确认读取目录")

    def _back(self):
        if self.stage == "ask_thread" and monotonic() < self._catalog_deadline:
            self._choice = None
            self._show_catalog()
        elif self.stage == "ask_thread":
            self._ask_catalog()
        elif self.stage == "shown":
            self._ask_catalog()
        else:
            self.window.destroy()

    def _advance(self):
        if self.stage == "ask_catalog":
            self._start(None)
        elif self.stage == "catalog":
            if monotonic() >= self._catalog_deadline:
                self._ask_catalog()
                return
            indices = self.catalog.selection()
            if len(indices) == 1:
                index = int(indices[0])
                self._choice = self._rows[index]
                title = _row_title(self._choice.title)
                self.stage = "ask_thread"
                self.catalog.pack_forget()
                self._copy("重新读取选中的当前会话？",
                           f"目录第 {index + 1} 条：{title}\n仅重新读取此刻的数据，不代表是以前的文件或记录。",
                           "返回目录", "确认读取这条会话")
            else:
                self.note.configure(text="请从目录选一条会话。")
        elif self.stage == "ask_thread" and self._choice is not None:
            if monotonic() >= self._catalog_deadline:
                self._ask_catalog()
                return
            choice = self._choice
            self._clear()
            self._start(choice)

    def _start(self, choice):
        # Throttle the evidence window to one outstanding I/O and a fresh
        # delivery object. Never capture a Tk object in the worker.
        if self._request is not None:
            return
        delivery = self._request = _Delivery()
        self._choice = choice
        self.stage = "reading"
        self._copy("正在只读核对…", "等待本次读取。不使用以前的目录或结果。", "关闭")
        try:
            self._worker = Thread(target=_read, args=(delivery, choice.id if choice else None),
                                  name="disposable-current-only-reader", daemon=True)
            self._worker.start()
        except (RuntimeError, OSError):
            self._finish_failed()
        else:
            self._timer = self.window.after(25, self._poll)

    def _poll(self):
        self._timer = None
        if self.stage != "reading" or self._request is None:
            return
        value = self._request.take()
        if value is _WAIT:
            self._timer = self.window.after(25, self._poll)
            return
        self._request.close()
        self._request = None
        selected, self._choice = self._choice, None
        if selected is None and type(value) is reader.CurrentCatalog:
            rows = value.threads
            if (type(rows) is tuple and len(rows) <= 32 and all(map(_valid_thread, rows))
                    and len({row.id for row in rows}) == len(rows)):
                self._rows = rows
                self._catalog_deadline = monotonic() + _CATALOG_SECONDS
                for index, row in enumerate(rows):
                    self.catalog.insert("", "end", iid=str(index), values=(index + 1, _row_title(row.title)))
                self._show_catalog()
                return
        if selected is not None and type(value) is reader.CurrentConversation:
            row, messages = value.thread, value.messages
            if (_valid_thread(row) and row.id == selected.id and row.title == selected.title
                    and type(messages) is tuple and len(messages) <= 64
                    and all(type(msg) is reader.CurrentMessage and _valid_id(msg.id)
                            and type(msg.text) is str and 1 <= len(msg.text) <= 8192 and "\0" not in msg.text
                            for msg in messages)
                    and len({msg.id for msg in messages}) == len(messages)):
                self.stage = "shown"
                self._copy("本次只读结果", "仅显示这次读到的本机记录。不证明会话与先前相同。", "返回")
                self.text.configure(state="normal")
                self.text.insert("1.0", "\n\n".join(msg.text for msg in messages) or "当前没有已保存的记录")
                self.text.configure(state="disabled")
                self.result.pack(fill="both", expand=True, before=self.back.master)
                return
        self._finish_failed()

    def _show_catalog(self):
        self._cancel_timer()
        self.stage = "catalog"
        self._catalog_expiry()
        if self.stage != "catalog":
            return
        self.catalog.pack(fill="both", expand=True, before=self.back.master)
        self._copy("本次读取到的目录", "请选择会话再单独确认读取。" if self._rows else "当前没有可查看的会话。",
                   "关闭", "核对选中的会话" if self._rows else None)

    def _finish_failed(self):
        if self._request is not None:
            self._request.close()
            self._request = None
        self._clear()
        self.stage = "unavailable"
        self._copy("本次未能核对当前工作区", "没有显示正文。请先关闭此窗口；如需再看，请重新选择并确认。", "关闭")

    def _destroy(self, event):
        if event.widget is not self.window:
            return
        self.stage = "closed"
        self._rows = ()
        self._choice = None
        if self._request is not None:
            self._request.close()
            self._request = None
        if self._timer is not None:
            self.window.after_cancel(self._timer)
            self._timer = None
