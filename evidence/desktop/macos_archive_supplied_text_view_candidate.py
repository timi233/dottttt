"""UNINSTALLED native text-sink prototype, not a file reader or chat entry.

Only a person's deliberately entered text is submitted by explicit UI controls.
Tk handles normal text editing/paste; this module never queries the clipboard,
chooses a file, opens a path/URL/stream, or attaches to a live workspace.
The existing byte-review session binds only the supplied UTF-8 text, never
the file identity, original encoding/provenance or truth of an archive.
"""
from evidence.desktop.macos_archive_bytes_review_candidate import BytesReviewSession
from ordinary_history_archive import MAX_FILE_BYTES


_EMPTY_META = "尚未核对文字。"
_CHANGED = "输入已变化，之前的核对已失效。请重新核对。"
_REFUSED = "不支持这段文字，或超过 1 MiB。未打开文件或网址，也未展示归档结果。"
_SOURCE = ("仅核对本次提供的纯文本（UTF-8 编码），不证明原文件、来源或真实性。"
           "聊天文字未加密；此处不导入会话、不发送、不写文件。")


class SuppliedTextReviewView:
    """Detached owner-thread Tk lifecycle for future native review only.

    Construction/opening is intentionally absent from all product routes and
    installation manifests. No callbacks accepting paths, app/store, permission
    or network objects. Closing drops references, not secure memory erasure.
    """
    def __init__(self, parent):
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        self.session = BytesReviewSession()
        self.offer = None
        self.phase = "entry"
        self.confirm_button = None
        self.window = win = tk.Toplevel(parent)
        win.title("文字归档 · 独立只读核对")
        win.geometry("720x540")
        win.minsize(360, 420)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Destroy>", self._destroyed, add="+")
        outer = ttk.Frame(win, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="只读查看已提供的聊天文字",
                  font=("TkDefaultFont", 13, "bold")).pack(anchor="w")
        self.help = ttk.Label(outer, text=_SOURCE, justify="left", wraplength=320)
        self.help.pack(fill="x", anchor="w", pady=(4, 8))

        footer = ttk.Frame(outer)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(footer, text="关闭", command=self.close).pack(side="right")
        self.reset_button = ttk.Button(footer, text="重新输入", command=self.reset)
        self.reset_button.pack(side="right", padx=(0, 6))

        # Reserve the review metadata/confirmation below the editing or
        # reading area. Long titles and hashes stay scrollable at narrow size.
        self.review_frame = ttk.Frame(outer)
        self.review_frame.pack(side="bottom", fill="x", pady=(6, 0))
        self.meta = ScrolledText(self.review_frame, wrap="word", width=30, height=5,
                                 undo=False, exportselection=False, padx=5, pady=3,
                                 state="disabled")
        self.meta.pack(fill="x")
        self._readonly_navigation(self.meta)
        self._set_meta(_EMPTY_META)

        self.body = ttk.Frame(outer)
        self.body.pack(fill="both", expand=True)
        self.source_frame = ttk.Frame(self.body)
        self.source_frame.pack(fill="both", expand=True)
        self.prepare_button = ttk.Button(self.source_frame, text="核对输入文字", command=self.prepare)
        self.prepare_button.pack(side="bottom", anchor="w", pady=(6, 0))
        intro = ttk.Label(self.source_frame, text="请主动输入或粘贴完整的文字归档 JSON（最多 1 MiB UTF-8）。",
                          justify="left", wraplength=320)
        intro.pack(fill="x", anchor="w", pady=(0, 4))
        self.editor = ScrolledText(self.source_frame, wrap="word", width=30, height=6,
                                   undo=False, exportselection=False, padx=5, pady=5)
        self.editor.pack(fill="both", expand=True)
        self.editor.edit_modified(False)
        self.editor.bind("<<Modified>>", self._modified, add="+")
        self.editor.bind("<Tab>", self._traverse)
        self.editor.bind("<Shift-Tab>", lambda event: self._traverse(event, reverse=True))
        self.result_frame = ttk.Frame(self.body)
        self.reader = ScrolledText(self.result_frame, wrap="word", width=30, height=6,
                                   undo=False, exportselection=False, padx=5, pady=5,
                                   state="disabled")
        self.reader.tag_configure("archive-role", font="TkHeadingFont", spacing1=5,
                                  lmargin1=0, lmargin2=0)
        self.reader.tag_configure("archive-body", lmargin1=18, lmargin2=18)
        self.reader.pack(fill="both", expand=True)
        self._readonly_navigation(self.reader)
        if win.tk.call("tk", "windowingsystem") == "x11":
            self.editor.bind("<ISO_Left_Tab>", lambda event: self._traverse(event, reverse=True))
            self.reader.bind("<ISO_Left_Tab>", lambda event: self._traverse(event, reverse=True))
            self.meta.bind("<ISO_Left_Tab>", lambda event: self._traverse(event, reverse=True))
        # Use wrapped labels, scrollable native text, and no hidden hyperlink,
        # HTML/Markdown interpretation, or command execution in a text sink.
        for child in (self.help, intro):
            self._wrap_label(child)
        self.editor.focus_set()

    def _readonly_navigation(self, widget):
        widget.bind("<Tab>", self._traverse)
        widget.bind("<Shift-Tab>", lambda event: self._traverse(event, reverse=True))
        widget.bind("<Next>", lambda event: self._scroll(event, 1))
        widget.bind("<Prior>", lambda event: self._scroll(event, -1))
        widget.bind("<Control-Home>", lambda event: self._scroll(event, "start"))
        widget.bind("<Control-End>", lambda event: self._scroll(event, "end"))

    @staticmethod
    def _scroll(event, direction):
        if direction in ("start", "end"):
            event.widget.yview_moveto(0 if direction == "start" else 1)
        else:
            event.widget.yview_scroll(direction, "pages")
        return "break"

    @staticmethod
    def _traverse(event, *, reverse=False):
        widget = event.widget
        (widget.tk_focusPrev() if reverse else widget.tk_focusNext()).focus_set()
        return "break"

    @staticmethod
    def _wrap_label(label):
        label.bind("<Configure>", lambda event: event.widget.configure(
            wraplength=max(100, event.width - 8)), add="+")

    def _set_meta(self, text):
        self.meta.configure(state="normal")
        self.meta.delete("1.0", "end")
        self.meta.insert("1.0", text)
        self.meta.configure(state="disabled")
        self.meta.see("1.0")

    def _clear_reader(self):
        self.reader.configure(state="normal")
        self.reader.delete("1.0", "end")
        self.reader.configure(state="disabled")

    def _retire_offer(self):
        self.session.cancel()
        self.offer = None
        if self.confirm_button is not None:
            self.confirm_button.destroy()
            self.confirm_button = None

    def _invalidate(self, note):
        self._retire_offer()
        self.phase = "entry"
        self._set_meta(note)
        self._clear_reader()

    def _modified(self, _event=None):
        # Tk may queue/coalesce <<Modified>>. Confirm checks the dirty flag
        # synchronously too, so an edit-and-revert before event dispatch
        # cannot resurrect an earlier approval.
        if self.phase not in ("entry", "review") or not self.editor.edit_modified():
            return
        dirty_review = self.offer is not None
        self.editor.edit_modified(False)
        if dirty_review:
            self._invalidate(_CHANGED)

    def _input(self):
        from tkinter import TclError
        try:
            count = self.editor.count("1.0", "end-1c", "chars")
            # Bound before asking Tcl to copy the complete buffer into
            # Python. The shared parser then checks the exact UTF-8 byte cap.
            if not count or not 1 <= count[0] <= MAX_FILE_BYTES:
                return None
            return self.editor.get("1.0", "end-1c")
        except (ValueError, UnicodeError, TclError):
            return None

    def prepare(self):
        if self.phase not in ("entry", "review"):
            return
        self._invalidate(_EMPTY_META)
        raw = self._input()
        self.editor.edit_modified(False)
        review = self.session.prepare_paste(raw, explicit_input=True)
        if review is None:
            self._set_meta(_REFUSED)
            return
        self.offer = review
        self.phase = "review"
        self._set_meta(self._metadata(review, "等待确认，只读展示尚未开始。"))
        # New Tk widget and exact offer closure; a retired button cannot
        # accidentally run the newest offer's command.
        from tkinter import ttk
        self.confirm_button = ttk.Button(self.review_frame, text="确认，只读查看",
                                         command=lambda exact=review: self.confirm(exact))
        self.confirm_button.pack(anchor="w", pady=(4, 0))

    @staticmethod
    def _metadata(review, state):
        return (f"{state}\n标题：{review.literal.title} · {len(review.literal.messages)} 条文字\n"
                f"本次输入：{review.byte_count} 字节 UTF-8\n"
                f"SHA-256（本次输入）：{review.sha256}")

    def confirm(self, review):
        if self.phase != "review" or review is not self.offer:
            return  # a stale callback cannot consume the new offer
        if self.editor.edit_modified():
            self._invalidate(_CHANGED)
            return
        raw = self._input()
        literal = self.session.confirm_paste(review, raw, confirmed=True)
        if literal is None:
            self._invalidate(_CHANGED)
            return
        # No HTML/URL parser or mutable/live chat rendering. Widget text is
        # inert even if user supplied commands, links, markup or role words.
        self._retire_offer()
        self.phase = "read-only"
        self.source_frame.pack_forget()
        self.editor.delete("1.0", "end")
        self.editor.edit_modified(False)
        self.reader.configure(state="normal")
        # Only the exact, already-validated immutable result of confirm_paste
        # reaches here. Do not export it again: a legal exact-limit input
        # need not include the exporter's final newline. Never infer who
        # spoke from the words in a message, or use supplied text as a tag.
        self.reader.insert("end-1c", literal.title + "\n", ())
        for index, (role, body) in enumerate(literal.messages, 1):
            speaker = "用户" if role == "user" else "助手"
            self.reader.insert("end-1c", f"第 {index} 条 · {speaker}\n", ("archive-role",))
            self.reader.insert("end-1c", body + "\n\n", ("archive-body",))
        self.reader.configure(state="disabled")
        self.reader.see("1.0")
        self.result_frame.pack(fill="both", expand=True)
        self._set_meta(self._metadata(review, "只读文字已展示。编号是归档所标角色，缩进是原话；不验证发言者身份。"))
        self.reader.focus_set()

    def reset(self):
        if self.phase == "closed":
            return
        self._retire_offer()
        self.phase = "entry"
        self._clear_reader()
        self.editor.delete("1.0", "end")
        self.editor.edit_modified(False)
        self.result_frame.pack_forget()
        self.source_frame.pack(fill="both", expand=True)
        self._set_meta(_EMPTY_META)
        self.editor.focus_set()

    def _destroyed(self, event):
        if event.widget is self.window:
            # Parent/root termination can destroy a child without its WM
            # callback. Retire only the local session; widgets may be gone.
            self.session.cancel()
            self.offer = None
            self.confirm_button = None
            self.phase = "closed"

    def close(self):
        if self.phase == "closed":
            return
        self.phase = "closed"
        self._retire_offer()
        self._clear_reader()
        self._set_meta("")
        self.editor.delete("1.0", "end")
        self.window.destroy()
