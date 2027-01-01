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

    @staticmethod
    def _text_problem(text):
        # No silent trimming or invisible direction overrides. Return Python
        # character offsets so the same rule also locates the correction.
        import unicodedata
        if len(text) > 8000:
            return 8000, len(text), f"正文限 8000 字，超出 {len(text) - 8000} 字。"
        if not text.strip():
            return 0, len(text), "请输入可见正文。"
        for i, c in enumerate(text):
            category = unicodedata.category(c)
            if category in ("Cf", "Cs") or (category == "Cc" and c not in "\n\t"):
                return i, i + 1, "此字符不能在发送前完整显示（隐藏或控制字符）。"
        return None

    def _text_ok(self, text):
        return self._text_problem(text) is None

    def _correct_body(self, text, problem):
        # Called only from open(), after validating the current thread and draft.
        start, stop, cue = problem
        editor = self.app.compose
        def index(offset):
            if offset == len(text):
                return "end-1c"
            prefix = text[:offset]
            # Tcl 8 and 9 use different column counts for astral characters.
            line_number = prefix.count("\n") + 1
            column = editor.tk.call("string", "length", prefix.rsplit("\n", 1)[-1])
            return f"{line_number}.{column}"
        first, last = index(start), index(stop)
        editor.focus_set()
        editor.tag_remove("sel", "1.0", "end")
        editor.tag_add("sel", first, last)
        editor.mark_set("insert", first)
        editor.see(first)
        self.app.status.set(cue + " 已选中需修改的部分，未发送。")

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
        # Before a first conversation is selected, target management is still
        # useful with a typed, unsent draft. It never prepares or authorizes a turn.
        return (self.preferences is not None and not self.closed and self.running is None
                and not ({"send", "create"} & a.active)
                and a.root.winfo_viewable() and a.tabs.select() == str(a.chat_tab)
                and (not self._raw().strip() or
                     (a.chat_id is None and None not in a.unacknowledged_turns)))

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
            text = self._raw()
            ready = bool(scope and self.dialog is None and self.running is None and "send" not in a.active)
            correction = ready and bool(text) and not self._text_ok(text)
            self.button.configure(text="修正本条文字…" if correction else _TITLE,
                                  state="normal" if ready and text else "disabled")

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
            problem = self._text_problem(text)
            if problem is not None:
                self._correct_body(text, problem)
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
        if self._managing and a.chat_id is None and self._raw().strip():
            self._label("原草稿仍保留。先新建会话，再核对本条发送；这里不会发送或连接模型。")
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
            edit = a.ttk.Entry(form, textvariable=var, width=24, exportselection=False)
            edit.grid(row=row, column=1, sticky="ew")
            edits.append(edit)
        self._model_edit, self._port_edit = edits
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
        if self.preferences is not None:
            def show_edit_state(*_):
                if self.dialog is not w or self.offer is not None or self._pref_view is None:
                    return
                # Compare the displayed snapshot only. Typing never saves or probes a target.
                typed = self.model_var.get(), self.port_var.get()
                saved = self._saved_target(self._pref_view)
                self._update_save_button(saved)
                if typed == saved:
                    note = "当前填写与已记目标一致。"
                elif typed == ("", "") and saved is None:
                    note = ""
                else:
                    note = "当前填写尚未记住；要在下次预填，请点「记住此目标」。"
                self.hint.configure(text=note)
            for variable in (self.model_var, self.port_var):
                variable.trace_add("write", show_edit_state)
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
        self._update_save_button(saved)
        self._clear_button.configure(state="normal" if saved is not None else "disabled")

    def _update_save_button(self, saved):
        # A remembered destination is not a pending edit. Do not rewrite the
        # preference file on a double click, a repeated key, or reopening it.
        pending = (self.model_var.get(), self.port_var.get()) != saved
        self._save_button.configure(state="normal" if self._pref_view is not None and pending else "disabled")

    def _can_change_preference(self):
        return (not self.closed and self.dialog is not None and self.offer is None
                and self._pref_view is not None and (self._can_manage() if self._managing else self._valid_review()))

    def _pref_failed(self):
        self._pref_changed = True
        self._pref_view = None
        self._show_preference()
        self.hint.configure(text="未能核对保存状态。请关闭后重新打开，避免覆盖其他窗口的选择。")

    def _focus_target_error(self):
        # The original target is still rejected. Reuse the same pure
        # validator with a known valid display port only to locate the
        # first field to correct; never save/probe this diagnostic pair.
        if self._canonical(self.model_var.get(), "1", display=True) is None:
            field = self._model_edit
            message = "请更正模型名，不要填密钥、网址或文件路径。"
        else:
            field = self._port_edit
            message = "请填写有效本机端口（1 到 65535），不能与当前助理端口相同。"
        self.hint.configure(text=message)
        field.focus_set()
        field.selection_range(0, "end")
        field.icursor("end")

    def _remember(self):
        if not self._can_change_preference():
            return
        target = self._canonical(self.model_var.get(), self.port_var.get())
        if target is None:
            self._focus_target_error()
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
            self._focus_target_error()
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
        # The reader opens on the first line. Keep keyboard selection there
        # too, rather than jumping to the implicit newline after the payload.
        preview.mark_set("insert", "1.0")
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


class NativeHistoryArchiveEntry:
    """Explicit Linux-only native archive UI; never a chat input or a restore path."""
    def __init__(self, app, source_factory, *, alive):
        import sys
        if sys.platform != "linux":
            raise ValueError("此平台尚未核对本地卷与权限，不启用存档文件读写。")
        self.app, self.alive = app, alive
        self.closed = False
        self.review = self.viewer = self.visible = self.busy = None
        self.serial = 0
        self._source_factory = source_factory
        root, tk = app.root, app.tk
        menuname = str(root.cget("menu"))
        self.created_bar = not menuname
        self.bar = root.nametowidget(menuname) if menuname else tk.Menu(root, tearoff=False)
        self.menu = tk.Menu(self.bar, tearoff=False)
        self.menu.add_command(label="导出当前聊天记录…", command=self.export)
        self.menu.add_command(label="打开聊天存档（只读）…", command=self.open_file)
        self.bar.add_cascade(label="聊天存档", menu=self.menu)
        if self.created_bar:
            root.configure(menu=self.bar)
        self._destroy_bind = root.bind("<Destroy>", self._destroyed, add="+")
        app._native_history_archive = self

    def _destroyed(self, event):
        if event.widget is self.app.root:
            self.close()

    def _live(self):
        if self.closed:
            return False
        try:
            return (self.app.root.winfo_exists() and self.alive() is True
                    and getattr(self.app, "_native_history_archive", None) is self)
        except (self.app.tk.TclError, OSError, RuntimeError, ValueError):
            return False

    def invalidate_render(self):
        self.serial += 1
        self.visible = None

    def rendered(self, entries):
        # Called only after the stock text widget displayed exactly those
        # bodies. No result cards, fallback fields, timestamps or system text.
        a = self.app
        if self._live() and 0 < len(entries) <= 500 and a.chat_id:
            self.visible = (a.chat_id, a._attachment_selection_revision, tuple(entries))

    def _nontext(self):
        a, thread = self.app, self.app.chat_id
        return bool(thread and (a.attachment_history_rows or a.attachment_links.get(thread)
                    or a.attachment_drafts.get(thread) or thread in a.attachment_pending
                    or a.attachment_resume_rows.get(thread) or a.chat_proposals or a.tracked_turn
                    or a.unacknowledged_turns.get(thread) or "send" in a.active))

    def selection(self):
        if not self._live() or self.visible is None or self._nontext():
            return None
        a = self.app
        thread, visit, rows = self.visible
        try:
            if (a.tabs.select() != str(a.chat_tab) or a.history.cget("state") != "disabled"
                    or not a._thread_visit_current(thread, visit)):
                return None
            selected, = a.threads.curselection()
            title = a.thread_rows[selected].get("title")
            # Never expose an unseen tail of a shortened title or silently
            # replace the true title with a clipped/skipped display string.
            if (type(title) is not str or not 0 < len(title) <= 160
                    or not title.isprintable() or a.chat_title.get() != title):
                return None
            return (thread, self.serial, title, rows)
        except (self.app.tk.TclError, IndexError, TypeError, ValueError):
            return None

    def _available(self):
        if not self._live() or self.busy is not None:
            return False
        for win in (self.review, self.viewer):
            if win is not None:
                win.lift()
                return False
        return True

    def export(self):
        if not self._available():
            return
        a = self.app
        if self._nontext():
            a.status.set("本版只导出纯文字会话；这段会话含附件、任务、提议或未完成的回复，未导出。")
            return
        scope = self.selection()
        if scope is None:
            a.status.set("请选择已完整显示标题及文字的会话；空会话、截断标题和未读完整的聊天不能导出。")
            return
        win = self.review = a.tk.Toplevel(a.root)
        win.title("导出当前聊天记录")
        win.transient(a.root)
        win.protocol("WM_DELETE_WINDOW", self._close_review)
        win.bind("<Escape>", lambda _event: self._close_review())
        win.bind("<Destroy>", lambda event: self._lost(win, "review") if event.widget is win else None)
        body = a.ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        for line in (f"当前会话：{scope[2]}（{len(scope[3])} 条文字）",
                     "仅复制当前会话已显示的用户原话和助手回复。不导出附件、系统记录、设置或授权。",
                     "这是未加密的明文文件。正文中已有的私人信息也会保留，请选择只有获准人员能访问的位置。",
                     "这不是工作区备份，不能恢复或续聊。只创建新文件，不覆盖已有文件。"):
            a.ttk.Label(body, text=line, wraplength=445, justify="left").pack(anchor="w", fill="x", pady=(2, 5))
        bar = a.ttk.Frame(body)
        bar.pack(fill="x", pady=(6, 0))
        a.ttk.Button(bar, text="另存为…", command=lambda: self._save(win, scope)).pack(side="right")
        cancel = a.ttk.Button(bar, text="取消", command=self._close_review)
        cancel.pack(side="right", padx=(0, 6))
        cancel.focus_set()
        win.grab_set()

    def _lost(self, win, which):
        if getattr(self, which) is win:
            setattr(self, which, None)

    def _close_review(self):
        win, self.review = self.review, None
        if win is not None:
            win.destroy()

    def _save(self, win, scope):
        if self.busy is not None or self.review is not win or not self._live():
            return
        a = self.app
        if self.selection() != scope:
            self._close_review()
            a.status.set("原会话或可见内容已变化，没有导出。")
            return
        from tkinter import filedialog
        from ordinary_history_archive import (ArchiveLocationRefused, ArchivePublicationUnconfirmed,
                                             encode_history, write_archive)
        token = self.busy = object()
        source = None
        try:
            path = filedialog.asksaveasfilename(
                parent=win, title="另存聊天存档（勿覆盖已有文件）", initialfile="聊天存档.json",
                defaultextension=".json", filetypes=[("聊天存档", "*.json")], confirmoverwrite=False)
            if not self._live() or self.review is not win or self.busy is not token:
                return
            if not path:
                a.status.set("已取消导出，没有写入文件。")
                return
            if self.selection() != scope:
                a.status.set("原会话或可见内容已变化，没有导出。")
                return
            source = self._source_factory(self.selection)
            try:
                snap = source.capture()
            except (ValueError, OSError, sqlite3.Error):
                a.status.set("未能核对完整的纯文字会话。有关联附件、提议、未完成操作或超限记录时不能导出。")
                return
            if (snap.title != scope[2] or snap.messages != scope[3] or self.selection() != scope):
                raise ValueError()
            try:
                data = encode_history(snap.title, snap.messages)
            except ValueError:
                a.status.set("标题或正文不符合纯文字存档格式，或超过大小限制。没有截断或写入文件。")
                return
            if not source.current(snap) or self.selection() != scope:
                a.status.set("原会话、工作区或可见内容已变化，没有创建存档。")
                return
            # Synchronous, codec-capped operation, no Tk reentry between
            # final scope check and exclusive no-overwrite publication.
            write_archive(path, data)
            a.status.set(f"已创建明文存档（{len(snap.messages)} 条）；原会话未改变。")
        except ArchiveLocationRefused:
            if self._live():
                a.status.set("未创建存档。请另选本人可写、其他人不能写入的本机文件夹；不要选共享目录或链接。")
        except ArchivePublicationUnconfirmed:
            if self._live():
                a.status.set("请先核对所选文件：新文件可能已经保存。未自动重试，不要直接再次导出。")
        except FileExistsError:
            if self._live():
                a.status.set("目标已存在，未覆盖。请重新选择一个新文件名。")
        except (a.tk.TclError, OSError, ValueError, RuntimeError, sqlite3.Error):
            if self._live():
                a.status.set("未能确认导出成功。请核对选中会话、目标目录权限与存档限制。")
        finally:
            if source is not None:
                source.close()
            if self.busy is token:
                self.busy = None
            if self.review is win:
                self._close_review()

    def open_file(self):
        if not self._available():
            return
        a = self.app
        visit = (a.chat_id, a._attachment_selection_revision, a.tabs.select())
        from tkinter import filedialog
        from ordinary_history_archive import ArchiveLocationRefused, read_archive
        token = self.busy = object()
        def current():
            return (self._live() and self.busy is token and a.root.winfo_viewable() and visit ==
                    (a.chat_id, a._attachment_selection_revision, a.tabs.select()) and
                    (a._thread_visit_current(visit[0], visit[1]) if visit[0] else not a.threads.curselection()))
        try:
            path = filedialog.askopenfilename(parent=a.root, title="选择要只读查看的聊天存档",
                                               filetypes=[("聊天存档", "*.json")])
            if not path or not current():
                return
            title, messages = read_archive(path)
            if current():
                self._view(title, messages)
        except ArchiveLocationRefused:
            if self._live():
                a.status.set("未打开存档。请选择本人独享的本机存档原文件，不要选共享副本或链接。")
        except (a.tk.TclError, OSError, ValueError, RuntimeError):
            if self._live():
                a.status.set("未能只读打开：请选择受支持且完整的本机聊天存档；不会修改当前会话。")
        finally:
            if self.busy is token:
                self.busy = None

    def _view(self, title, messages):
        from tkinter.scrolledtext import ScrolledText
        a = self.app
        win = self.viewer = a.tk.Toplevel(a.root)
        win.title("聊天存档 · 只读")
        win.transient(a.root)
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        win.bind("<Escape>", lambda _event: win.destroy())
        win.bind("<Destroy>", lambda event: self._lost(win, "viewer") if event.widget is win else None)
        body = a.ttk.Frame(win, padding=12)
        body.pack(fill="both", expand=True)
        a.ttk.Label(body, text="外部明文文件可能被改动，不证明作者身份或内容真实。仅供阅读；"
                    "不会导入、续聊、连接模型或执行其中的内容。", wraplength=475,
                    justify="left").pack(anchor="w", fill="x")
        a.ttk.Button(body, text="关闭", command=win.destroy).pack(side="bottom", anchor="e", pady=(6, 0))
        text = ScrolledText(body, width=50, height=13, wrap="word", exportselection=False,
                            takefocus=True, undo=False)
        text.pack(fill="both", expand=True, pady=(6, 0))
        text.tag_configure("heading", font="TkHeadingFont", spacing1=5)
        text.tag_configure("body", lmargin1=12, lmargin2=12)
        text.insert("end", title + "\n", "heading")
        for role, message in messages:
            text.insert("end", ("用户" if role == "user" else "助手") + "\n", "heading")
            text.insert("end", message + "\n\n", "body")
        # Start keyboard reading at the same title that is visible on opening.
        text.mark_set("insert", "1.0")
        text.configure(state="disabled")
        text.yview_moveto(0)
        win.grab_set()
        text.focus_set()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.visible = self.busy = None
        self._source_factory = None
        a = self.app
        if getattr(a, "_native_history_archive", None) is self:
            a._native_history_archive = None
        try:
            a.root.unbind("<Destroy>", self._destroy_bind)
            self._close_review()
            if self.viewer is not None:
                self.viewer.destroy()
            for i in range(int(self.bar.index("end")) + 1) if self.bar.index("end") is not None else ():
                if self.bar.type(i) == "cascade" and str(self.bar.entrycget(i, "menu")) == str(self.menu):
                    self.bar.delete(i)
                    break
            self.menu.destroy()
            if self.created_bar and self.bar.index("end") is None:
                a.root.configure(menu="")
                self.bar.destroy()
        except a.tk.TclError:
            pass
