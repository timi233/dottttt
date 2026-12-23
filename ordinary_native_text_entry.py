"""Owner-mounted single-message review; optional address-book preference is never approval."""
from datetime import datetime, timezone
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
    def __init__(self, app, owner, *, preferences=None):
        self.app, self.owner, self.preferences = app, owner, preferences
        self._pref_view = None
        self._pref_changed = False
        self._managing = False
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

    def _can_manage(self):
        a = self.app
        return (self.preferences is not None and not self.closed and self.running is None
                and "send" not in a.active and a.root.winfo_viewable() and a.tabs.select() == str(a.chat_tab)
                and not self._raw().strip())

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
        elif self._can_manage():
            self.button.configure(text="本机模型目标…", state="normal" if self.dialog is None else "disabled")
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
        self._managing = self._can_manage()
        if not self._managing:
            if not self._scope() or "send" in a.active:
                return
            text = self._raw()
            if not self._text_ok(text):
                a.status.set("请输入一条可完整显示的正文，不要包含隐藏控制符。")
                return
            if propose(text, now=datetime.now(timezone.utc), tz=timezone.utc).get("status") != "abstain":
                a.status.set("这句话属于提醒或跟进。请用普通「发送」查看本机提议。")
                return
            self.review = (a.chat_id, a._attachment_selection_revision, self.epoch, text)
        w = a.tk.Toplevel(a.root)
        self.dialog = w
        w.title("本机模型目标" if self._managing else "本条消息 · 本机模型")
        w.transient(a.root)
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        w.bind("<Escape>", lambda _event: self.cancel())
        w.bind("<Destroy>", lambda ev: self._closed_dialog(w) if ev.widget is w else None)
        self._frame = a.ttk.Frame(w, padding=16)
        self._frame.pack(fill="both", expand=True)
        self._label("本机模型目标 · 仅文字聊天" if self._managing else "这一条文字要发给哪个本机模型？")
        self._label("记住目标仅预填名称和端口，不授权发送。普通「发送」仍离线。" if self.preferences is not None
                    else "本次仅临时选择模型；不会修改普通聊天或附件设置。")
        self._pref_changed = False
        self._pref_view = self._read_preference()
        saved = self._saved_target(self._pref_view)
        status = getattr(self._pref_view, "status", None)
        target = (saved if saved and self._canonical(*saved) else
                  self._last_target if self.preferences is None or status == "missing" else ("", ""))
        self.model_var = a.tk.StringVar(w, value=target[0])
        self.port_var = a.tk.StringVar(w, value=target[1])
        form = a.ttk.Frame(self._frame)
        form.pack(fill="x", pady=(3, 2))
        form.columnconfigure(1, weight=1)
        edits = []
        for row, (label, var) in enumerate((("模型名（非密钥）", self.model_var), ("127.0.0.1 端口", self.port_var))):
            a.ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", padx=(0, 6), pady=2)
            edit = a.ttk.Entry(form, textvariable=var, width=24)
            edit.grid(row=row, column=1, sticky="ew")
            edits.append(edit)
        self._model_edit = edits[0]
        if self.preferences is not None:
            self.pref_note = self._label("")
            actions = a.ttk.Frame(self._frame)
            actions.pack(fill="x")
            self._save_button = a.ttk.Button(actions, width=0, text="记住此目标", command=self._remember)
            self._save_button.pack(side="left")
            self._clear_button = a.ttk.Button(actions, width=0, text="清除已记目标", command=self._forget)
            self._clear_button.pack(side="left", padx=(7, 0))
            self._show_preference()
        self.hint = a.ttk.Label(self._frame, text="", wraplength=380, justify="left")
        self.hint.pack(anchor="w", pady=(4, 0))
        if self._managing:
            a.ttk.Button(self._frame, text="关闭", command=self.cancel).pack(anchor="e", pady=(7, 0))
        else:
            self._buttons("核对本条发送…", self._prepare)
        w.grab_set()
        self._model_edit.focus_set()
        self._model_edit.icursor("end")
        self.sync()

    def _canonical(self, name, port, *, display=False):
        from desktop_local_model_settings import preview_native_text_endpoint
        try:
            setting = preview_native_text_endpoint(name, port, 0 if display else self.app.api.port)
        except (TypeError, ValueError):
            return None
        return (setting.name, str(setting.port)) if (setting.name, str(setting.port)) == (name, port) else None

    def _saved_target(self, view):
        selection = getattr(view, "selection", None)
        if getattr(view, "status", None) != "saved" or type(getattr(selection, "port", None)) is not int:
            return None
        return self._canonical(getattr(selection, "name", None), str(selection.port), display=True)

    def _read_preference(self):
        if self.preferences is not None:
            try:
                view = self.preferences.load()
                if ((view.status in ("missing", "cleared") and view.selection is None)
                        or (view.status == "saved" and self._saved_target(view))):
                    return view
            except (ValueError, RuntimeError, AttributeError, OSError, sqlite3.Error):
                pass
        return None  # Never display unvalidated disk content or repair it from a dialog.

    def _show_preference(self):
        saved = self._saved_target(self._pref_view)
        if saved is not None:
            help_text = ("此端口现在属于助手，请另填或清除。" if not self._canonical(*saved)
                         else "可临时改用其他目标，或记住新目标。")
            self.pref_note.configure(text=f"已记：{saved[0]} · 127.0.0.1:{saved[1]}。{help_text}")
        elif self._pref_view is not None:
            self.pref_note.configure(text="未记住目标。只在你点「记住此目标」时保存；不会连接模型。")
        else:
            self.pref_note.configure(text="无法核对已记目标，不能保存或清除。你仍可手填本次目标。")
        self._save_button.configure(state="normal" if self._pref_view is not None else "disabled")
        self._clear_button.configure(state="normal" if saved is not None else "disabled")

    def _can_change_preference(self):
        return (not self.closed and self.dialog is not None and self.offer is None
                and self._pref_view is not None and (self._can_manage() if self._managing else self._valid_review()))

    def _pref_failed(self):
        self._pref_changed = True
        self._pref_view = None
        self._show_preference()
        self.hint.configure(text="未能核对保存状态。请关闭后重新打开，避免覆盖其他窗口的选择。")

    def _remember(self):
        if not self._can_change_preference():
            return
        target = self._canonical(self.model_var.get(), self.port_var.get())
        if target is None:
            self.hint.configure(text="请填写模型名和有效本机端口，不要填密钥、网址或文件路径。")
            return
        try:
            new = self.preferences.save(*target, checked=self._pref_view, confirmed=True)
            if self._saved_target(new) != target:
                raise ValueError()
        except (ValueError, RuntimeError, OSError, sqlite3.Error):
            self._pref_failed()
            return
        self._pref_view = new
        self._show_preference()
        self.hint.configure(text="已记住。下次打开会预填；没有发送消息或连接模型。")

    def _forget(self):
        saved = self._saved_target(self._pref_view)
        if saved is None or not self._can_change_preference():
            return
        try:
            new = self.preferences.clear(checked=self._pref_view, confirmed=True)
            if getattr(new, "status", None) != "cleared" or new.selection is not None:
                raise ValueError()
        except (ValueError, RuntimeError, OSError, sqlite3.Error):
            self._pref_failed()
            return
        self._pref_view = new
        self._last_target = ("", "")
        self._show_preference()
        if (self.model_var.get(), self.port_var.get()) == saved:
            self.model_var.set("")
            self.port_var.set("")
        self.hint.configure(text="已清除已记目标；没有发送消息，也没有修改聊天记录。")
        self._model_edit.focus_set()

    def _fresh_prefill(self):
        # A separately typed temporary target needs no saved-endpoint authority.
        if self._pref_changed:
            return False
        saved = self._saved_target(self._pref_view)
        if saved is None or saved != (self.model_var.get(), self.port_var.get()):
            return True
        current = self._read_preference()
        return self._saved_target(current) == saved and current.revision == self._pref_view.revision

    def _stale_prefill(self):
        self.cancel()
        self.app.status.set("已记目标发生变化或无法核对。未发送；请重新打开核对本次目标。")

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
        if not self._fresh_prefill():
            self._stale_prefill()
            return
        a = self.app
        thread, _visit, epoch, text = self.review
        model, port = self.model_var.get(), self.port_var.get()
        if self._canonical(model, port) is None:
            self.hint.configure(text="请填写模型名和有效本机端口；不要填写密钥、网址或文件路径。")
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
            if not self._managing:
                self.owner.invalidate()
            self._managing, self._pref_view = False, None
            self.dialog = self.review = self.offer = None
            self.model_var = self.port_var = None
            self.sync()

    def _dismiss(self):
        w, self.dialog = self.dialog, None
        self._managing, self._pref_view = False, None
        self.review = self.offer = None
        self.model_var = self.port_var = None
        if w is not None:
            w.destroy()

    def cancel(self):
        if self.dialog is not None:
            if not self._managing:
                self.owner.invalidate()
            self._dismiss()
            self.sync()

    def _confirm(self):
        if not self._valid_review() or self.offer is None:
            self.cancel()
            return
        if not self._fresh_prefill():
            self._stale_prefill()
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
