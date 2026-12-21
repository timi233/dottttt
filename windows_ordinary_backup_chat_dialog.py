"""Standalone local Tk preview, not connected to the launcher, files or a service."""
import tkinter as tk
from tkinter import ttk

from windows_ordinary_backup_chat_preview import BackupChatPreview


def _key(callback):
    def handle(_event):
        callback()
        return "break"
    return handle


class BackupChatDialog:
    """The trusted UI owner supplies only its own protected read and original ticket."""

    def __init__(self, parent, *, on_dismiss=None):
        self._on_dismiss = on_dismiss
        self._model = BackupChatPreview()
        self._ticket = None
        self.closed = False
        self.window = win = tk.Toplevel(parent)
        win.title(self._model.view.heading)
        win.transient(parent)
        width = min(580, max(280, win.winfo_screenwidth() - 32))
        height = min(440, max(230, win.winfo_screenheight() - 80))
        win.geometry(f"{width}x{height}")
        win.minsize(min(width, 320), min(height, 240))
        shell = ttk.Frame(win, padding=12)
        shell.pack(fill="both", expand=True)
        self.actions = ttk.Frame(shell)
        self.actions.pack(side="bottom", fill="x", pady=(8, 0))
        self.dismiss = ttk.Button(self.actions, text="关闭预览", command=self._dismiss)
        self.dismiss.pack(side="right")
        self.dismiss.bind("<Return>", _key(self._dismiss))
        self.heading = ttk.Label(shell, text=self._model.view.heading, font="TkHeadingFont")
        self.heading.pack(anchor="w")
        self.note = ttk.Label(shell)
        self.note.pack(anchor="w", fill="x", pady=(4, 8))
        self.body = ttk.Frame(shell)
        self.body.pack(expand=True, fill="both")
        win.bind("<Escape>", _key(self._escape))
        win.protocol("WM_DELETE_WINDOW", self._dismiss)
        win.bind("<Destroy>", self._destroyed)
        self.tree = self.text = self.action = None
        self._render()

    def begin(self, leaf, ids, *, confirmed=False):
        if self.closed:
            return None
        self._ticket = self._model.begin(leaf, ids, confirmed=confirmed)
        self._render()
        return self._ticket

    def finish(self, ticket, rows):
        if self.closed or ticket is None or ticket is not self._ticket:
            return False
        before = self._model.view
        accepted = self._model.finish(ticket, rows)
        if self._model.view is not before:
            self._render()
        return accepted

    def _destroyed(self, event):
        if event.widget is self.window:
            self._on_dismiss = None
            self._model.close()
            self._ticket = self.tree = self.text = self.action = None
            self.closed = True

    def close(self):
        if not self.closed:
            self.window.destroy()

    def _dismiss(self):
        if self.closed:
            return
        try:
            if self._on_dismiss is not None:
                focus = self.window.focus_get()
                self._on_dismiss(self, focus is not None and focus.winfo_toplevel() is self.window)
        finally:
            self.close()

    def _escape(self):
        if self._model.view.selected_id is not None:
            self._back(self._ticket)
        else:
            self._dismiss()

    def _back(self, ticket):
        was = self._model.view.selected_id
        if self._model.back(ticket):
            self._render(return_to=was)

    def _open(self, tree, ticket, item):
        if not self.closed and tree is self.tree and self._model.choose(ticket, item):
            self._render()

    def _button(self, label, callback):
        button = self.action = ttk.Button(self.actions, text=label, command=callback)
        button.pack(side="left")
        for key in ("<Return>", "<KP_Enter>"):
            button.bind(key, _key(callback))

    def _scroll(self, widget):
        bar = ttk.Scrollbar(self.body, orient="vertical", command=widget.yview, takefocus=False)
        bar.pack(side="right", fill="y")
        widget.configure(yscrollcommand=bar.set)
        widget.pack(fill="both", expand=True)

    def _render(self, return_to=None):
        v, ticket = self._model.view, self._ticket
        focus = self.window.focus_get()
        active = focus is not None and focus.winfo_toplevel() is self.window
        for widget in self.body.winfo_children():
            widget.destroy()
        if self.action is not None:
            self.action.destroy()
        self.tree = self.text = self.action = None
        self.note.configure(text=v.notice)
        target = self.dismiss
        if v.chats and v.selected_id is None:
            tree = self.tree = ttk.Treeview(self.body, show="headings", selectmode="browse",
                                            columns=("detail", "title"))
            tree.heading("detail", text="备份中的会话")
            tree.heading("title", text="标题")
            tree.column("detail", width=116, stretch=False)
            tree.column("title", width=180, minwidth=60)
            for chat in v.chats:
                tree.insert("", "end", iid=chat.id, values=(chat.detail, chat.title))
            cursor = return_to or v.chats[0].id
            tree.focus(cursor)
            tree.selection_set(cursor)
            tree.see(cursor)
            self._scroll(tree)
            def open_cursor():
                if not self.closed and tree is self.tree:
                    selected = tree.selection()
                    if len(selected) == 1:
                        self._open(tree, ticket, selected[0])
            def clicked(event):
                item = tree.identify_row(event.y)
                if item:
                    self._open(tree, ticket, item)
                return "break"
            tree.bind("<Double-Button-1>", clicked)
            for key in ("<Return>", "<KP_Enter>"):
                tree.bind(key, _key(open_cursor))
            self._button("查看消息", open_cursor)
            target = tree
        elif v.selected_id is not None:
            chosen = next(c for c in v.chats if c.id == v.selected_id)
            self.note.configure(text=f"{chosen.detail}  ·  {chosen.title}")
            body = self.text = tk.Text(self.body, wrap="word", font="TkTextFont",
                                       padx=10, pady=8, relief="flat", undo=False,
                                       takefocus=True, exportselection=False)
            self._scroll(body)
            body.tag_configure("speaker", font="TkHeadingFont", spacing1=4)
            body.tag_configure("message", lmargin1=8, lmargin2=8, spacing3=6)
            for msg in v.messages:
                stamp = msg.created_at[:16].replace("T", " ") + " UTC"
                body.insert("end", f"{msg.speaker}  ·  {stamp}\n", ("speaker",))
                body.insert("end", msg.text + "\n", ("message",))
            if not v.messages:
                body.insert("end", v.notice)
            body.configure(state="disabled")
            self._button("返回会话列表", lambda: self._back(ticket))
            body.bind("<Tab>", _key(lambda: body.tk_focusNext().focus_set()))
            body.bind("<Shift-Tab>", _key(lambda: body.tk_focusPrev().focus_set()))
            if self.window.tk.call("tk", "windowingsystem") == "x11":
                body.bind("<ISO_Left_Tab>", _key(lambda: body.tk_focusPrev().focus_set()))
            target = body
        if active:
            target.focus_set()
