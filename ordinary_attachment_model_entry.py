"""Native, owner-injected, one-shot attachment Q&A. No endpoint discovery or storage here."""
from dataclasses import dataclass
from enum import Enum
from queue import Empty, SimpleQueue
from threading import Thread, current_thread, main_thread
import re


@dataclass(frozen=True)
class AttachmentModelPreview:
    question: str
    files: tuple  # ordered (original filename, sha256)
    model: str
    port: int
    grammar: bool = False


_PRIOR = {
    "attempted": "这批附件已有一次请求记录，未确认收到结果。",
    "received": "已收到过这批附件的结果；这里不保存或恢复模型回复。",
    "incomplete": "上次接收中断，结果不完整。",
    "deadline": "上次请求超时，未收到完整结果。",
    "invalid_response": "上次收到了无法识别的回复，没有形成结论。可关闭此窗口，对照原件。",
    "unavailable": "上次未能完成本机模型请求。",
    "withheld": "上次请求未形成可核对的结论。可关闭此窗口，对照原件。",
}
_FIXED = {
    "source_excerpts": "没有可展示的原文片段。可关闭此窗口，对照原件。",
    "literal_field_agreement": "没有可展示的原文字段。可关闭此窗口，对照原件。",
    "candidate_insufficient": ("未找到足够依据 · 不代表原件中一定没有\n\n"
                               "模型未从本次所选附件中给出有出处的答案。可关闭此窗口，对照原件。"),
    "withheld": "收到了模型回复，但无法用本次原件核实其依据，未展示结论。可关闭此窗口，对照原件。",
    "invalid_response": "收到了无法识别的回复，未展示结论。可关闭此窗口，对照原件。",
    "timeout": "等待超时，未收到完整结果。",
    "connection_unavailable": "未能连接所选的本机模型服务。可检查服务是否已启动、端口是否正确。",
    "unavailable": "这次未能完成核对，没有可展示的结论。可关闭此窗口，对照原件。",
    "incomplete": "未收到可核对的完整结果。",
    "revoked": "本次授权已失效，不展示结果。",
    "already_attempted": "这批附件已有一次请求记录。",
    "unsupported_source": "这批原件的格式、布局或内容范围暂不支持，未向模型发送。可查看原任务或用支持的原件重新发起。",
    "unsupported_profile": "当前模型输出模式不支持这批附件，未向模型发送。未自动切换模式。",
}


def _plain(s, limit, *, lines=False):
    return (type(s) is str and bool(s.strip()) and len(s) <= limit
            and all(c.isprintable() or (lines and c in "\r\n\t") for c in s))


_SCOPE_HINT = ("支持 1–8 份 TXT、DOCX 或 XLSX。UTF-8 TXT 单份最多 8 KiB，纯 TXT 合计最多 16 KiB；"
               "Word、Excel 单份最多 256 KiB，混合或纯 Office 原件合计最多 1 MiB。")
_UNSUPPORTED_HINT = "这批附件不符合核对条件。" + _SCOPE_HINT + "仍可查看原任务。"
_FORMATS = ("txt", "docx", "xlsx")


def _format(name):
    # Match the trusted source types, never infer format by stripping an
    # unsupported extension or a suffix from a path.
    stem, dot, suffix = name.rpartition(".")
    ext = suffix.lower()
    return ext if stem and dot and ext in _FORMATS else None


def _preview(p):
    try:
        if (not _plain(p.question, 4096, lines=True) or len(p.question.encode()) > 4096
                or not _plain(p.model, 256)
                or type(p.port) is not int or not 1 <= p.port <= 65535
                or type(p.grammar) is not bool or type(p.files) is not tuple or not 1 <= len(p.files) <= 8):
            return None
        if not all(type(row) is tuple and len(row) == 2 and _plain(row[0], 100)
                   and row[0] == row[0].strip() and 4 < len(row[0].encode()) <= 160
                   and _format(row[0]) and not any(c in row[0] for c in "/\\:")
                   and type(row[1]) is str and re.fullmatch(r"[a-f0-9]{64}", row[1]) for row in p.files):
            return None
        return AttachmentModelPreview(p.question, p.files, p.model, p.port, p.grammar)
    except (AttributeError, TypeError):
        return None


def _consent_text(p):
    # Only sealed registration metadata is available before consent. Do not
    # claim a parser has verified the layout or omit a slot from the preview.
    formats = tuple(_format(name) for name, _ in p.files)
    counts = "、".join(f"{kind.upper()} {formats.count(kind)} 份" for kind in _FORMATS if kind in formats)
    typed = any(kind != "txt" for kind in formats)
    lines = [f"本次核对 {len(p.files)} 份 · {counts}",
             ("同意后才在本机提取，整批符合条件才发送文字和出处，不发送 Office 文件。"
              if typed else "同意后才把这批文本和问题发送到所选本机服务。"),
             f"本机模型：{p.model}  ·  127.0.0.1:{p.port}",
             "输出格式：" + ("本机语法约束" if p.grammar else "JSON"),
             "", "本次问题", p.question, "", f"本次原件（共 {len(p.files)} 份，按选择顺序）："]
    for slot, (name, digest) in enumerate(p.files, 1):
        lines += [f"{slot}. {name}", "SHA-256  " + digest]
    if typed:
        lines += ["", "同意后，先在本机读取原件，核对下列内容能否完整提取：",
                  " · Word：简单正文段落；Excel：可见单元格里的原始值和类型；TXT：原文行。",
                  " · 仅支持简单或已核实的默认版式。含隐藏内容、公式、自定义版式等不支持内容时，整批不发送。",
                  " · 提取的文字合计最多 16 KiB、256 处，每处最多 2 KiB；超限不截断。",
                  "通过后，只向模型发送上述问题、文件名、原件指纹、提取的文字和对应位置"
                  "（行号、段落号或工作表与单元格）及 Excel 原始单元格类型，不发送 Word 或 Excel 原文件。"]
    else:
        lines += ["", "同意后，先在本机核对原件，再向模型发送上述问题、文件名和 UTF-8 原文行。",
                  "若只想逐份查找同一字段，可在普通附件任务中输入例如「查原文字段：负责人」，不必调用模型。"]
    lines += ["可展示带出处的原文片段。找到相同文字不代表已答对问题或原件互相矛盾；模型原始回复不会写入聊天。",
              "程序只连接所选本机地址，不能验证服务内部是否转发；请使用你信任的离线模型服务。",
              "仅发送一次。关闭可撤回未用授权，已发出的内容无法收回；设备保留请求状态，不会自动重试。"]
    return "\n".join(lines)


def _result(result, *, preview=None):
    # Only the local owner's result can carry checked source text; never read
    # raw replies, transport detail, or arbitrarily shaped backend objects.
    from attachment_model_workbench import ReviewResult
    if type(result) is not ReviewResult or type(result.kind) is not str:
        return _FIXED["incomplete"]
    kind = result.kind
    if kind in ("source_excerpts", "literal_field_agreement") and _plain(result.owner_text, 32768, lines=True):
        title = ("原文片段 · 未形成结论" if kind == "source_excerpts"
                 else "逐份核对的原文字段")
        text = title + "\n\n" + result.owner_text
        if preview is not None:
            # Only the already approved, immutable preview of THIS attempt;
            # no filename/slot parsing from model prose, no file access and no
            # historical title/receipt lookup. Every verified quote uses its
            # original ordinal, including duplicate filenames.
            scope = _preview(preview)
            if scope is None:
                return _FIXED["withheld"]
            lines = ["", "", "本次问题（原文）", scope.question, "", "本次核对范围（按获批原件顺序）",
                     "片段中的附件编号对应下列登记原件；未引用的原件不代表没有相关证据。"]
            for slot, (name, digest) in enumerate(scope.files, 1):
                lines += [f"附件 {slot}：{name}", "SHA-256  " + digest]
            text += "\n".join(lines)
        return text
    return _FIXED.get(kind, _FIXED["incomplete"])


def _work(lease, output, preview):
    try:
        # Production never renders a successful result outside its consent
        # scope; the main thread also rechecks the exact current lease before
        # painting the queued text. An unknown or stale scope is not replayed.
        if _preview(preview) is None:
            output.put(_FIXED["unavailable"])
            return
        output.put(_result(lease.run_once(), preview=preview))
    except Exception:
        output.put(_FIXED["unavailable"])


def _ask_field(parent, names):
    # Keep long names and eight-file batches inside a scrollable area, rather
    # than giving a stock message box a giant single-line label.
    from tkinter import simpledialog, ttk, font
    from tkinter.scrolledtext import ScrolledText
    class FieldPrompt(simpledialog.Dialog):
        def __init__(self, owner, items):
            self.names = items
            super().__init__(owner, "逐份核对原文字段")
        def body(self, master):
            width = max(100, min(450, self.parent.winfo_width()-56, self.parent.winfo_screenwidth()-64))
            char_width = max(1, font.nametofont("TkDefaultFont", root=self.parent).measure("0"))
            chars = max(6, min(50, width//char_width))
            ttk.Label(master, text="只读取下列原件；不调用模型，不保存查询或结果。", wraplength=width).pack(anchor="w")
            files = ScrolledText(master, width=chars, height=3, wrap="char", font="TkDefaultFont")
            files.insert("1.0", "\n".join(f"{i}. {n}" for i,n in enumerate(self.names,1)))
            files.configure(state="disabled")
            files.pack(fill="both",expand=True,pady=4)
            if all(name.lower().endswith(".xlsx") for name in self.names):
                guide = (f"将逐份核对这 {len(self.names)} 个工作簿。每张非空工作表须为 A/B 两列，字段名为文本，"
                         "首行为「字段 / 值」或「Field / Value」。同一字段每份仅出现一次。"
                         "可核对文本、数值、布尔值或原始日期；只比较原始类型与字面值，不换算。")
            else:
                guide = ("TXT / Word 正文：每条写成「字段：值」。Word 也支持只含默认两列表的文档；"
                         "Excel 使用 A/B 两列，字段名和目标值须为文本。表格首行须为「字段 / 值」或「Field / Value」。")
            ttk.Label(master,text=guide,wraplength=width).pack(anchor="w")
            ttk.Label(master,text="完整字段名（例如：负责人）").pack(anchor="w",pady=(6,0))
            self.field = ttk.Entry(master, width=chars)
            self.field.pack(fill="x")
            return self.field
        def buttonbox(self):
            bar=ttk.Frame(self)
            bar.pack(fill="x",padx=6,pady=6)
            ttk.Button(bar,text="取消",command=self.cancel).pack(side="left")
            ttk.Button(bar,text="只在本机核对",command=self.ok).pack(side="right")
            self.bind("<Return>",self.ok)
            self.bind("<Escape>",self.cancel)
        def apply(self):
            self.result = self.field.get()
        def destroy(self):
            self.field = self.parent = None
            super().destroy()
    return FieldPrompt(parent, names).result


def _field_work(field, sources, sealed, output):
    # No Tk references, sockets or callbacks are passed to this worker.
    try:
        from attachment_typed_field import check_typed_field
        result = check_typed_field(field, sources, sealed_manifest=sealed, diagnostic_locations=True)
        safe = result.kind in ("agreement","different","missing","ambiguous","incomplete","unsupported","unavailable")
        if safe and _plain(result.owner_text, 16384, lines=True):
            output.put(result.owner_text)
            return
    except Exception:
        pass
    output.put("无法完整核对这批原件，未显示部分结果。")


def _close(lease):
    if lease is not None:
        try:
            lease.close()
        except Exception:
            pass


def install_product_attachment_entry(app, backend, *, open_settings=None):
    """Only the ordinary launcher injects its owned backend; never infer one from UI/URL."""
    from assistant_desktop import AssistantWindow
    if (current_thread() is not main_thread() or not isinstance(app, AssistantWindow)
            or not callable(getattr(backend, "open", None))
            or not callable(getattr(backend, "source_eligibility", None))
            or getattr(app, "_attachment_card_invalidation", None) is not None):
        return None
    try:
        owns = getattr(backend, "owns", None)
        if (owns is not None and owns(app) is not True) or not app.root.winfo_exists():
            return None
    except Exception:
        return None
    entry = ProductEntry(app, backend, open_settings)
    app._product_attachment_entry = entry
    return entry


class ProductEntry:
    def __init__(self, app, backend, settings):
        self.app, self.backend, self.settings = app, backend, settings
        self.closed = self.used = False
        self.timer = self.scope = self.lease = self.dialog = self.out = self.snap = None
        self.allow_button = self.reader = None
        self.checked_scope = self.eligibility = None
        self.field_scope = self.field_offer = self.field_run = self.field_paint = None
        self.field_button = app.ttk.Button(app.attachment_picker_bar, text="本机查原文字段…", command=self.open_field)
        self.hint = app.ttk.Label(app.attachment_picker_bar, anchor="w", justify="left", width=1)
        self.button = app.ttk.Button(app.attachment_picker_bar, text="用本机模型核对…", command=self.open)
        app._attachment_card_invalidation = self.dismiss
        self.bindings = []
        for widget, event, cb in ((app.root, "<Destroy>", self.destroyed),
                                  (app.root, "<Unmap>", self.unmapped),
                                  (app.attachment_tray, "<Unmap>", self.unmapped),
                                  (app.tabs, "<<NotebookTabChanged>>", lambda _: self.refresh())):
            self.bindings.append((widget, event, widget.bind(event, cb, add="+")))
        self.tick()

    def local_field_intake_ready(self, app):
        """No content read: does THIS window still own the offline field action?"""
        from attachment_model_workbench import ProductAttachmentBackend
        return (current_thread() is main_thread() and not self.closed and self.app is app
                and getattr(app,"_product_attachment_entry",None) is self
                and self.field_button is not None and self.field_button.winfo_exists()
                and type(self.backend) is ProductAttachmentBackend and self.backend._alive())

    def selected(self):
        app = self.app
        if (self.closed or not app.chat_id or not app.attachment_history_open or app.attachment_history_phase != "ready"
                or str(app.tabs.select()) != str(app.chat_tab) or not app.attachment_picker_bar.winfo_viewable()):
            return None
        idx = app.attachment_choice.current()
        if 0 <= idx < len(app.attachment_history_rows):
            task, state = app.attachment_history_rows[idx]
            if state == "complete":
                return app.chat_id, task, app.attachment_card_revision, app._attachment_selection_revision
        return None

    def current(self):
        try:
            return (self.lease is not None and self.selected() == self.scope and self.lease.current() is True)
        except Exception:
            return False

    def needs_setup(self):
        check = getattr(self.backend, "setup_needed", None)
        try:
            return callable(check) and check() is True
        except Exception:
            return True

    def source_state(self, scope, *, recheck=False):
        # Read only registration metadata once per view generation, never the
        # original bytes here. The owner validates again on open and consent.
        if scope != self.checked_scope or recheck:
            self.checked_scope, self.eligibility = scope, "unavailable"
            if scope is not None:
                try:
                    result = self.backend.source_eligibility(*scope[:3])
                    if type(result) is str and result in ("eligible", "unsupported"):
                        self.eligibility = result
                except Exception:
                    pass
        return self.eligibility

    def clear_field(self):
        self.field_run = None
        if self.field_paint is not None:
            card = self.app.attachment_card
            if card.winfo_exists() and card.get("1.0","end-1c") == self.field_paint:
                self.app._card_text("点「查看结果」查看原附件任务。")
            self.field_paint = None

    def field_text(self,text):
        self.field_paint = text
        self.app._card_text(text)

    def refresh_field(self, scope):
        if scope != self.field_scope:
            self.clear_field()
            self.field_scope, self.field_offer, self.field_run = scope, None, None
            preview = getattr(self.backend, "field_preview", None)
            if scope is not None and callable(preview):
                self.field_offer = preview(*scope[:3])
        if self.field_offer is not None:
            workbooks = all(name.lower().endswith(".xlsx") for name,_ in self.field_offer.slots)
            label = "本机比对工作簿字段…" if workbooks else "本机查原文字段…"
            if self.field_button.cget("text") != label:
                self.field_button.configure(text=label)
            if not self.field_button.winfo_manager():
                self.field_button.grid(row=3,column=0,columnspan=2,sticky="w",pady=(2,0))
        elif self.field_button.winfo_manager():
            self.field_button.grid_remove()
        if self.field_run is not None:
            pin, stamp, out = self.field_run
            try:
                rendered = out.get_nowait()
            except Empty:
                return
            self.field_run = None
            if self.selected() == scope and self.backend.field_unchanged(pin, stamp):
                self.field_text("本机原文字段核对 · 未调用模型\n" + rendered)
            elif self.selected() == scope:
                self.field_text("附件记录已变更或暂无法核实，未显示核对结果。")

    def open_field(self):
        from literal_fields import _KEY
        scope, pin = self.selected(), self.field_offer
        if (scope is None or scope != self.field_scope or pin is None
                or not self.field_button.winfo_viewable() or self.field_run is not None):
            return
        self.dismiss()
        field = _ask_field(self.app.root, tuple(name for name,_ in pin.slots))
        if field is None or self.closed or self.selected() != scope:
            return
        if not isinstance(field, str) or not _KEY.fullmatch(field) or field != field.strip():
            self.app.status.set("请输入一个完整的字段名，不附加问题或条件。")
            return
        # Invalidate an older asynchronous “查看结果” read *before* painting
        # this inline result. An A→B→A during the field dialog cannot match.
        self.app.reset_attachment_card()
        renewed = self.selected()
        if renewed is None or renewed[:2] != scope[:2] or renewed[3] != scope[3]:
            return
        material = self.backend.field_material(pin)
        self.field_scope = renewed
        self.field_offer = self.backend.field_preview(*renewed[:3])
        if material is None:
            self.field_text("附件记录已变更或暂无法核实，未显示核对结果。")
            return
        docs, stamp = material
        out = SimpleQueue()
        self.field_run = (pin, stamp, out)
        self.field_text("正在本机逐份核对原文字段…")
        Thread(target=_field_work, args=(field,docs,pin.slots,out), daemon=True).start()

    def refresh(self):
        if self.closed:
            return
        scope = self.selected()
        self.refresh_field(scope)
        if self.lease is not None and not self.current():
            self.dismiss()
        setup = scope is not None and self.lease is None and self.needs_setup()
        available = getattr(self.backend, "available", None)
        try:
            active = not callable(available) or available() is True
        except Exception:
            active = False
        state = self.source_state(scope) if scope is not None and (active or setup) else None
        if scope is None:
            self.checked_scope = self.eligibility = None
        if state in ("eligible", "unavailable") and (active or setup and callable(self.settings)):
            label = ("暂未核实 · 重新检查附件条件" if state == "unavailable" else
                     "设置本机附件模型…" if setup else "用本机模型核对…")
            if self.button.cget("text") != label:
                self.button.configure(text=label)
            if not self.button.winfo_manager():
                self.button.grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 0))
        elif self.button.winfo_manager():
            self.button.grid_remove()
        if state == "unsupported":
            wrap = max(64, self.app.attachment_picker_bar.winfo_width() - 6)
            if self.hint.cget("text") != _UNSUPPORTED_HINT or int(str(self.hint.cget("wraplength"))) != wrap:
                self.hint.configure(text=_UNSUPPORTED_HINT, wraplength=wrap)
            if not self.hint.winfo_manager():
                self.hint.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        elif self.hint.winfo_manager():
            self.hint.grid_remove()

    def tick(self):
        self.timer = None
        self.refresh()
        if self.closed:
            return
        if self.out is not None:
            try:
                result = self.out.get_nowait()
            except Empty:
                pass
            else:
                self.out = None
                if self.current():
                    self.show(result + "\n\n本次已结束，不会自动重发。")
                else:
                    self.dismiss()
        self.timer = self.app.root.after(120, self.tick)

    def open(self):
        scope = self.selected()
        if scope is None or not self.button.winfo_viewable():
            return
        self.clear_field()
        if self.dialog is not None:
            if self.current():
                self.dialog.lift()
            else:
                self.dismiss()
            return
        if self.checked_scope != scope:
            self.refresh()
            return
        was_eligible = self.eligibility == "eligible"
        if self.source_state(scope, recheck=True) != "eligible" or not was_eligible:
            # A manual retry checks registration metadata only. Even when it
            # succeeds it must not open settings or read files in this click.
            self.refresh()
            return
        if self.needs_setup():
            if callable(self.settings):
                self.settings()
            return
        app = self.app
        try:
            lease = self.backend.open(*scope[:3])
        except Exception:
            lease = None
        if lease is None or self.selected() != scope:
            _close(lease)
            app.status.set("这批附件目前不能用本机模型核对；可以用「查看结果」查看已有结果。")
            return
        self.lease, self.scope = lease, scope
        try:
            prior = getattr(lease, "prior_status", None)
            if isinstance(prior, Enum):
                prior = prior.value
            p = _preview(lease.preview) if prior is None else None
        except Exception:
            prior, p = None, None
        if not self.current() or (prior is None and p is None):
            self.dismiss()
            app.status.set("当前批次信息未核实，未发送任何内容。")
            return
        self.snap = p
        self.make_dialog()
        if prior is not None:
            text = _PRIOR.get(prior, "已有状态记录，不能再发起请求。") if type(prior) is str else "无法核实旧记录。"
            self.show(text + "\n\n仅查看状态，不会重新发送。")
        else:
            self.show(_consent_text(p))
            self.allow_button.pack(side="right", padx=(6, 0))

    def make_dialog(self):
        from tkinter.scrolledtext import ScrolledText
        app = self.app
        win = self.dialog = app.tk.Toplevel(app.root)
        win.title("让本机模型核对附件")
        win.transient(app.root)
        win.protocol("WM_DELETE_WINDOW", self.dismiss)
        win.bind("<Escape>", lambda _: self.dismiss())
        win.bind("<Destroy>", self.dialog_destroyed, add="+")
        body = app.ttk.Frame(win, padding=12)
        body.pack(fill="both", expand=True)
        bar = app.ttk.Frame(body)
        bar.pack(side="bottom", fill="x", pady=(8, 0))
        cancel = app.ttk.Button(bar, text="关闭", command=self.dismiss)
        cancel.pack(side="left")
        self.allow_button = app.ttk.Button(bar, text="同意本次并发送", command=self.approve)
        self.reader = ScrolledText(body, height=15, width=44, padx=8, pady=8, wrap="char", state="disabled",
                                   font="TkTextFont", takefocus=True, exportselection=False)
        self.reader.pack(fill="both", expand=True)
        self.reader.bind("<Tab>", lambda _: (self.reader.tk_focusNext().focus_set(), "break")[1])
        # A high-DPI font can make the natural Text size larger than the
        # whole parent. Constrain the initial client size; only the text area
        # scrolls while both actions stay on screen. Never force a minimum.
        root = app.root
        width = max(1, min(root.winfo_width(), root.winfo_screenwidth()) - 16)
        height = max(1, min(root.winfo_height(), root.winfo_screenheight()) - 36)
        win.geometry(f"{min(600, width)}x{min(460, height)}")
        cancel.focus_set()

    def show(self, text):
        self.reader.configure(state="normal")
        self.reader.delete("1.0", "end")
        self.reader.insert("1.0", text)
        self.reader.yview_moveto(0)
        self.reader.configure(state="disabled")

    def approve(self):
        if self.used or not self.current() or not self.allow_button.winfo_ismapped():
            if not self.current():
                self.dismiss()
            return
        self.used = True
        self.allow_button.pack_forget()
        lease = self.lease
        try:
            ok = (getattr(lease, "prior_status", None) is None and _preview(lease.preview) == self.snap
                  and lease.approve() is True)
        except Exception:
            ok = False
        if not ok or not self.current():
            self.dismiss()
            if not self.closed:
                self.app.status.set("本次授权未生效，未发起核对。")
            return
        self.show("正在本机核对本批附件…\n\n关闭可撤回未用授权；不会自动重试。")
        self.out = SimpleQueue()
        Thread(target=_work, args=(lease, self.out, self.snap), daemon=True).start()

    def unmapped(self, event):
        if not self.closed and event.widget in (self.app.root, self.app.attachment_tray):
            self.dismiss()

    def dialog_destroyed(self, event):
        if event.widget is self.dialog:
            self.dialog = None
            self.dismiss()

    def dismiss(self):
        self.clear_field()
        lease, self.lease = self.lease, None
        self.out = self.scope = self.snap = None
        self.used = False
        _close(lease)
        win, self.dialog = self.dialog, None
        self.reader = self.allow_button = None
        if win is not None and win.winfo_exists():
            win.destroy()

    def destroyed(self, event):
        if not self.closed and event.widget is self.app.root:
            self.close(destroying=True)

    def close(self, *, destroying=False):
        if self.closed:
            return
        self.closed = True
        self.dismiss()
        app = self.app
        if self.timer is not None:
            app.root.after_cancel(self.timer)
            self.timer = None
        if not destroying:
            for widget, event, binding in self.bindings:
                widget.unbind(event, binding)
            self.button.destroy()
            self.field_button.destroy()
            self.hint.destroy()
        if getattr(app, "_attachment_card_invalidation", None) == self.dismiss:
            app._attachment_card_invalidation = None
        if getattr(app, "_product_attachment_entry", None) is self:
            app._product_attachment_entry = None
        self.bindings = ()
        self.field_offer = self.field_scope = self.field_button = None
        self.app = self.settings = self.backend = self.button = self.hint = None
