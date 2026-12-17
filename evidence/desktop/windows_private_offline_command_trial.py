"""Private Tk rehearsal for an in-process command session. Not an app route.

Only the isolated harness provides the session module. No path, locator,
server, transport, model, settings, file picker, CLI or installer entry.
"""
from dataclasses import dataclass
import re
from threading import current_thread, main_thread
from time import monotonic
from weakref import WeakKeyDictionary


_NAME = "private_offline_command_trial"
_STARTUP_SECONDS = 8
_ACTIVE = WeakKeyDictionary()
_MAX_TITLE = 160
_MAX_TEXT = 8192
_MAX_RECAP_ROWS = 64
_ID = re.compile(r"[a-f0-9]{32}")


@dataclass(frozen=True)
class _Pending:
    kind: str
    ticket: object
    exact: str


class CommandTrial:
    def __init__(self, parent, *, commands):
        import tkinter as tk
        from tkinter import ttk

        if (current_thread() is not main_thread() or type(parent) is not tk.Tk
                or _NAME in parent.children or parent.grab_current() is not None
                or parent in _ACTIVE):
            raise ValueError("isolated desktop with no active or unresolved command trial required")
        self.commands = commands
        self.phase = "review"
        self.session = self.pending = self.conversation = self._timer = None
        self._deadline = None
        self._unknown_write = self._close_confirm = False
        self._write_locked = self._discard_on_clean_exit = False

        win = self.window = tk.Toplevel(parent, name=_NAME)
        win.title("独立离线工作区 · 验收专用")
        win.transient(parent)
        outer = self.outer = ttk.Frame(win, padding=18)
        outer.pack(fill="both", expand=True)
        width = min(440, max(220, parent.winfo_screenwidth() - 100))
        self.heading = ttk.Label(outer, text="创建并离线打开空白工作区？", font="TkHeadingFont",
                                 wraplength=width)
        self.heading.pack(anchor="w")
        self.notice = ttk.Label(outer, wraplength=width, justify="left",
                                text="不会切换原窗口，也不会转移原会话、文件、设置或未保存的草稿。")
        self.notice.pack(anchor="w", pady=(6, 8))
        self.limits = ttk.Label(outer, wraplength=width, justify="left",
                                text="仅本机验收。不连接手机，不请求模型，不会记住此次选择。")
        self.limits.pack(anchor="w")
        self.body = ttk.Frame(outer)

        self.setup = ttk.Frame(self.body)
        self.setup.pack(fill="x")
        ttk.Label(self.setup, text="新会话名称").pack(anchor="w")
        self.title = ttk.Entry(self.setup, width=32)
        self.title.pack(fill="x", pady=4)
        self.create = ttk.Button(self.setup, text="新建离线会话", command=self._create)
        self.create.pack(anchor="w")

        self.editor = ttk.Frame(self.body)
        self.draft = tk.Text(self.editor, height=4, width=38, wrap="word", undo=True)
        self.draft.pack(fill="x")
        actions = ttk.Frame(self.editor)
        actions.pack(fill="x", pady=(4, 6))
        self.save = ttk.Button(actions, text="保存草稿为本机记录", command=self._save)
        self.save.pack(side="left")
        self.read = ttk.Button(actions, text="只读回顾", command=self._read)
        self.read.pack(side="left", padx=6)
        self.recap_frame = ttk.LabelFrame(self.editor, text="只读回顾 · 已保存的本机记录")
        self.recap = tk.Text(self.recap_frame, height=5, width=38, state="disabled", wrap="word")
        self.recap.pack(fill="x", pady=4, padx=4)

        controls = ttk.Frame(outer)
        controls.pack(anchor="e", pady=(12, 0))
        self.back = ttk.Button(controls, text="返回原窗口", default="active", command=self._back)
        self.back.pack(side="left")
        self.accept = ttk.Button(controls, text="创建并离线打开", command=self._begin)
        self.accept.pack(side="left", padx=(8, 0))
        self.discard = ttk.Button(controls, text="确认关闭并丢弃草稿", command=self._leave)
        for key in ("<Return>", "<KP_Enter>"):
            self.back.bind(key, self._key(self._back))
            self.accept.bind(key, self._key(self._begin))
        win.bind("<Escape>", self._key(self._back))
        win.bind("<Destroy>", self._destroy)
        win.protocol("WM_DELETE_WINDOW", self._back)
        win.grab_set()
        self.back.bind("<Map>", lambda event: self.back.focus_set())

    @staticmethod
    def _key(run):
        def key(_event):
            run()
            return "break"
        return key

    def _copy(self, heading, note):
        self.heading.configure(text=heading)
        self.notice.configure(text=note)

    def _begin(self):
        if self.phase != "review":
            return
        self.phase = "starting"
        self.window.grab_release()
        self.accept.state(["disabled"])
        self.accept.pack_forget()
        self.back.configure(text="取消本次打开")
        self._copy("正在核对本机工作区…", "即使本机文件已建好，也还不能操作。原窗口仍可使用。")
        self._deadline = monotonic() + _STARTUP_SECONDS
        try:
            candidate = self.commands.start_private_offline(confirmed=True)
            if type(candidate) is not self.commands._PrivateOfflineSession:
                raise ValueError("not the exact private command session")
            self.session = candidate
        except Exception:
            self._finish("未能打开独立工作区", "没有切换原窗口。不会自动重试。")
            return
        _ACTIVE[self.window.master] = self.session
        self._timer = self.window.after(30, self._poll)

    def _poll(self):
        self._timer = None
        if self.phase in ("closed", "finished"):
            return
        api = self.commands
        try:
            state = self.session.status()
            if self.phase == "closing":
                if state is api.SessionState.CLOSED:
                    _ACTIVE.pop(self.window.master, None)
                    if self._discard_on_clean_exit:
                        self.draft.delete("1.0", "end")
                        self.draft.edit_reset()
                    self._finish("本机离线会话已退出", "原窗口未切换。" + self._write_notice())
                    return
                if state is api.SessionState.UNAVAILABLE:
                    _ACTIVE.pop(self.window.master, None)
                    self._finish("本次打开未完成", "没有可用的离线会话。不会重试。" + self._write_notice())
                    return
                if state is api.SessionState.UNCERTAIN:
                    self._finish("无法确认工作区已退出", "不要重复打开。" + self._write_notice())
                    return
                # STARTING/READY can be late snapshots. Never reopen.
            elif state is api.SessionState.READY:
                if self.phase == "starting":
                    if monotonic() >= self._deadline:
                        self._leave()
                        return
                    self.phase = "open"
                    self.body.pack(fill="both", expand=True, before=self.back.master, pady=(8, 0))
                    self.back.configure(text="退出离线窗口")
                    self._copy("本机离线会话可操作（验收）", "先新建一条会话。不会调用模型，也不会发送给手机。")
                if self.pending is not None and not self._close_confirm:
                    self._poll_reply()
            elif state is api.SessionState.STARTING and self.phase == "starting":
                if monotonic() >= self._deadline:
                    self._leave()
                    return
            elif state in (api.SessionState.CLOSED, api.SessionState.UNAVAILABLE):
                self._mark_unconfirmed()
                _ACTIVE.pop(self.window.master, None)
                self._close_confirm = False
                self._finish("离线会话不可用", "未切换原窗口。不会继续操作。" + self._write_notice())
                return
            elif state is api.SessionState.UNCERTAIN:
                self._mark_unconfirmed()
                self._finish("无法核实离线会话状态", "不会继续操作或重试。" + self._write_notice())
                return
            else:
                self._leave()
                return
        except Exception:
            self._mark_unconfirmed()
            # Actual retirement is never inferred from a start/poll exception.
            if self.phase == "closing":
                self._finish("无法确认工作区已退出", "不要重复打开。" + self._write_notice())
            else:
                self._leave()
            return
        if self.phase != "finished":
            self._timer = self.window.after(30, self._poll)

    def _submit(self, kind, exact):
        if self.phase != "open" or self._close_confirm or self.pending is not None:
            return
        if kind != "read" and self._write_locked:
            return
        try:
            if kind == "create":
                ticket = self.session.create_conversation(exact)
            elif kind == "read":
                ticket = self.session.read_conversation(self.conversation)
            else:
                ticket = self.session.save_message(self.conversation, exact)
            if type(ticket) is not self.commands.Ticket:
                raise ValueError("no command admission")
        except Exception:
            self._reject(kind)
            return
        self.pending = _Pending(kind, ticket, exact)
        self._copy("正在本机处理…", "等待这一次的回执，不会自动再次提交。")
        self._buttons()

    def _create(self):
        value = self.title.get().strip()
        if self.conversation is None:
            if self._valid_title(value):
                self._submit("create", value)
            elif self.phase == "open":
                self._copy("请填写会话名称", "使用一行，不超过 160 字。")

    def _read(self):
        if self.conversation is not None:
            self._submit("read", self.conversation)

    def _save(self):
        if self.phase != "open" or self._close_confirm or self.pending is not None:
            return
        exact = self.draft.get("1.0", "end-1c")
        if self.conversation is not None and self._valid_text(exact):
            self.draft.edit_modified(False)
            self._submit("save", exact)
        elif self.phase == "open":
            self._copy("未提交草稿", "请输入有效文字，较长的记录可分开保存。")

    @staticmethod
    def _valid_title(value):
        return (type(value) is str and 1 <= len(value) <= _MAX_TITLE and value.isprintable()
                and bool(value.strip()))

    @staticmethod
    def _valid_text(value):
        if type(value) is not str or not value.strip() or "\x00" in value or len(value) > _MAX_TEXT:
            return False
        try:
            return len(value.encode("utf-8")) <= _MAX_TEXT
        except UnicodeError:
            return False

    @staticmethod
    def _id(value):
        return type(value) is str and _ID.fullmatch(value) is not None

    def _exact_message(self, row, conversation):
        return (type(row) is self.commands.Message and self._id(row.id)
                and type(row.conversation_id) is str and row.conversation_id == conversation
                and self._valid_text(row.text))

    def _exact_conversation(self, row):
        return (type(row) is self.commands.Conversation and self._id(row.id)
                and self._valid_title(row.title) and type(row.messages) is tuple
                and len(row.messages) <= _MAX_RECAP_ROWS
                and all(self._exact_message(message, row.id) for message in row.messages)
                and len({message.id for message in row.messages}) == len(row.messages))

    def _poll_reply(self):
        wait = self.pending
        reply = self.session.poll(wait.ticket)
        if reply is None:
            return
        api = self.commands
        self.pending = None
        if self.session.status() is not api.SessionState.READY:
            self._reject(wait.kind)
            self._leave()
            return
        if type(reply) is not api.Reply or reply.ticket is not wait.ticket:
            self._reject(wait.kind)
            return
        result = reply.value
        shown = False
        if wait.kind == "create" and reply.outcome is api.ReplyOutcome.CREATED:
            if self._exact_conversation(result) and result.title == wait.exact and not result.messages:
                self.conversation = result.id
                self.setup.pack_forget()
                self.editor.pack(fill="x")
                self._copy("已新建空白会话", "输入文字可保存为本机记录；这里不会生成模型回复。")
                shown = True
        elif wait.kind == "save" and reply.outcome is api.ReplyOutcome.SAVED:
            if self._exact_message(result, self.conversation) and result.text == wait.exact:
                if not self.draft.edit_modified() and self.draft.get("1.0", "end-1c") == wait.exact:
                    self.draft.delete("1.0", "end")
                    self.draft.edit_reset()
                    self.draft.edit_modified(False)
                self.recap_frame.pack_forget()
                self._copy("本机记录已保存", "如需查看已保存的内容，请打开只读回顾。")
                shown = True
        elif wait.kind == "read" and reply.outcome is api.ReplyOutcome.READ:
            if self._exact_conversation(result) and result.id == wait.exact == self.conversation:
                self.recap.configure(state="normal")
                self.recap.delete("1.0", "end")
                self.recap.insert("1.0", "\n\n".join(row.text for row in result.messages) or "暂无已保存记录")
                self.recap.configure(state="disabled")
                self.recap_frame.pack(fill="x")
                self._copy("只读回顾", "显示已保存记录，不会改动草稿，也不能确认某次未核实的保存。")
                shown = True
        if not shown:
            self._reject(wait.kind)
        else:
            self._buttons()

    def _reject(self, kind):
        if kind == "read":
            self._copy("未能核对本机记录", "回顾未更新。草稿没有改动。")
        else:
            self._unknown_write = self._write_locked = True
            self._copy("本次写入结果未核实", "保留草稿，不会自动重试。这次会话仅可只读回顾或退出。")
        self._buttons()

    def _mark_unconfirmed(self):
        if self.pending is not None and self.pending.kind != "read":
            self._unknown_write = self._write_locked = True
        self.pending = None

    def _buttons(self):
        for button in (self.create, self.save, self.read):
            live = self.phase == "open" and self.pending is None and not self._close_confirm
            button.state(["!disabled"] if live and (button is self.read or not self._write_locked)
                         else ["disabled"])

    def _write_notice(self):
        return " 有一次写入结果未核实，不代表没有写入。" if self._unknown_write else ""

    def _finish(self, heading, note):
        self.phase = "finished"
        self._close_confirm = False
        self.discard.pack_forget()
        self.back.configure(text="返回原窗口")
        # Preserve unsaved editor text on failure; it stays copyable only.
        self._buttons()
        self._copy(heading, note)

    def _back(self):
        if self.phase in ("review", "finished"):
            if self.phase == "finished" and self.draft.get("1.0", "end-1c"):
                self._review_close()
            else:
                self.window.destroy()
        elif self.phase == "open":
            if self._close_confirm:
                self._close_confirm = False
                self.discard.pack_forget()
                self._copy("继续在独立窗口编辑", "原窗口仍可使用。" + self._write_notice())
                self.back.configure(text="退出离线窗口")
                self._buttons()
            elif self.draft.get("1.0", "end-1c"):
                self._review_close()
            else:
                self._leave()
        elif self.phase == "starting":
            self._leave()

    def _review_close(self):
        if self._close_confirm:
            self._close_confirm = False
            self.discard.pack_forget()
            self.back.configure(text="返回原窗口" if self.phase == "finished" else "退出离线窗口")
            self._buttons()
            return
        self._close_confirm = True
        self._copy("退出会丢弃这份未保存草稿", "原窗口的草稿不会受影响。" + self._write_notice())
        self.back.configure(text="保留草稿")
        self.discard.pack(side="left", padx=(8, 0))
        self.back.focus_set()
        self._buttons()

    def _leave(self):
        if self.phase in ("closed", "closing", "finished"):
            if self.phase == "finished" and self._close_confirm:
                self.window.destroy()
            return
        self._discard_on_clean_exit = self._close_confirm
        self.phase = "closing"
        self._mark_unconfirmed()
        self.discard.pack_forget()
        self.back.configure(text="等待退出")
        self._buttons()
        self._copy("已请求退出，尚未确认", "不会再显示迟到的结果。" + self._write_notice())
        try:
            self.session.close()
        except Exception:
            self._finish("无法确认工作区已退出", "不要重复打开。" + self._write_notice())
            return
        if self._timer is None:
            self._timer = self.window.after(30, self._poll)

    def _destroy(self, event):
        if event.widget is not self.window:
            return
        closing = self.phase in ("starting", "open")
        self.phase = "closed"
        self._mark_unconfirmed()
        if self._timer is not None:
            self.window.after_cancel(self._timer)
            self._timer = None
        if closing and self.session is not None:
            try:
                self.session.close()
            except Exception:
                pass  # Do not clear the per-root guard on unknown teardown.
