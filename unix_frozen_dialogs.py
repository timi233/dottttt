"""Native launch notices for the packaged desktop app; no workspace I/O."""
from os import fsdecode
import sys


_ERROR_TEXT = {
    "startup": ("小蛙未能打开", "请关闭这条提示后重新打开小蛙。若仍无法打开，"
                "可重新安装应用。不要删除原工作区。"),
    "workspace": ("本地工作区未能打开", "请确认当前位置可由你的账号读写，再打开小蛙。"
                  "若这个位置不是你在使用的工作区，请保留原资料，不要删除或替换。"),
    "access": ("工作区文件不能读写", "数据库或辅助文件没有给当前账号同时读写的权限。未启动服务。"
               "请保留原件，在另一私有目录准备可读写的完整副本，再从副本打开。"),
    "storage": ("工作区存储无法打开或写入", "请保留原数据库及所有辅助文件。检查本机卷和目录的读写状态；"
                "也可在另一私有目录准备可读写的完整备份副本。不要删除、覆盖或更改原件。"),
    "display": ("无法打开助理窗口", "请在登录图形桌面后重新打开小蛙。"
                "应用不会替你搜索或迁移工作区。"),
    "port": ("本机服务暂时无法启动", "本机所需端口正在使用。先查看小蛙是否已经打开；"
             "如已打开，请使用现有窗口。否则释放占用端口后重试。"),
    "locked": ("工作区正在使用", "请先查看已有的小蛙窗口。若要重新打开，请先正常退出已有实例，"
               "不要删除工作区或锁文件。"),
    "recovery": ("暂时无法核对工作区", "请保留原工作区的全部文件，包括数据库旁的辅助文件。"
                 "可在另一位置从完整备份恢复，或先检查只读副本。不要在原位置新建或删除文件。"),
}

# A fixed, selectable example. No user path, shell evaluation, clipboard
# access, finder selection or service start occurs in the error dialog.
_MAC_WORKING_COPY_STEPS = (
    "app='/实际位置/Dottttt.app'\n"
    "db='/私有工作副本/assistant.sqlite'\n"
    'if test -f "$db" && test -s "$db"; then\n'
    '  "$app/Contents/MacOS/Dottttt" --db "$db" --port 0\n'
    "else\n  printf '%s\\n' '没有找到非空的工作副本，未启动。'\nfi"
)


def confirm_new_workspace(path):
    """Only True authorizes creation; None means the prompt could not be opened."""
    return _show(
        "创建本地工作区",
        "新工作区会保存在这台电脑上。请核对下面的位置。",
        "不会搜索或迁移旧数据。点取消或关闭窗口，不会创建工作区。",
        location=fsdecode(path),
    )


def show_startup_error(kind="startup", *, linux_recovery_help=False):
    """Show fixed recovery advice; never pass exception contents to the dialog."""
    title, advice = _ERROR_TEXT.get(kind, _ERROR_TEXT["startup"]) if type(kind) is str else _ERROR_TEXT["startup"]
    if kind == "storage" and linux_recovery_help is True and sys.platform == "linux":
        advice += ("\n\n如果已有符合要求的单文件冷备份（不是当前正在使用的工作区），"
                   "可在终端查看取回一段聊天的帮助。"
                   "恢复时需明确选择备份和新目录，并确认查看及写入；不会自动恢复。")
        return _show(title, advice, steps="/opt/dottttt/Dottttt recover-chat --help",
                     help_only=True) is True
    if type(kind) is str and kind in ("access", "storage", "recovery") and sys.platform == "darwin":
        advice += ("\n\nFinder 双击应用只会重试默认工作区，不会选取副本。先正常退出小蛙，"
                   "保留原件和完整的冷备份，在只有你能访问的目录另做一份可读写的工作副本。"
                   "没有完整备份就先停在这里。打开工作副本会写入它，不是只读预览。"
                   "只用刚才已核对的同一份应用；若系统安全提示阻止运行，请停止。\n在终端将下面两个示例路径换成实际的绝对路径。")
        return _show(title, advice, steps=_MAC_WORKING_COPY_STEPS) is True
    return _show(title, advice) is True


def _bind_read_only_keys(reader, cancel):
    # Both path/detail readers are disabled Text widgets. Their class would
    # otherwise skip them during focus traversal or consume reading keys.
    # Explicit navigation never changes the displayed path/advice or approves.
    reader.configure(takefocus=True)

    def reader_key(event):
        if event.keysym in ("Prior", "Next"):
            reader.yview_scroll(-1 if event.keysym == "Prior" else 1, "pages")
        elif event.keysym in ("Home", "End"):
            reader.yview_moveto(0 if event.keysym == "Home" else 1)
        else:
            backwards = event.keysym == "ISO_Left_Tab" or event.state & 1
            (reader.tk_focusPrev() if backwards else reader.tk_focusNext()).focus_set()
        return "break"

    for key in ("<Prior>", "<Next>", "<Home>", "<End>", "<Tab>", "<Shift-Tab>"):
        reader.bind(key, reader_key)
    if reader.tk.call("tk", "windowingsystem") == "x11":
        reader.bind("<ISO_Left_Tab>", reader_key)
    reader.bind("<Return>", cancel)
    reader.bind("<Escape>", cancel)


def _show(title, message, footnote="", *, location=None, steps=None, help_only=False):
    # This module is imported by the frozen entry; loading it never starts Tk.
    try:
        import tkinter as tk
        from tkinter import font, ttk
    except ImportError:
        return None

    try:
        root = tk.Tk(className="Dottttt")
    except (tk.TclError, OSError, RuntimeError):
        return None

    first_run = location is not None
    steps_heading = "终端帮助命令（可选择复制）" if help_only else "手动打开工作副本 · 终端示例"
    accepted = False
    shown = False
    focus_idle = None
    try:
        root.withdraw()
        root.title(title + " · 小蛙")
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        width = max(230, min(560, screen_w - 40))
        padding = 16 if width < 410 else 22
        content_width = width - (2 * padding)
        heading = font.nametofont("TkHeadingFont")
        heading = heading.copy()
        heading.configure(weight="bold", size=abs(heading.cget("size")) + 3)
        body = ttk.Frame(root, padding=padding)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="小蛙 · 本地助理").pack(anchor="w")
        ttk.Label(body, text=title, font=heading, wraplength=content_width, justify="left").pack(
            anchor="w", pady=(5, 8))
        ttk.Label(body, text=message, wraplength=content_width, justify="left").pack(anchor="w")

        def help_command_field(parent):
            # A readonly single line keeps a copied terminal command free of
            # surrounding advice and the implicit newline of a Text widget.
            field = ttk.Entry(parent, name="recovery_help_command", font="TkFixedFont")
            field.insert(0, steps)
            field.configure(state="readonly", takefocus=True)

            def select_command(event):
                event.widget.selection_range(0, "end")
                return "break"

            # Some X11 Tk themes bind Ctrl+A to start-of-line.
            field.bind("<Control-a>", select_command)
            return field

        if first_run or steps is not None:
            ttk.Label(body, text="保存位置" if first_run else steps_heading).pack(anchor="w", pady=(12, 3))
            if help_only:
                help_command_field(body).pack(fill="x")
            else:
                path_row = ttk.Frame(body)
                path_row.pack(fill="x")
                path_view = tk.Text(path_row, name="workspace_path" if first_run else "working_copy_steps",
                                    width=10, height=3 if first_run else 8, wrap="char",
                                    font="TkFixedFont", relief="groove", borderwidth=1, padx=8, pady=5)
                scroll = ttk.Scrollbar(path_row, orient="vertical", command=path_view.yview)
                path_view.configure(yscrollcommand=scroll.set)
                path_view.pack(side="left", fill="x", expand=True)
                scroll.pack(side="right", fill="y")
                path_view.insert("1.0", location if first_run else steps)
                path_view.configure(state="disabled")
            if footnote:
                ttk.Label(body, text=footnote, wraplength=content_width, justify="left").pack(
                    anchor="w", pady=(9, 0))

        def finish(choice=False):
            nonlocal accepted
            accepted = choice is True
            root.quit()

        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(16, 0))
        cancel = ttk.Button(actions, name="cancel", text="取消" if first_run else "知道了",
                            default="active", command=finish)
        cancel.pack(side="right" if not first_run else "left")
        if first_run:
            primary = ttk.Button(actions, name="create", text="创建并打开", command=lambda: finish(True))
            primary.pack(side="right")

        def on_return(_event):
            # Enter defaults to cancel. A keyboard user can explicitly focus
            # the create button with Tab, then confirm with Enter or Space.
            if first_run and root.focus_get() == primary:
                primary.invoke()
            else:
                cancel.invoke()
            return "break"

        def on_escape(_event):
            finish()
            return "break"

        root.protocol("WM_DELETE_WINDOW", finish)
        root.bind("<Escape>", on_escape)
        root.bind("<Return>", on_return)
        if not help_only and (first_run or steps is not None):
            _bind_read_only_keys(path_view, on_escape)
        root.update_idletasks()
        height = root.winfo_reqheight()
        available = max(1, screen_h - 48)  # Leave room for the window decorations.
        if height > available or actions.winfo_reqwidth() > content_width:
            # Keep the decision reachable. Do not shorten the path or recovery
            # advice: all of it stays selectable and scrollable in one reader.
            actions.pack_forget()
            for child in body.winfo_children():
                if child is not actions:
                    child.destroy()
            buttons = tuple(actions.winfo_children())
            for button in buttons:
                button.pack_forget()
                button.configure(width=0)
            root.update_idletasks()

            # Measure the actual native theme/font requirements. A mapped
            # button can still have half its label clipped on a narrow screen.
            def natural_width():
                return sum(w.winfo_reqwidth() for w in buttons) + (6 if first_run else 0)

            def action_height(stacked):
                heights = [w.winfo_reqheight() for w in buttons]
                return sum(heights) + 6 if stacked else max(heights)

            if natural_width() > content_width:
                # Reclaim horizontal space before shortening any label.
                width = max(width, min(560, screen_w - 16))
                padding = min(padding, 8)
                body.configure(padding=padding)
                content_width = width - 2 * padding

            minimum_reader = font.nametofont("TkDefaultFont").metrics("linespace") + 12
            room = available - 2 * padding - 8 - minimum_reader
            if first_run and (primary.winfo_reqwidth() > content_width or
                    (natural_width() > content_width and action_height(True) > room)):
                # Only when the full label/stack cannot coexist with a
                # readable path. Preserve user font and explicit creation.
                primary.configure(text="创建")
                footnote += "创建后会打开小蛙。"
                root.update_idletasks()
            elif not first_run and cancel.winfo_reqwidth() > content_width:
                cancel.configure(text="关闭")
                root.update_idletasks()

            stacked = first_run and natural_width() > content_width
            if any(w.winfo_reqwidth() > content_width for w in buttons) or action_height(stacked) > room:
                # No usable decision layout: don't display a clipped approval.
                return None
            if stacked:
                cancel.pack(side="top", fill="x")
                primary.pack(side="top", fill="x", pady=(6, 0))
            else:
                cancel.pack(side="left" if first_run else "right")
                if first_run:
                    primary.pack(side="right")
            actions.pack(side="bottom", fill="x", pady=(8, 0))
            pane = ttk.Frame(body)
            pane.pack(fill="both", expand=True)
            reader = tk.Text(pane, name="launch_details", width=1, height=1, wrap="char",
                             font="TkDefaultFont", padx=4, borderwidth=1, relief="groove",
                             takefocus=True)
            bar = ttk.Scrollbar(pane, orient="vertical", command=reader.yview)
            reader.configure(yscrollcommand=bar.set)
            bar.pack(side="right", fill="y")
            reader.pack(fill="both", expand=True)
            reader.tag_configure("heading", font=heading)
            reader.tag_configure("path", font="TkFixedFont")
            reader.insert("end", "小蛙 · 本地助理\n")
            reader.insert("end", title, "heading")
            reader.insert("end", "\n\n" + message)
            if first_run:
                reader.insert("end", "\n\n保存位置\n")
                reader.insert("end", location, "path")
                reader.insert("end", "\n\n" + footnote)
            elif steps is not None:
                reader.insert("end", "\n\n" + steps_heading)
                # Keep the command keyboard-reachable as its own field in
                # the compact layout too. If even that row cannot fit, retain
                # the entire command in the scrollable reader, never clip it.
                field = help_command_field(body) if help_only else None
                if field is not None and field.winfo_reqheight() + 4 <= room - action_height(stacked):
                    field.pack(side="bottom", fill="x", pady=(4, 0), before=pane)
                else:
                    if field is not None:
                        field.destroy()
                    reader.insert("end", "\n")
                    reader.insert("end", steps, "path")
            reader.configure(state="disabled")
            _bind_read_only_keys(reader, on_escape)
            height = available
        left, top = max(0, (screen_w - width) // 2), max(0, (screen_h - height) // 3)
        root.geometry(f"{width}x{height}+{left}+{top}")
        root.resizable(False, False)
        root.deiconify()
        focus_idle = root.after_idle(cancel.focus_set)
        shown = True
        root.mainloop()
    except (tk.TclError, OSError, RuntimeError):
        return None
    finally:
        try:
            if focus_idle is not None:
                root.after_cancel(focus_idle)
            root.destroy()
        except tk.TclError:
            pass
    return accepted if first_run else shown
