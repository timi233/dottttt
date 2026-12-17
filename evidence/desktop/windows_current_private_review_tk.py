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
        self._client_size = (0, 0)

        self.window = win = tk.Toplevel(parent, name=_NAME)
        win.title("当前工作区 · 只读验收")
        win.transient(parent)
        self._compact = parent.winfo_screenheight() <= 420
        box = self.box = ttk.Frame(win, padding=8 if self._compact else 18)
        box.pack(fill="both", expand=True)
        # Reserve the bottom action row before allocating the scrollable
        # body. A low screen may shrink the body, not the exit controls.
        buttons = ttk.Frame(box)
        buttons.pack(side="bottom", anchor="e", pady=(4, 0))
        wrap = min(450, max(220, parent.winfo_screenwidth() - 96))
        self.heading = ttk.Label(box, font="TkHeadingFont", wraplength=wrap)
        self.heading.pack(anchor="w")
        self.note = ttk.Label(box, wraplength=wrap, justify="left")
        self.note.pack(anchor="w", pady=(3, 4) if self._compact else (6, 8))
        self.scope = ttk.Label(box, wraplength=wrap, justify="left",
                               text="仅查看此刻的本机独立工作区。不写入、不连接手机或模型，也不能核实它是否和以前是同一份。")
        self.scope.pack(anchor="w", pady=(0, 4) if self._compact else (0, 10))
        self.catalog = ttk.Treeview(box, columns=("number", "title"), show="headings", selectmode="browse", height=6)
        self.catalog.heading("number", text="序号")
        self.catalog.heading("title", text="当前目录中的会话")
        self.catalog.column("number", width=46, stretch=False)
        self.catalog.column("title", width=300)
        self.catalog.bind("<space>", self._select_cursor)
        self.result = ttk.Frame(box)
        scroll = ttk.Scrollbar(self.result, orient="vertical")
        self.text = tk.Text(self.result, height=8, width=42, wrap="word", state="disabled",
                            takefocus=True, yscrollcommand=scroll.set)
        scroll.configure(command=self.text.yview)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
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
        focus = self.window.focus_get()
        owns_focus = focus is not None and focus.winfo_toplevel() is self.window
        if owns_focus:
            # Transfer before unmapping the button that fired the action.
            self.back.focus_set()
        self.heading.configure(text=heading)
        self.note.configure(text=note)
        if self._compact and self.stage in ("catalog", "shown"):
            self.scope.pack_forget()
        elif not self.scope.winfo_manager():
            self.scope.pack(anchor="w", pady=(0, 4) if self._compact else (0, 10))
        self.back.configure(text=back)
        if go is None:
            self.go.pack_forget()
        else:
            self.go.configure(text=go)
            if not self.go.winfo_manager():
                self.go.pack(side="left", padx=(8, 0))
        self._fit_content()
        if owns_focus and self.window.focus_get() is None:
            # Some window managers drop a focus which was being unmapped
            # during this synchronous resize. Restore within this dialog.
            self.back.focus_force()

    def _fit_content(self):
        win = self.window
        # A WM size hint alone does not constrain a mapped Tk window on
        # every surface. Limit the client area explicitly when it overflows.
        # The footer is already reserved and the text owns its viewport.
        win.update_idletasks()
        max_width = max(1, win.winfo_screenwidth() - 28)
        max_height = max(1, win.winfo_screenheight() - 38)
        old_width, old_height = self._client_size
        # Do not jump to a smaller window when the active button is
        # replaced; changing size in that gap can drop keyboard focus.
        width = min(max_width, max(old_width, win.winfo_reqwidth(), 400))
        height = min(max_height, max(old_height, win.winfo_reqheight(), 290))
        size = width, height
        if self._client_size != size:
            self._client_size = size
            win.geometry(f"{width}x{height}")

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

    def _select_cursor(self, _event):
        if self.stage == "catalog":
            item = self.catalog.focus()
            if item:
                # Space marks the visually focused row only. It performs
                # no read and cannot confirm the later request.
                self.catalog.selection_set(item)
        return "break"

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
                self.text.configure(state="normal")
                self.text.insert("1.0", "\n\n".join(msg.text for msg in messages) or "当前没有已保存的记录")
                self.text.configure(state="disabled")
                self.result.pack(fill="both", expand=True)
                self._copy("本次只读结果", "不证明与以前相同。Tab 进正文，PgDn 翻页。", "返回")
                return
        self._finish_failed()

    def _show_catalog(self):
        self._cancel_timer()
        self.stage = "catalog"
        self._catalog_expiry()
        if self.stage != "catalog":
            return
        self.catalog.pack(fill="both", expand=True)
        self._copy("本次读取到的目录",
                   "方向键移动，空格选中。读取正文前仍须单独确认。" if self._rows else "当前没有可查看的会话。",
                   "关闭", "核对选中的会话" if self._rows else None)
        if self._rows and not self.catalog.focus():
            # Put the keyboard cursor on the first item, not a selection
            # and not permission. Space/arrows are still user actions.
            self.catalog.focus("0")
            self.catalog.see("0")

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
