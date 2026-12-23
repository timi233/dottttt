"""Owner-mounted, single-message native review. No provider I/O or persisted settings here."""
from datetime import datetime, timezone
import re
import sqlite3
from uuid import UUID

from assistant_desktop import _matches_chat_turn_receipt, thread_path, TURN_LABELS
from assistant_proposal import propose

_TITLE = "本条用本机模型…"
_EXPLAIN = ("仅发送下方这一条正文和固定的系统说明。不发送聊天历史、记忆或附件；不执行任务。"
            "目标是本机服务，该服务仍可能将内容转发到别处。")
_REVIEW_AGAIN = "消息、会话或发送范围已变化。没有重新发送；请重新核对。"


class NativeTextEntry:
    """Called only by the private owned Unix host, never discovered through an HTTP setting."""
    def __init__(self, app, owner):
        self.app, self.owner = app, owner
        self.closed = False
        self.dialog = self.offer = self.review = self.running = None
        self.model_var = self.port_var = None
        self._last_target = ("", "")  # window-only suggestion, never authority
        self.epoch = 0
        self.pending = {}
        self.sync_job = None
        heading = app.attachment_history_button.master
        self.button = app.ttk.Button(heading, text=_TITLE, command=self.open)
        # Use the conversation header instead of crowding the narrow composer's
        # primary Send, separate chat and reminder-timezone controls.
        self.button.pack(side="right", before=heading.pack_slaves()[0], padx=(4, 0))
        app._ordinary_native_text = self
        # A Tcl edit trace is synchronous, including paste/undo and programmatic edits.
        # A queued <<Modified>> event cannot invalidate an in-flight owner in time.
        self._edit_trace = app.root.register(self._editor_command)
        app.root.tk.call("trace", "add", "execution", str(app.compose), "enter", self._edit_trace)
        self._tab_bind = app.tabs.bind("<<NotebookTabChanged>>", lambda _event: self.changed(), add="+")
        self._unmap_bind = app.root.bind("<Unmap>", lambda event: self.changed() if event.widget is app.root else None,
                                         add="+")
        self._destroy_bind = app.root.bind("<Destroy>", self._destroyed, add="+")
        self.sync()

    def _destroyed(self, event):
        if event.widget is self.app.root:
            self.close()

    def _editor_command(self, invocation, _op):
        if self.closed:
            return
        tk = self.app.root.tk
        command = tk.call("lindex", invocation, 1)
        if command in ("insert", "delete", "replace") or (
                command == "edit" and tk.call("lindex", invocation, 2) in ("undo", "redo")):
            self.changed()

    def changed(self):
        """Main-thread edge: any edit/switch retires the prior lease even on A→B→A."""
        if self.closed:
            return
        self.epoch += 1
        if self.review is not None or self.running is not None:
            self.owner.invalidate()
        if self.dialog is not None:
            self._dismiss()
        if self.sync_job is None:
            self.sync_job = self.app.root.after_idle(self._idle_sync)

    def _idle_sync(self):
        self.sync_job = None
        self.sync()

    def _scope(self):
        a = self.app
        thread = a.chat_id
        return (bool(thread) and a.root.winfo_viewable() and a.tabs.select() == str(a.chat_tab)
                and a.snapshot.get("turn_resume_enabled") is True
                and a._thread_visit_current(thread, a._attachment_selection_revision)
                and not a.attachment_drafts.get(thread) and thread not in a.attachment_pending
                and not a.attachment_resume_rows.get(thread) and thread not in a.unacknowledged_turns
                and not a._attachment_resume_dialog and not any(row.get("state") == "pending" for row in a.chat_proposals)
                and not any(key[0] == thread for key in a.uncertain_proposals)
                and not (a.tracked_turn and a.tracked_turn.get("retryable"))
                and not ({"retry-turn", "create", "attach-read", "decide-proposal", "check-proposal"} & a.active))

    def _raw(self):
        return self.app.compose.get("1.0", "end-1c")

    def _text_ok(self, text):
        # A literal, reviewable payload. No silent trimming or invisible direction overrides.
        import unicodedata
        return (0 < len(text) <= 8000 and bool(text.strip())
                and not any(unicodedata.category(c) in ("Cf", "Cs") or
                            (unicodedata.category(c) == "Cc" and c not in "\n\t") for c in text))

    def _origin(self, thread, visit):
        return (not self.closed and self.app.chat_id == thread
                and self.app._thread_visit_current(thread, visit))

    def _recoverable(self):
        thread = self.app.chat_id
        pending = self.pending.get(thread)
        if pending and self._raw() in ("", pending[1]):
            return pending
        turn = self.app.tracked_turn or {}
        if (turn.get("origin") == "native_once" and turn.get("retryable") is False
                and turn.get("thread_id") == thread and turn.get("state") in ("pending", "running", "unknown")):
            op, text = turn.get("id"), (turn.get("user_message") or {}).get("text")
            try:
                if str(UUID(op)) == op and isinstance(text, str) and self._raw() in ("", text):
                    return (op, text)
            except (TypeError, ValueError, AttributeError):
                pass
        return None

    def sync(self):
        if self.closed:
            return
        a = self.app
        scope = self._scope()
        if self.review is not None and not scope:
            self.changed()
        if self.running is not None and not scope:
            self.owner.invalidate()
        pending = self._recoverable()
        if pending:
            self.button.configure(text="核对本条状态", state="normal" if self.dialog is None
                                  and not self.running and a._thread_visit_current(a.chat_id, a._attachment_selection_revision)
                                  and ("native-text-check", pending[0]) not in a.active else "disabled")
        else:
            self.button.configure(text=_TITLE, state="normal" if scope and self.dialog is None
                                  and self.running is None and "send" not in a.active
                                  and self._text_ok(self._raw()) else "disabled")

    def open(self):
        a = self.app
        if self.closed or self.running or self.dialog is not None:
            return
        lookup = self._recoverable()
        if lookup is not None:
            self._check(a.chat_id, a._attachment_selection_revision, *lookup, clear_epoch=self.epoch)
            return
        if not self._scope() or "send" in a.active:
            return
        text = self._raw()
        if not self._text_ok(text):
            a.status.set("请输入一条可完整显示的正文，不要包含隐藏控制符。")
            return
        # Use the same pure local recognizer: a proposal is not a chat-model request.
        outcome = propose(text, now=datetime.now(timezone.utc), tz=timezone.utc)
        if outcome.get("status") != "abstain":
            a.status.set("这句话属于提醒或跟进。请用普通「发送」查看本机提议。")
            return
        self.review = (a.chat_id, a._attachment_selection_revision, self.epoch, text)
        w = a.tk.Toplevel(a.root)
        self.dialog = w
        w.title("本条消息 · 本机模型")
        w.transient(a.root)
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        w.bind("<Escape>", lambda _event: self.cancel())
        w.bind("<Destroy>", lambda ev: self._closed_dialog(w) if ev.widget is w else None)
        self._frame = a.ttk.Frame(w, padding=16)
        self._frame.pack(fill="both", expand=True)
        self._label("选择接收这一条文字的本机服务。仅用于本次，不会修改普通聊天或附件设置。")
        self._label("请填写已启动服务的模型名和端口；本窗口可带入上次选择，仍需逐条确认。不会自动探测、安装或下载。")
        self.model_var = a.tk.StringVar(w, value=self._last_target[0])
        self.port_var = a.tk.StringVar(w, value=self._last_target[1])
        for name, variable in (("模型名", self.model_var), ("127.0.0.1 端口", self.port_var)):
            self._label(name)
            a.ttk.Entry(self._frame, textvariable=variable, width=38).pack(fill="x")
        self.hint = a.ttk.Label(self._frame, text="", wraplength=380, justify="left")
        self.hint.pack(anchor="w", pady=(4, 0))
        self._buttons("核对本条发送…", self._prepare)
        w.grab_set()
        self.sync()

    def _label(self, text):
        label = self.app.ttk.Label(self._frame, text=text, justify="left", wraplength=385)
        label.pack(anchor="w", fill="x", pady=(2, 4))
        return label

    def _buttons(self, name, command):
        a = self.app
        bar = a.ttk.Frame(self._frame)
        bar.pack(fill="x", pady=(9, 0))
        a.ttk.Button(bar, text=name, command=command).pack(side="right")
        cancel = a.ttk.Button(bar, text="取消", command=self.cancel)
        cancel.pack(side="right", padx=(0, 5))
        cancel.focus_set()

    def _valid_review(self):
        if self.review is None or self.dialog is None or self.closed:
            return False
        thread, visit, epoch, text = self.review
        return (self.epoch == epoch and self._origin(thread, visit) and self._raw() == text
                and self._scope() and "send" not in self.app.active)

    def _prepare(self):
        if not self._valid_review():
            self.cancel()
            return
        a = self.app
        thread, _visit, epoch, text = self.review
        model, port = self.model_var.get(), self.port_var.get()
        if not re.fullmatch("[1-9][0-9]{0,4}", port):
            self.hint.configure(text="请填写有效的本机端口。")
            return
        try:
            offer = self.owner.prepare(thread, epoch, text, model, int(port))
        except (ValueError, RuntimeError, OSError, sqlite3.Error):
            self.hint.configure(text="不能使用这个目标。请核对本机模型名、端口及工作区状态。")
            return
        if (offer.text != text or offer.model != model or offer.port != int(port)
                or offer.thread_id != thread):
            self.cancel()
            return
        self.offer = offer
        for child in self._frame.winfo_children():
            child.destroy()
        for variable in (self.model_var, self.port_var):
            variable.trace_add("write", self._target_changed)
        self._label(f"目标：127.0.0.1:{offer.port}   模型：{offer.model}")
        self._label(_EXPLAIN)
        self._label(f"将要发送的完整正文（{len(text)} 字符）：")
        from tkinter.scrolledtext import ScrolledText
        preview = ScrolledText(self._frame, wrap="word", height=6, width=48, takefocus=True)
        preview.insert("1.0", text)
        preview.configure(state="disabled")
        preview.pack(fill="both", expand=True)
        self._buttons("仅发送这一条", self._confirm)

    def _target_changed(self, *_):
        if self.offer is not None:
            self.changed()

    def _closed_dialog(self, window):
        if self.dialog is window:
            self.dialog = self.review = self.offer = None
            self.model_var = self.port_var = None
            self.owner.invalidate()
            self.sync()

    def _dismiss(self):
        w, self.dialog = self.dialog, None
        self.review = self.offer = None
        self.model_var = self.port_var = None
        if w is not None:
            w.destroy()

    def cancel(self):
        if self.dialog is not None:
            self.owner.invalidate()
            self._dismiss()
            self.sync()

    def _confirm(self):
        if not self._valid_review() or self.offer is None:
            self.cancel()
            return
        a, offer, review = self.app, self.offer, self.review
        if not self.owner.approve(offer):
            self.cancel()
            a.status.set(_REVIEW_AGAIN)
            return
        self._last_target = (offer.model, str(offer.port))
        self._dismiss()
        self.running = offer
        thread, visit, epoch, text = review

        def finish(state):
            self.running = None
            saved = state == "complete"
            if saved or state in ("unknown", "already_used"):
                self.pending[thread] = (offer.operation, text)
            if self._origin(thread, visit):
                if saved:
                    # Read the exact persisted turn before clearing even an unchanged draft.
                    self._check(thread, visit, offer.operation, text, clear_epoch=epoch)
                else:
                    a.status.set({"unknown": "尚未确认本条的结果。可核对本条状态，不会重发。",
                                  "already_used": "本条授权已使用；只能核对状态。",
                                  "not_authorized": "这次授权已失效，未发送或重新发送。",
                                  "unavailable": "未能连接所选本机服务。没有自动重试。"
                                 }.get(state, "尚未确认本条结果，没有自动重试。"))
            self.sync()
        def received(result):
            finish(result.state if getattr(result, "operation", None) == offer.operation
                   and getattr(result, "state", None) in
                   ("complete", "unknown", "already_used", "not_authorized", "unavailable") else "unknown")
        if not a.run("send", lambda: self.owner.run(offer), received,
                     on_error=lambda _msg: finish("unknown"), notice="正在处理本条授权。可切换会话；不会自动重发。"):
            self.running = None
            self.owner.invalidate()
            self.sync()

    def _check(self, thread, visit, operation, text, *, clear_epoch=None):
        if not self._origin(thread, visit):
            return
        from assistant_desktop import _TASK_ID
        def checked(doc):
            if not self._origin(thread, visit):
                return
            turn = doc.get("turn") if isinstance(doc, dict) else None
            if (not _matches_chat_turn_receipt(doc, thread, operation, text) or turn.get("origin") != "native_once"
                    or turn.get("retryable") is not False or turn.get("max_attempts") != 1):
                failed()
                return
            state = turn.get("state")
            if state == "complete":
                msg = turn.get("assistant_message")
                if (not isinstance(msg, dict) or msg.get("role") != "assistant" or msg.get("thread_id") != thread
                        or not _TASK_ID.fullmatch(str(msg.get("id"))) or not isinstance(msg.get("text"), str)):
                    failed()
                    return
                self.pending.pop(thread, None)
                notice = "本机模型的回复已保存到本会话。"
            else:
                notice = "本条原话已保存。" + TURN_LABELS.get(state, "尚未确认本条结果。") + " 不会自动重发。"
            if self._raw() == text and clear_epoch == self.epoch:
                self.app.compose.delete("1.0", "end")
            self.app.status.set(notice)
            self.app.load_history(thread, ready_notice=notice, on_error=lambda _msg: None)
            self.app.load_tracked_turn(thread)
            self.sync()
        def failed(_msg=None):
            if self._origin(thread, visit):
                self.app.status.set("未能核对本条状态。没有重新发送。")
        self.app.run(("native-text-check", operation),
                     lambda: self.app.api.request(thread_path(thread) + "/turns/" + operation),
                     checked, on_error=failed)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self._last_target = ("", "")
        self.owner.close()
        a = self.app
        if self.sync_job is not None:
            a.root.after_cancel(self.sync_job)
            self.sync_job = None
        try:
            a.root.tk.call("trace", "remove", "execution", str(a.compose), "enter", self._edit_trace)
            a.root.deletecommand(self._edit_trace)
            a.root.unbind("<Destroy>", self._destroy_bind)
            a.root.unbind("<Unmap>", self._unmap_bind)
            a.tabs.unbind("<<NotebookTabChanged>>", self._tab_bind)
            self._dismiss()
            self.button.destroy()
        except a.tk.TclError:
            pass
        if getattr(a, "_ordinary_native_text", None) is self:
            a._ordinary_native_text = None
