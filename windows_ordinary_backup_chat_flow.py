"""Standalone local-only Tk catalog flow. No launcher, file or worker ownership."""
from threading import get_ident
import tkinter as tk
from tkinter import ttk
from weakref import ref

from windows_ordinary_backup import _BACKUP_NAME
from windows_ordinary_backup_chat_catalog import _ChatCatalog, _ChatCatalogRow, _PAGE
from windows_ordinary_backup_chat_dialog import BackupChatDialog
from windows_ordinary_backup_chat_preview import _literal
from windows_ordinary_backup_chat_projection import _TITLE_CHARS, _id, _stamp, _text
from windows_ordinary_backup_preflight import _SelectedSnapshotBinding


def _page_matches(leaf, catalog):
    """Filter incomplete/wrong-source responses before installing any UI rows."""
    if (type(catalog) is not _ChatCatalog or type(catalog._binding) is not _SelectedSnapshotBinding
            or catalog._binding.leaf != leaf or type(catalog.rows) is not tuple
            or type(catalog.has_more) is not bool or len(catalog.rows) > _PAGE
            or (catalog.has_more and len(catalog.rows) != _PAGE)):
        return False
    seen = set()
    for row in catalog.rows:
        if (type(row) is not _ChatCatalogRow or not _id(row.id) or row.id in seen
                or not _stamp(row.created_at) or not _text(row.title, _TITLE_CHARS)
                or type(row.message_count) is not int or not 0 <= row.message_count < 2**63):
            return False
        try:
            row.title.encode("utf-8")
        except UnicodeEncodeError:
            return False
        seen.add(row.id)
    return True


class BackupChatFlow:
    """One offered backup -> explicit catalog consent -> exact chat consent.

    Call on the Tk owner thread. Injected providers start a trusted request
    and must not block Tk; they may submit an already-ready result or arrange
    delivery on the Tk owner thread as done(result). No external receipts.
    The scheduler obeys Tk after_idle/after_cancel (never inline, same thread).
    No native provider or worker is created or wired here.
    """

    def __init__(self, parent, *, read_catalog, read_chat, scheduler=None, retire_reads=None):
        self.window = tk.Toplevel(parent)
        try:
            self._build(parent, read_catalog, read_chat, scheduler, retire_reads)
        except BaseException:
            self.window.destroy()  # Dispose only this partially constructed top-level.
            raise

    def _build(self, parent, read_catalog, read_chat, scheduler, retire_reads):
        win = self.window
        win.title("聊天备份预览（只读，未恢复）")
        win.transient(parent)
        self._scheduler = win if scheduler is None else scheduler
        self._read_catalog, self._read_chat = read_catalog, read_chat
        self._retire_reads = retire_reads
        self._leaf = self._catalog = self._pending = self.preview = None
        self._confirmed_row = None
        self._epoch = object()
        self._owner_thread = get_ident()
        self.closed = False
        win.geometry(f"{min(610, max(315, win.winfo_screenwidth() - 30))}"
                     f"x{min(430, max(235, win.winfo_screenheight() - 84))}")
        win.minsize(315, 235)
        box = ttk.Frame(win, padding=12)
        box.pack(fill="both", expand=True)
        buttons = ttk.Frame(box)
        buttons.pack(side="bottom", fill="x", pady=(8, 0))
        self.close_button = ttk.Button(buttons, text="关闭", command=self.close)
        self.close_button.pack(side="right")
        self.action = ttk.Button(buttons)
        self.action.pack(side="left")
        self.heading = ttk.Label(box, text="聊天备份预览（只读，未恢复）", font="TkHeadingFont")
        self.heading.pack(anchor="w")
        self.source = ttk.Label(box, text="")
        self.source.pack(anchor="w", pady=(4, 0))
        self.note = ttk.Label(box, text="")
        self.note.pack(fill="x", pady=(4, 8))
        pane = ttk.Frame(box)
        pane.pack(fill="both", expand=True)
        self.tree = tree = ttk.Treeview(pane, columns=("ordinal", "title", "count"), show="headings",
                                       selectmode="browse", height=6)
        for key, label, width in (("ordinal", "会话", 52), ("title", "备份会话标题", 165), ("count", "消息数", 67)):
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=width, stretch=key == "title")
        bar = ttk.Scrollbar(pane, orient="vertical", command=tree.yview)
        bar.pack(side="right", fill="y")
        tree.configure(yscrollcommand=bar.set)
        tree.pack(fill="both", expand=True)
        tree.bind("<<TreeviewSelect>>", self._selection_changed)
        for key in ("<Return>", "<KP_Enter>"):
            tree.bind(key, self._key(self.open_selected))
            self.action.bind(key, self._key(self.action.invoke))
            self.close_button.bind(key, self._key(self.close))
        win.bind("<Escape>", self._key(self.close))
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Destroy>", self._destroyed)
        self.offer(None)

    @staticmethod
    def _key(call):
        def handle(_):
            call()
            return "break"
        return handle

    def _status(self, notice, label, command=None):
        self.note.configure(text=notice)
        self.action.configure(text=label, command=command or (lambda: None),
                              state="disabled" if command is None else "normal")

    def _clear(self):
        self._confirmed_row = None
        self._epoch = object()
        pending, self._pending = self._pending, None
        if pending is not None and pending[1] is not None:
            self._scheduler.after_cancel(pending[1])
        self._catalog = None
        if self._retire_reads is not None:
            self._retire_reads(closed=self.closed)
        preview, self.preview = self.preview, None
        if preview is not None:
            preview.close()

    def _destroyed(self, event):
        if event.widget is self.window:
            self.closed = True
            self._clear()
            self._leaf = None
            self._read_catalog = self._read_chat = self._retire_reads = None

    def close(self):
        if not self.closed:
            self.window.destroy()

    def offer(self, leaf):
        """Replace the single locally chosen backup. Offering it does not read."""
        if self.closed:
            return
        self._clear()
        self.tree.delete(*self.tree.get_children())
        self._leaf = leaf if type(leaf) is str and _BACKUP_NAME.fullmatch(leaf) else None
        self.source.configure(text="" if self._leaf is None else f"已选择：{self._leaf}")
        if self._leaf is None:
            self._status("尚未选择备份。", "查看会话目录")
            return
        self._ready_for_catalog("仅查看这份备份，不会恢复或写入工作区。")

    def _ready_for_catalog(self, notice):
        epoch = self._epoch
        self._status(notice, "查看会话目录", lambda: self.read_catalog(epoch))

    def _queue(self, source, args, finish):
        stamp = object()
        owner_ref = ref(self)

        def done(result):
            owner = owner_ref()
            if (owner is None or get_ident() != owner._owner_thread or owner.closed
                    or owner._pending is None or owner._pending[0] is not stamp):
                return
            _, _, generation, captured, handler = owner._pending
            owner._pending = None
            getattr(owner, handler)(generation, captured, result)

        def start():
            if self.closed or self._pending is None or self._pending[0] is not stamp:
                return
            _, _, generation, captured, handler = self._pending
            self._pending = (stamp, None, generation, captured, handler)
            if handler == "_preview_finished" and not self._row_still_confirmed(captured[1]):
                self._pending = None
                self._selection_ready()
                return
            try:
                getattr(self, source)(*args, confirmed=True, done=done)
            except Exception:
                if self._pending is None or self._pending[0] is not stamp:
                    raise  # A consumer failure is not a provider error.
                done(None)

        self._pending = (stamp, self._scheduler.after_idle(start), self._epoch, args, finish)

    def _current(self, epoch):
        return not self.closed and self._epoch is epoch

    def read_catalog(self, epoch):
        if not self._current(epoch) or self._leaf is None or self._pending is not None or self._catalog is not None:
            return
        leaf = self._leaf
        self._status("正在核对并读取目录，不会打开消息正文。", "查看会话目录")

        self._queue("_read_catalog", (leaf,), "_catalog_finished")

    def _catalog_finished(self, generation, captured, result):
        leaf, = captured
        if not self._current(generation):
            return
        if not _page_matches(leaf, result):
            self._failed("无法查看这份备份的目录。请重新确认；工作区未更改。")
            return
        self._catalog = result
        for i, row in enumerate(result.rows, 1):
            stamp = row.created_at[:16].replace("T", " ") + " UTC"
            self.tree.insert("", "end", iid=row.id,
                             values=(i, f"{_literal(row.title, multiline=False)}  ·  {stamp}", row.message_count))
        if not result.rows:
            self._status("这份备份没有会话。", "查看所选会话")
            return
        self.tree.focus(result.rows[0].id)
        self.tree.selection_set(result.rows[0].id)
        notice = ("仅显示最近 16 段会话。请选择要查看的会话。"
                  if result.has_more else "请选择一段会话，然后确认查看消息。")
        self._status(notice, "查看所选会话", lambda: self.open_selected(generation))
        self._focus_owned(self.tree)

    def _focus_owned(self, control):
        focus = self.window.focus_get()
        if focus is not None and focus.winfo_toplevel() is self.window:
            control.focus_set()

    def _failed(self, notice):
        self._clear()
        self.tree.delete(*self.tree.get_children())
        self._ready_for_catalog(notice)

    def _row_still_confirmed(self, ident):
        # Tk's selection may have changed before its virtual event is delivered.
        return self._confirmed_row == ident and self.tree.selection() == (ident,)

    def _selection_ready(self):
        self._confirmed_row = None
        generation = self._epoch
        self._status("选择已更改。请确认要查看的会话。", "查看所选会话",
                     lambda: self.open_selected(generation))

    def _selection_changed(self, _event):
        if self.closed or self._confirmed_row is None or self._row_still_confirmed(self._confirmed_row):
            return
        self._confirmed_row = None
        # Returning to the same row later must not revive its previous consent.
        if self.preview is not None:
            self.preview.close()
            self.preview = None
        if self._pending is None:
            self._selection_ready()
        else:
            # A started reader may still own its input; let it finish without
            # queuing a different row or opening either body automatically.
            self._status("选择已更改。上次预览不会显示，读取结束后可重新确认。", "查看所选会话")

    def open_selected(self, epoch=None):
        # A UI keyboard event uses the current widget, not a selector from
        # outside the view. A retained native button command has its epoch.
        if self.closed or (epoch is not None and not self._current(epoch)) or self._pending is not None:
            return
        catalog = self._catalog
        rows = self.tree.selection()
        if catalog is None or len(rows) != 1 or not any(row.id == rows[0] for row in catalog.rows):
            return
        ident = rows[0]
        if self.preview is not None:
            self.preview.close()
            self.preview = None
        self._confirmed_row = ident
        self._status("正在核对这份备份和所选会话。", "查看所选会话")

        self._queue("_read_chat", (catalog, ident), "_preview_finished")

    def _preview_finished(self, generation, captured, result):
        catalog, ident = captured
        if not self._current(generation) or self._catalog is not catalog:
            return
        if not self._row_still_confirmed(ident):
            self._selection_ready()
            return
        if result is None:
            self._failed("备份无法再次核对。请重新查看目录；工作区未更改。")
            return
        def dismissed(child, owned_focus):
            if self.closed or self.preview is not child:
                return
            self.preview = None
            # Only a user dismissal can return keyboard control to the still
            # selected row. A replacement, stale callback or other editor cannot.
            if (owned_focus and self._current(generation) and self._catalog is catalog
                    and self._row_still_confirmed(ident) and self.tree.winfo_viewable()):
                self.tree.focus_set()

        preview = BackupChatDialog(self.window, on_dismiss=dismissed)
        ticket = preview.begin(catalog._binding.leaf, (ident,), confirmed=True)
        if not preview.finish(ticket, result):
            preview.close()
            self._failed("所选会话无法预览。请重新查看目录；工作区未更改。")
            return
        self.preview = preview
        self._status("仅预览所选会话，未恢复。", "查看所选会话", lambda: self.open_selected(generation))
        # Return was an explicit user action, but a late callback must
        # not steal focus from another editor or window.
        focus = self.window.focus_get()
        if focus is not None and focus.winfo_toplevel() is self.window:
            preview.text.focus_set()
