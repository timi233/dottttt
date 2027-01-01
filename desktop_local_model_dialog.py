"""Native owner settings, checked locally and applied only on a later launch."""
from queue import Empty, SimpleQueue
from threading import Event, Thread

from desktop_local_model_probe import ModelAvailability, read_model_availability
from desktop_local_model_settings import LocalModelPreferences, ModelLaunch, ModelSetting, preview_model_setting


_REVIEW_LABELS = {
    "off": "关闭",
    "json": "普通 JSON",
    "gbnf": "llama.cpp 语法约束（GBNF）",
}

_CONNECTION_TEXT = {
    ModelAvailability.NOT_CHECKED: "未测试连接。",
    ModelAvailability.CHECKING: "正在读取本机模型列表…",
    ModelAvailability.BUSY: "上一次检查还在结束，请稍后再测试。",
    ModelAvailability.LISTED: "本机服务返回了模型列表，并列出这个名称。未运行推理。",
    ModelAvailability.NOT_LISTED: "本机服务已回复，但未列出这个完整名称。请核对大小写，也可能需要先启动该模型。",
    ModelAvailability.UNKNOWN: "未能确认：服务没有返回可识别的模型列表。不会尝试其他地址或请求。",
    ModelAvailability.UNREACHABLE: "未接通这个本机端口。请确认你自己的模型服务已经启动，再检查端口。",
    ModelAvailability.TIMEOUT: "读取本机模型列表超时。没有确认模型是否可用。",
    ModelAvailability.CANCELED: "已取消检查。",
}


class ModelServiceCheck:
    """Plain owner-thread controller; the worker receives no Tk, file or app state."""
    def __init__(self, assistant_port):
        self.port = assistant_port
        self.state = ModelAvailability.NOT_CHECKED
        self._active, self._closed, self._revision = None, False, 0
        self._results = SimpleQueue()

    @property
    def busy(self):
        return self._active is not None

    def invalidate(self):
        self._revision += 1
        self.state = ModelAvailability.NOT_CHECKED
        if self._active is not None:
            self._active[2].set()

    def start(self, setting):
        if self._closed or self.busy or type(setting) is not ModelSetting:
            return False
        ticket = (self._revision, setting, Event())
        out, port = self._results, self.port

        def worker():
            try:
                outcome = read_model_availability(setting, assistant_port=port, canceled=ticket[2])
            except Exception:
                outcome = ModelAvailability.UNKNOWN  # Never present provider data or exception strings.
            out.put((ticket, outcome))

        self._active = ticket
        self.state = ModelAvailability.CHECKING
        try:
            Thread(target=worker, name="local-model-list-check", daemon=True).start()
        except RuntimeError:
            self._active = None
            self.state = ModelAvailability.UNKNOWN
        return True

    def poll(self, setting):
        if self._closed:
            return False
        try:
            ticket, outcome = self._results.get_nowait()
        except Empty:
            return False
        if ticket is not self._active:
            return False
        self._active = None
        if ticket[0] == self._revision and ticket[1] == setting:
            self.state = outcome if type(outcome) is ModelAvailability else ModelAvailability.UNKNOWN
        else:
            self.state = ModelAvailability.NOT_CHECKED
        return True

    def close(self):
        self.invalidate()
        self._closed = True


class ModelSetupPreview:
    def __init__(self, prefs, launch, assistant_port):
        if type(prefs) is not LocalModelPreferences or type(launch) is not ModelLaunch:
            raise TypeError("expected the native launcher's own preference scope")
        self.prefs, self.launch, self.port = prefs, launch, assistant_port
        self.saved = prefs.load()
        self._proposal = None

    def invalidate(self):
        self._proposal = None

    def check(self, enabled, name, port, attachment_review_mode="off"):
        self.invalidate()
        value = preview_model_setting(enabled=enabled, name=name.strip(), port=port.strip(),
                                      assistant_port=self.port, attachment_review_mode=attachment_review_mode)
        self._proposal = ((enabled, name, port, attachment_review_mode), value)
        return value

    def reviewed_model(self, enabled, name, port, attachment_review_mode="off"):
        p = self._proposal
        fields = (enabled, name, port, attachment_review_mode)
        return p[1] if p is not None and p[0] == fields else None

    def apply(self, enabled, name, port, attachment_review_mode="off", *, confirmed):
        proposal = self._proposal
        fields = (enabled, name, port, attachment_review_mode)
        if confirmed is not True or proposal is None or proposal[0] != fields:
            raise ValueError("未保存，请先检查现在显示的设置。")
        self.prefs.save(proposal[1], checked=self.saved, confirmed=True)
        self.invalidate()


class _SettingsLayout:
    """Keep actions on-screen; only the explanation/form may need scrolling."""
    def __init__(self, window, tk, ttk):
        self.window = window
        usable_w = max(1, window.winfo_screenwidth() - 48)
        usable_h = max(1, window.winfo_screenheight() - 96)
        window.minsize(min(420, usable_w), min(320, usable_h))
        window.geometry(f"{min(620, usable_w)}x{min(490, usable_h)}")
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        frame = ttk.Frame(window)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        bg = ttk.Style(window).lookup("TFrame", "background") or window.cget("background")
        self.canvas = tk.Canvas(frame, background=bg, borderwidth=0, highlightthickness=0,
                                width=1, height=1, takefocus=False)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(frame, orient="vertical", command=self.canvas.yview)
        bar.grid(row=0, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=bar.set)
        self.body = ttk.Frame(self.canvas, padding=(14, 12))
        self._body_id = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.labels = []
        self._body_size = None
        self._reveal_job = None
        self.body.bind("<Configure>", self._body_configured)
        self.canvas.bind("<Configure>", self._resize_body)
        self.footer = ttk.Frame(window, padding=(10, 4, 10, 8))
        self.footer.grid(row=1, column=0, sticky="ew")
        self._columns = None
        window.bind("<FocusIn>", self._focus_changed, add="+")
        window.bind("<MouseWheel>", self._wheel, add="+")
        window.bind("<Button-4>", self._wheel, add="+")
        window.bind("<Button-5>", self._wheel, add="+")

    def _body_configured(self, event):
        size = (event.width, event.height)
        # Scrolling also moves the canvas window and generates Configure.
        # Only text reflow/size changes should reveal keyboard focus again.
        if size != self._body_size:
            self._body_size = size
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
            self._queue_reveal()

    def _resize_body(self, event):
        self.canvas.itemconfigure(self._body_id, width=event.width)
        for label in self.labels:
            label.configure(wraplength=max(1, event.width - 32))
        self._queue_reveal()

    def _in_body(self, widget):
        while widget is not None and widget is not self.window:
            if widget is self.body or widget is self.canvas:
                return True
            widget = getattr(widget, "master", None)
        return False

    def _focus_changed(self, event):
        if self._in_body(event.widget):
            self._queue_reveal()

    def _queue_reveal(self):
        if self._reveal_job is None:
            self._reveal_job = self.window.after_idle(self._reveal_focus)

    def cancel_reveal(self):
        if self._reveal_job is not None:
            self.window.after_cancel(self._reveal_job)
            self._reveal_job = None

    def _reveal_focus(self):
        self._reveal_job = None
        widget = self.window.focus_get()
        if (widget is self.body or widget is self.canvas
                or not self._in_body(widget) or not widget.winfo_ismapped()):
            return
        # Resolve the focused control only after wrapped labels and the fixed
        # footer have laid out. Initial FocusIn can precede their final size.
        top = widget.winfo_rooty() - self.body.winfo_rooty()
        low = self.canvas.canvasy(0)
        height = self.canvas.winfo_height()
        bottom = top + widget.winfo_height()
        # A wrapped result may gain lines during this same layout pass.
        # Read labels from their first line rather than aligning their old end.
        target = top if widget.winfo_class() == "TLabel" or top < low else (
            bottom - height if bottom > low + height else None)
        if target is not None:
            self.canvas.yview_moveto(max(0, target) / max(1, self.body.winfo_height()))

    def _wheel(self, event):
        if not self._in_body(event.widget):
            return
        delta = getattr(event, "delta", 0)
        if event.num in (4, 5) or delta:
            upward = event.num == 4 if event.num in (4, 5) else delta > 0
            step = -1 if upward else 1
            self.canvas.yview_scroll(step, "units")
            return "break"

    def place_actions(self, buttons):
        def arrange(event):
            width = event.width - 20
            # Measure the actual theme and scaled text, not a platform breakpoint.
            columns = next((n for n in (4, 2) if sum(
                max(b.winfo_reqwidth() for b in buttons[col::n]) + 4 for col in range(n)
            ) <= width), 1)
            if columns == self._columns:
                return
            self._columns = columns
            for col in range(4):
                self.footer.columnconfigure(col, weight=int(col < columns))
            for i, btn in enumerate(buttons):
                btn.grid(row=i // columns, column=i % columns, sticky="ew", padx=2, pady=2)
        self.footer.bind("<Configure>", arrange)
        # Give the footer its initial size before the WM's first configure.
        for i, btn in enumerate(buttons):
            btn.grid(row=0, column=i, sticky="ew", padx=2, pady=2)


class LocalModelDialog:
    def __init__(self, parent, prefs, launch, assistant_port, *, attachment_only=False):
        import tkinter as tk
        from tkinter import messagebox, ttk
        self._attachment_only = attachment_only
        self._unchecked = ("尚未检查格式；没有发送附件。" if attachment_only
                           else "尚未检查格式。不会改变当前运行状态。")
        self.preview = ModelSetupPreview(prefs, launch, assistant_port)
        self.service_check = ModelServiceCheck(assistant_port)
        self._probe_job, self._applied = None, False
        self._messagebox = messagebox
        self.window = tk.Toplevel(parent)
        self.window.transient(parent)
        self.window.title("本机模型设置")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _event: self.close())
        self.layout = _SettingsLayout(self.window, tk, ttk)
        body = self.layout.body

        def label(text, *, style=None):
            widget = ttk.Label(body, text=text, wraplength=460, justify="left", style=style)
            self.layout.labels.append(widget)
            widget.pack(fill="x", anchor="w", pady=(0, 6))
            return widget

        ttk.Label(body, text="本机模型", font=("TkDefaultFont", 14, "bold")).pack(anchor="w", pady=(0, 5))
        if attachment_only:
            label("此页只设置附件问答，普通聊天保持离线。")
            label("打开设置后，本次启动不能再调用附件模型。即使不保存，也需要关闭整个助理窗口，"
                  "再重新打开助理，才能使用已保存的附件问答设置。")
        else:
            label("当前助手：本机模型已配置，未检查是否可用。" if launch.name else "当前助手：离线模式，未启用本机模型。")
        label("只接入你已运行的本机模型。不下载，不需要密钥。格式检查不联网；只有点「测试连接」才读取本机模型列表。")
        notices = {
            "cli": "本次使用启动参数。下次若仍带启动参数，优先使用那些参数。",
            "port_conflict": "原设置与本机服务使用了同一端口，本次仍离线。",
            "invalid": "上次的设置格式异常，本次仍离线；原文件不会被覆盖。",
            "unavailable": "无法核对私有设置目录；本次不会使用或覆盖其中的设置。",
        }
        if launch.source in notices:
            label(notices[launch.source])

        previous = self.preview.saved
        model = previous.selection
        self.enabled = tk.BooleanVar(self.window, value=model is not None)
        self.name = tk.StringVar(self.window, value=model.name if model else "")
        self.port = tk.StringVar(self.window, value=str(model.port) if model else "11434")
        self.review_mode = tk.StringVar(self.window, value=model.attachment_review_mode if model else "off")
        self.detail = tk.StringVar(self.window, value=self._unchecked)
        self.service_detail = tk.StringVar(self.window, value=_CONNECTION_TEXT[self.service_check.state])
        toggle_text = "下次启动时使用下列附件模型设置" if attachment_only else "下次启动时启用本机模型"
        self.toggle = ttk.Checkbutton(body, text=toggle_text, variable=self.enabled)
        self.toggle.pack(anchor="w", pady=5)
        form = ttk.Frame(body)
        form.pack(fill="x", pady=6)
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="模型名称").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.name_field = ttk.Entry(form, textvariable=self.name)
        self.name_field.grid(row=0, column=1, sticky="ew")
        ttk.Label(form, text="端口").grid(row=1, column=0, sticky="w", pady=5)
        self.port_field = ttk.Entry(form, textvariable=self.port, width=8)
        self.port_field.grid(row=1, column=1, sticky="w", pady=5)
        label("地址固定为本机 127.0.0.1。请从你已运行的模型服务里复制名称和端口。")
        label("附件问答")
        self.review_choices = []
        for key, text in _REVIEW_LABELS.items():
            button = ttk.Radiobutton(body, text=text, value=key, variable=self.review_mode)
            button.pack(anchor="w")
            self.review_choices.append(button)
        label("只为上面的模型和端口选择请求格式；仅确认服务支持 GBNF 时才选语法约束。"
              "保存不会发送附件；每批附件仍需你单独允许。仅已接入的私有桌面生效；Windows 当前尚未开放。")
        for var in (self.detail, self.service_detail):
            widget = ttk.Label(body, textvariable=var, wraplength=460, justify="left")
            widget.pack(fill="x", pady=5)
            self.layout.labels.append(widget)
            if var is self.detail:
                self._format_result = widget
            else:
                self._service_result = widget
        actions = self.layout.footer
        self.check_button = ttk.Button(actions, text="仅检查设置", command=self.check, width=0)
        self.test_button = ttk.Button(actions, text="测试连接", command=self.test_connection,
                                      state="disabled", width=0)
        self.save_button = ttk.Button(actions, text="保存到下次启动", command=self.apply, state="disabled", width=0)
        close_button = ttk.Button(actions, text="关闭", command=self.close, width=0)
        self.layout.place_actions((self.check_button, self.test_button, self.save_button, close_button))

        for variable in (self.enabled, self.name, self.port):
            variable.trace_add("write", self._endpoint_changed)
        self.review_mode.trace_add("write", self.changed)
        self.changed()
        self._focus_job = self.window.after_idle(self._focus_first)

    def _focus_first(self):
        self._focus_job = None
        (self.name_field if self.enabled.get() else self.toggle).focus_set()

    def _fields(self):
        return self.enabled.get(), self.name.get(), self.port.get(), self.review_mode.get()

    def _endpoint_changed(self, *_args):
        # Never carry opt-in to a different model, port, or re-enabled form.
        if self.review_mode.get() != "off":
            self.review_mode.set("off")  # this trace calls changed()
        else:
            self.changed()

    def changed(self, *_args):
        self.preview.invalidate()
        self.service_check.invalidate()
        state = "normal" if self.enabled.get() else "disabled"
        self.name_field.configure(state=state)
        self.port_field.configure(state=state)
        for button in self.review_choices:
            button.configure(state=state)
        self.save_button.configure(state="disabled")
        self.detail.set(self._unchecked)
        self._render_service_check()

    def _render_service_check(self):
        ready = self.preview.reviewed_model(*self._fields()) is not None
        self.test_button.configure(state="normal" if ready and not self._applied and not self.service_check.busy else "disabled")
        self.service_detail.set(_CONNECTION_TEXT[self.service_check.state])

    def test_connection(self):
        reviewed = self.preview.reviewed_model(*self._fields())
        if self._applied or reviewed is None or not self.service_check.start(reviewed):
            return
        self._render_service_check()
        # Only this explicit action moves focus to its outcome. The footer is
        # fixed, so neither the pending state nor a correction hint would
        # otherwise be visible when the form is scrolled up.
        self._service_result.focus_set()
        self.layout._queue_reveal()
        if self.service_check.busy:
            self._probe_job = self.window.after(60, self._poll_service_check)

    def _poll_service_check(self):
        self._probe_job = None
        self.service_check.poll(self.preview.reviewed_model(*self._fields()))
        self._render_service_check()
        if self.service_check.busy:
            self._probe_job = self.window.after(60, self._poll_service_check)

    def _show_format_result(self, text):
        self.detail.set(text)
        # The actions stay fixed while the form scrolls. Surface an explicit
        # check/save outcome in the readable pane, not just in its StringVar.
        # Do not move focus on field edits or asynchronous connection updates.
        self._format_result.focus_set()
        self.layout._queue_reveal()

    def check(self):
        try:
            value = self.preview.check(*self._fields())
        except ValueError as exc:
            self._show_format_result(str(exc))
            self.save_button.configure(state="disabled")
            self._render_service_check()
            return
        self._render_service_check()
        suffix = ("格式正确。连接测试为选做，不影响保存。" if value is not None
                  else "格式正确：下次保持离线。")
        if self.preview.saved.status not in {"missing", "configured", "offline"}:
            self._show_format_result(suffix + " 原设置无法安全核对，仅预览，不会覆盖。")
            return
        review = (" 附件问答：" + _REVIEW_LABELS[value.attachment_review_mode] + "。") if value else ""
        self._show_format_result(suffix + review + " 保存后仅在下次手动启动时生效。")
        self.save_button.configure(state="normal")

    def apply(self):
        fields = self._fields()
        model = self.preview.reviewed_model(*fields)
        detail = (f"{model.name} · 127.0.0.1:{model.port}\n附件问答：{_REVIEW_LABELS[model.attachment_review_mode]}"
                  if model else "下次保持离线。")
        if not self._messagebox.askyesno("确认下次启动设置",
            detail + "\n只保存在本机，下次手动启动时生效。不会发送附件，每批仍须单独允许。保存吗？",
            parent=self.window, default=self._messagebox.NO):
            return
        if self._fields() != fields:
            self.changed()
            return
        try:
            self.preview.apply(*fields, confirmed=True)
        except ValueError as exc:
            self._show_format_result(str(exc))
            self.save_button.configure(state="disabled")
            return
        self._applied = True
        self.service_check.invalidate()
        self._render_service_check()
        self.save_button.configure(state="disabled")
        self.check_button.configure(state="disabled")
        self.toggle.configure(state="disabled")
        self.name_field.configure(state="disabled")
        self.port_field.configure(state="disabled")
        for button in self.review_choices:
            button.configure(state="disabled")
        self._show_format_result("已保存。关闭整个助理窗口并重新打开后，附件问答会使用这份设置；普通聊天保持离线。"
                        if self._attachment_only else
                        "已保存。想现在切换时，请先从「本机服务」退出，再手动打开助理。")

    def close(self):
        self.preview.invalidate()
        self.service_check.close()
        if self.window.winfo_exists():
            if self._probe_job is not None:
                self.window.after_cancel(self._probe_job)
                self._probe_job = None
            if self._focus_job is not None:
                self.window.after_cancel(self._focus_job)
                self._focus_job = None
            self.layout.cancel_reveal()
            self.window.destroy()
