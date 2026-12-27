"""Detached native owner-review fixtures; no ordinary macOS archive entry.

The writer only chooses a new NAME under an already held independently
reviewed destination. It never acquires a directory/file from a picker path,
borrows a live workspace lease across human UI, invokes a writer or claims
publication. The reader accepts the held-reader fixture frame, not a path;
the parser verifies bytes and claimed identity, not Aqua acquisition or the
child's execution. Both candidates stay unshipped.
"""
from threading import current_thread, main_thread
from time import monotonic
from weakref import WeakKeyDictionary, ref
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

_EXPORT_WINDOWS = WeakKeyDictionary()  # Weak UI ownership only, no authority cache.


def _parent(parent):
    if current_thread() is not main_thread() or not isinstance(parent, (tk.Tk, tk.Toplevel)):
        raise ValueError("仅限本机原生候选核对窗口。")
    return parent.winfo_viewable()


def _text(parent, *, height):
    out = ScrolledText(parent, height=height, width=32, wrap="word", undo=False,
                       exportselection=False, padx=7, pady=5, font="TkDefaultFont")
    out.configure(state="disabled")
    for sequence, reverse in (("<Tab>", False), ("<Shift-Tab>", True), ("<ISO_Left_Tab>", True)):
        if sequence == "<ISO_Left_Tab>" and out.tk.call("tk", "windowingsystem") != "x11":
            continue
        out.bind(sequence, lambda event, reverse=reverse: _tab(event, reverse))
    return out


def _tab(event, reverse):
    (event.widget.tk_focusPrev() if reverse else event.widget.tk_focusNext()).focus_set()
    return "break"


def _metadata(widget, values):
    """Insert each independently obtained string literally and verify Tcl roundtrip."""
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    exact = True
    for name, value in values:
        widget.insert("end-1c", name + "：\n")
        start = widget.index("end-1c")
        widget.insert("end-1c", value)
        exact = exact and widget.get(start, "end-1c") == value
        widget.insert("end-1c", "\n")
    widget.configure(state="disabled")
    widget.see("1.0")
    return exact


def _literal(widget, title, rows):
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.tag_configure("role", font=("TkDefaultFont", 10, "bold"), spacing1=5)
    exact = True
    for label, text in (("归档标题", title), *tuple(
            (f"第{index}条 · " + ("用户" if role == "user" else "助手"), body)
            for index, (role, body) in enumerate(rows, 1))):
        widget.insert("end-1c", label + "\n", ("role",))
        start = widget.index("end-1c")
        widget.insert("end-1c", text, ())
        exact = exact and widget.get(start, "end-1c") == text
        widget.insert("end-1c", "\n\n", ())
    widget.configure(state="disabled")
    widget.see("1.0")
    return exact


def _clear(widget):
    if widget is None:
        return
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.configure(state="disabled")


class NativeExportReviewCandidate:
    """Deliberate leaf selection + separate immutable source/target review.

    This contains no chooser path or writer callback. A human click merely
    records a local review choice; a separate exact owner can take the
    consent once, under that owner's fresh revalidation. The UI never lends
    or retains a live NativeWorkspacePin lease. The independently held
    fixture directories remain the caller's responsibility.
    """

    def __init__(self, parent, session):
        self._parent, self._session = parent, session
        self._shown = self._timer = self._approve = None
        self._chosen = self._closed = False
        self.window = win = tk.Toplevel(parent)
        win.withdraw()
        win.title("核对新建会话归档（未开放保存）")
        win.transient(parent)
        win.geometry("720x560")
        win.minsize(360, 400)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _event: (self.close(), "break")[1])
        win.bind("<Unmap>", self._hidden, add="+")
        win.bind("<Destroy>", self._destroyed, add="+")
        outer = ttk.Frame(win, padding=12)
        outer.pack(fill="both", expand=True)
        self._actions = actions = ttk.Frame(outer)
        actions.pack(side="bottom", fill="x", pady=(6, 0))
        self._cancel = ttk.Button(actions, text="关闭 / 不授权", command=self.close)
        self._cancel.pack(side="left")
        self._cancel.bind("<Return>", lambda _event: (self.close(), "break")[1])
        self._notice = ttk.Label(outer, wraplength=330, justify="left")
        self._notice.pack(side="bottom", anchor="w")
        ttk.Label(outer, text="核对新建会话归档", font=("TkDefaultFont", 14, "bold")).pack(anchor="w")
        ttk.Label(outer, text="仅源码候选。只选择已独立持有的私有 archives 目录中的新 JSON 文件名；"
                              "文件未经加密，可能包含私人文字，不会覆盖。核对和确认均不会保存文件。",
                  wraplength=360, justify="left").pack(anchor="w", pady=(4, 7))
        leaf_row = ttk.Frame(outer)
        leaf_row.pack(fill="x", pady=(0, 5))
        ttk.Label(leaf_row, text="新文件名").pack(side="left")
        self._leaf_var = tk.StringVar(win)
        self._trace = self._leaf_var.trace_add("write", self._changed)
        self._leaf = ttk.Entry(leaf_row, textvariable=self._leaf_var, width=24, exportselection=False)
        self._leaf.pack(side="left", fill="x", expand=True, padx=5)
        self._prepare = ttk.Button(leaf_row, text="核对范围", command=self.prepare)
        self._prepare.pack(side="right")
        meta_frame = ttk.LabelFrame(outer, text="目标和原文核对", padding=4)
        meta_frame.pack(fill="x", pady=(0, 6))
        self._meta = _text(meta_frame, height=5)
        self._meta.pack(fill="x")
        body = ttk.LabelFrame(outer, text="这次候选会话的完整原文（只读）", padding=4)
        body.pack(fill="both", expand=True)
        self._body = _text(body, height=7)
        self._body.pack(fill="both", expand=True)
        self._note("请输入新文件名；尚未核对。")
        win.deiconify()
        self._leaf.focus_set()
        self._tick()

    def _note(self, value):
        if self._notice is not None:
            self._notice.configure(text=value)

    def _retire_review(self):
        shown, self._shown = self._shown, None
        if shown is not None and self._session is not None:
            self._session.dismiss(shown)
        if self._approve is not None:
            self._approve.destroy()
            self._approve = None
        _clear(self._meta)
        _clear(self._body)

    def _changed(self, *_event):
        # Tcl write trace is synchronous, including edit->revert before idle.
        if self._shown is not None and not self._closed and not self._chosen:
            self._retire_review()
            self._note("文件名已变化，旧核对失效。请重新核对。")

    def prepare(self):
        from evidence.desktop.macos_archive_export_consent_candidate import ExportReview
        if current_thread() is not main_thread() or self._closed or self._chosen or self.window is None:
            return
        self._retire_review()
        # Bound the Tcl entry before copying it into Python. The backend
        # independently validates the exact UTF-8 leaf and fixed directory.
        if not 1 <= self._leaf.index("end") <= 255:
            self._note("只允许有界的新 JSON 文件名。没有保存。")
            return
        shown = self._session.prepare(self._leaf_var.get(), explicit=True)
        if type(shown) is not ExportReview or not self._session.pending(shown):
            self._note("目标、新文件名或会话未通过核对，没有保存。")
            return
        self._shown = shown
        # No path acquisition: target shown by the independently reviewed
        # owner is built from its exact fixed directory and safe leaf.
        target = shown.anchor_absolute + "/archives/" + shown.leaf
        try:
            rendered = (_metadata(self._meta, (
                ("本次目的地（待核对）", target),
                ("会话标题与尾号", shown.title + " · " + shown.thread_id[-8:]),
                ("原文条数", str(len(shown.messages))),
                ("这次规范 UTF-8 JSON 字节", str(shown.byte_count)),
                ("规范内容 SHA-256", shown.sha256),
            )) and _literal(self._body, shown.title, shown.messages))
        except (tk.TclError, UnicodeError):
            rendered = False
        if not rendered or not self._session.pending(shown):
            self._retire_review()
            self._note("原文不能完整显示或核对已过期，没有批准或保存。")
            return
        # A retired physical button or queued command cannot confirm a later
        # review even when the displayed name/title matches again.
        self._approve = ttk.Button(self._actions, text="确认本次候选（不保存）",
                                    command=lambda exact=shown: self.confirm(exact))
        self._approve.pack(side="right")
        self._approve.bind("<Return>", lambda _event, exact=shown: (self.confirm(exact), "break")[1])
        self._note("等待明确确认。此处不启动发布。")

    def confirm(self, shown):
        if (current_thread() is not main_thread() or self._closed or self._chosen
                or shown is None or shown is not self._shown):
            return
        if (self._leaf_var.get() != shown.leaf or not self._session.pending(shown)
                or not self.window.winfo_viewable() or not self._parent.winfo_viewable()):
            self._retire_review()
            self._note("原核对已失效。没有批准或保存。")
            return
        self._chosen = True
        self._hide()  # only records a human decision; no permit yet.

    def take_confirmation(self, *, session):
        """One freshly revalidated local permit, not a save receipt or launch."""
        from evidence.desktop.macos_archive_export_consent_candidate import ExportPermit
        if current_thread() is not main_thread():
            return None
        permit = None
        try:
            if (not self._closed and self._chosen and session is self._session and self._parent.winfo_viewable()
                    and self._session.pending(self._shown)):
                permit = session.confirm(self._shown, confirmed=True)
        except tk.TclError:
            pass
        finally:
            self.close()
        return permit if type(permit) is ExportPermit else None

    def _tick(self):
        self._timer = None
        if self.window is None or self._closed:
            return
        if not self._parent.winfo_viewable():
            self.close()
            return
        if self._shown is not None and not self._session.pending(self._shown):
            self._retire_review()
            self._note("原核对已过期或被替换。没有批准或保存。")
        self._timer = self.window.after(150, self._tick)

    def _hidden(self, event):
        if event.widget is self.window:
            self.close()

    def _destroyed(self, event):
        if event.widget is self.window:
            # External root/window destruction can bypass WM_DELETE_WINDOW.
            timer, self._timer = self._timer, None
            if timer is not None:
                try:
                    event.widget.after_cancel(timer)
                except tk.TclError:
                    pass
            self.window = None
            self.close()

    def _hide(self):
        win, self.window = self.window, None
        timer, self._timer = self._timer, None
        if win is not None:
            try:
                if timer is not None:
                    win.after_cancel(timer)
                _clear(self._meta)
                _clear(self._body)
                self._leaf_var.trace_remove("write", self._trace)
                self._leaf_var.set("")
                win.destroy()
            except tk.TclError:
                pass
        # Drop Tk-owned state on the owning thread.
        self._leaf_var = self._leaf = self._trace = self._meta = self._body = self._approve = None
        self._actions = self._cancel = self._prepare = self._notice = None

    def close(self):
        if self._closed:
            return
        self._closed = True
        shown, session = self._shown, self._session
        self._chosen = False
        self._shown = self._session = self._parent = None
        if session is not None:
            if shown is not None:
                session.dismiss(shown)
            previous = _EXPORT_WINDOWS.get(session)
            if previous is not None and previous() is self:
                _EXPORT_WINDOWS.pop(session, None)
        self._hide()


def open_export_review_candidate(*, enabled=False, synthetic_fixture=False, parent=None, session=None):
    """No path or data input; the owner must independently supply a session."""
    if enabled is not True or synthetic_fixture is not True:
        return None
    from evidence.desktop.macos_archive_export_consent_candidate import ExportConsentSession
    if type(session) is not ExportConsentSession:
        raise TypeError("需要准确的本机合成导出核对会话。")
    if not _parent(parent):
        return None
    previous = _EXPORT_WINDOWS.get(session)
    prior = previous() if previous is not None else None
    if prior is not None and not prior._closed:
        if not prior._chosen or session.pending(prior._shown):
            return None
        prior.close()
    view = NativeExportReviewCandidate(parent, session)
    _EXPORT_WINDOWS[session] = ref(view)
    return view


class NativeHeldArchiveReviewCandidate:
    """Read-only review of a validated synthetic held-reader frame.

    No path/FD is passed in, and there is no fallback to a file chooser or
    manual file open. The frame's claimed identity is not trusted provenance.
    """

    def __init__(self, parent, review):
        self._parent, self._shown = parent, review
        self._closed = False
        self._expires = monotonic() + 60
        self._timer = None
        self.window = win = tk.Toplevel(parent)
        win.withdraw()
        win.title("核对已提供的持有文件候选帧（只读）")
        win.transient(parent)
        win.geometry("700x530")
        win.minsize(360, 400)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _event: (self.close(), "break")[1])
        win.bind("<Unmap>", self._hidden, add="+")
        win.bind("<Destroy>", self._destroyed, add="+")
        outer = ttk.Frame(win, padding=12)
        outer.pack(fill="both", expand=True)
        actions = ttk.Frame(outer)
        actions.pack(side="bottom", fill="x", pady=(6, 0))
        self._close = ttk.Button(actions, text="关闭", command=self.close)
        self._close.pack(side="left")
        self._close.bind("<Return>", lambda _event: (self.close(), "break")[1])
        self._approve = ttk.Button(actions, text="确认，只读查看",
                                    command=lambda exact=review: self.confirm(exact))
        self._approve.pack(side="right")
        self._approve.bind("<Return>", lambda _event, exact=review: (self.confirm(exact), "break")[1])
        self._notice = ttk.Label(outer, wraplength=340, justify="left", text="尚未展示消息原文。")
        self._notice.pack(side="bottom", anchor="w")
        ttk.Label(outer, text="持有文件候选帧 · 只读核对", font=("TkDefaultFont", 14, "bold")).pack(anchor="w")
        ttk.Label(outer, text="仅源代码合成验收。帧内字节和所声明身份已核对；"
                              "不证明 Aqua 文件选取、本机文件来源或真实性。不恢复会话、不发送、不打开文件。",
                  wraplength=360, justify="left").pack(anchor="w", pady=(4, 7))
        meta = ttk.LabelFrame(outer, text="帧摘要", padding=4)
        meta.pack(fill="x", pady=(0, 6))
        self._meta = _text(meta, height=5)
        self._meta.pack(fill="x")
        body = ttk.LabelFrame(outer, text="文字内容", padding=4)
        body.pack(fill="both", expand=True)
        self._reader = _text(body, height=7)
        self._reader.pack(fill="both", expand=True)
        if not _metadata(self._meta, (
                ("声明的设备/ inode（合成帧）", f"{review.file_identity[0]} / {review.file_identity[1]}"),
                ("标题与条数", review.literal.title + " · " + str(len(review.literal.messages))),
                ("帧正文 UTF-8 字节数", str(review.byte_count)),
                ("帧正文 SHA-256", review.sha256),
        )):
            self.close()
            return
        win.deiconify()
        self._close.focus_set()
        self._tick()

    def confirm(self, shown):
        if current_thread() is not main_thread() or self._closed or shown is None or shown is not self._shown:
            return
        if monotonic() >= self._expires or not self.window.winfo_viewable() or not self._parent.winfo_viewable():
            self.close()
            return
        self._shown = None
        self._approve.destroy()
        self._approve = None
        if not _literal(self._reader, shown.literal.title, shown.literal.messages):
            self.close()
            return
        self._notice.configure(text="只读文字已展示；角色是归档所标角色，不代表已恢复真实会话。")
        self._reader.focus_set()

    def _tick(self):
        self._timer = None
        if self._closed:
            return
        if not self._parent.winfo_viewable() or self._shown is not None and monotonic() >= self._expires:
            self.close()
            return
        self._timer = self.window.after(200, self._tick)

    def _hidden(self, event):
        if event.widget is self.window:
            self.close()

    def _destroyed(self, event):
        if event.widget is self.window:
            timer, self._timer = self._timer, None
            if timer is not None:
                try:
                    event.widget.after_cancel(timer)
                except tk.TclError:
                    pass
            self.window = None
            self.close()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._shown = self._parent = None
        win, self.window = self.window, None
        timer, self._timer = self._timer, None
        if win is not None:
            try:
                if timer is not None:
                    win.after_cancel(timer)
                _clear(self._meta)
                _clear(self._reader)
                win.destroy()
            except tk.TclError:
                pass
        self._reader = self._meta = self._approve = self._close = self._notice = None


def open_held_archive_review_candidate(*, enabled=False, synthetic_fixture=False, parent=None,
                                       returncode=None, stdout=None, stderr=None, expected_identity=None):
    """Strictly parse a supplied candidate frame; never acquire a native FD."""
    if enabled is not True or synthetic_fixture is not True or not _parent(parent):
        return None
    from evidence.desktop.macos_archive_held_reader import review_held_archive_frame
    reviewed = review_held_archive_frame(returncode, stdout, stderr,
                                          expected_identity=expected_identity, synthetic_fixture=True)
    if reviewed is None:
        return None
    result = NativeHeldArchiveReviewCandidate(parent, reviewed)
    return result if result.window is not None else None
