"""Native owner preview only; this dialog never hands settings to a listener."""
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
import unicodedata

from mobile_desktop_phone_setup import (
    DesktopPhoneContext, DesktopPhoneReadiness, DesktopPhoneSetupView, DesktopPhoneTLSFiles,
    check_desktop_phone_readiness, check_desktop_phone_setup,
)


_FIELDS = (("certificate", "服务证书"), ("private_key", "私钥文件"), ("trust_bundle", "信任文件"))
_ROLES = frozenset(name for name, _ in _FIELDS)
_START = ("手机尚未连接", "可以检查当前会话的本机工作区，也可以直接返回桌面。")
_TLS_HELP = "可选的离线证书检查。它不会开通手机续聊；自签证书可同时作为信任文件。"
_CHECKING = ("正在进行本机检查", "不会连接手机或模型。关闭窗口会丢弃本次结果。")
_STALE = ("当前会话已变化", "本次选择及结果已丢弃。关闭后，在新会话中重新打开设置检查。")
_FAILED = ("未能完成检查", "请稍后再试。没有启动服务，也没有配对。")
_NO_MODEL = "未配置本机模型，暂不能做离线证书检查。检查本机工作区不受影响。"


@dataclass(frozen=True, repr=False)
class DesktopPhoneSetupTarget:
    context: DesktopPhoneContext
    selection_generation: int
    title: str = field(compare=False)
    ordinary_unix: bool = field(default=False, kw_only=True)


def _short_title(value):
    if type(value) is not str:
        return "当前会话"
    safe = "".join(ch for ch in value[:64] if ch.isprintable() and not unicodedata.category(ch).startswith("C"))
    return safe.strip() or "当前会话"


def show_phone_setup_prerequisites(parent, *, has_conversations, ordinary_unix=False):
    """One app-local, non-blocking help sheet. Opening it is not authorization."""
    import tkinter as tk
    from tkinter import ttk

    # Use the same Tk control tree on Windows and Aqua. Never steal a grab
    # from another dialog, or start a second (native or Tcl) event loop.
    if parent.grab_current() is not None or "phone_prerequisites" in parent.children:
        return
    origin = parent.focus_get()
    win = tk.Toplevel(parent, name="phone_prerequisites")
    win.withdraw()
    win.title("手机续聊接入条件")
    win.transient(parent)
    win.resizable(False, False)

    def dismiss(_event=None):
        if win.grab_current() is win:
            win.grab_release()
            if origin is not None and origin.winfo_exists():
                origin.focus_set()
        win.destroy()
        return "break"

    selected = ("请选择一条已有的本机会话。" if has_conversations else
                "如果想做检查，请先在左栏用「新建会话」建立一条本机会话。")
    if ordinary_unix and not has_conversations:
        selected = "如果想做检查，先点左栏的「＋ 新会话」建立本机会话。"
    wrap = min(480, max(240, parent.winfo_screenwidth() - 88))
    sections = (
        ("summary", "当前启动仅限这台电脑，手机不能连接。" if ordinary_unix else
         "当前 Windows 安装版尚不能配对或连接真机。"),
        ("instructions", selected + " 然后打开「手机续聊设置检查」，点「检查本机工作区」。"),
        ("local", "这一步只核对当前会话和本机工作区，不需要证书或本机模型，也不会开通手机续聊。"),
        ("future", "以后验收真机，还需获准的私有连接、核对设备身份，并能明确授权和撤回会话。"),
    )
    for name, text in sections:
        ttk.Label(win, name=name, text=text, wraplength=wrap, justify="left",
                  font="TkHeadingFont" if name == "summary" else "TkDefaultFont").pack(
                      anchor="w", padx=20, pady=(18 if name == "summary" else 10, 0))
    done = ttk.Button(win, name="done", text="知道了", default="active", command=dismiss)
    done.pack(anchor="e", padx=20, pady=16)
    win.protocol("WM_DELETE_WINDOW", dismiss)
    win.bind("<Escape>", dismiss)

    def accept(_event):
        done.invoke()
        return "break"

    done.bind("<Return>", accept)
    done.bind("<KP_Enter>", accept)
    try:
        win.tk.call("::tk::PlaceWindow", win, "widget", parent)
        if parent.grab_current() is not None:  # placement processed idle tasks
            win.destroy()
            return
        win.grab_set()
        done.focus_set()
    except tk.TclError:
        if win.winfo_exists():
            win.destroy()
        raise


def _readiness_checklist(view, *, model_missing, ordinary_unix=False):
    state = view.workspace_state
    # Only fixed facts from the explicit local verdict. Never format the
    # workspace path, thread identity/title, user content or TLS filenames.
    if state == "local_scope_only":
        workspace = "本机工作区：已核对选中的会话。"
        next_step = "下一步：保留此结果，等待安装版支持私有配对。这一步不用选证书。"
    elif state == "unavailable" and view.stopped_before_conversation:
        workspace = "本机工作区：未能确认是否私有，未检查会话。"
        if view.storage_stage == "directory":
            workspace += "未能确认数据目录，未检查主数据库。"
        elif view.storage_stage == "database":
            workspace += "数据目录已核对，未能确认主数据库。"
        next_step = "下一步：返回桌面版即可，无需更换会话、选择证书或修改工作区。"
    elif state == "unavailable":
        workspace = "本机工作区：未能核对选中的会话。"
        next_step = "下一步：请确认当前会话仍在列表中，稍后再试。不要改动或替换原工作区。"
    else:
        return None
    if ordinary_unix:
        # This is the ordinary offline Unix launcher, not an enrolled pilot.
        # Report only what this check observed, never a green security gate.
        return "\n".join(("本次本机核对", workspace, "手机连接：未启用。手机不能发送消息、查看回复或上传附件。",
                          "继续使用电脑上的本地会话即可，本次检查不会生成邀请码。"))
    model = "本机模型：未配置。" if model_missing else "本机模型：已配置，未验证可用性。"
    return "\n".join(("本机核对清单（不代表手机已连接）", workspace, model,
                      DesktopPhoneReadiness(state, "").detail, next_step))


def _native_workspace_menu(window):
    return window.tk.call("tk", "windowingsystem") == "win32"


def _launch(fn):
    Thread(target=fn, name="desktop-phone-setup-preview", daemon=True).start()


class DesktopPhoneSetupPreview:
    """Owner-thread state; only the validator runs in a background thread.

    File paths are transient and never part of the visible view. The worker
    gives back only its safe copy, never the prepared settings or fingerprint.
    """
    def __init__(self, target, current_target, choose_file):
        if (type(target) is not DesktopPhoneSetupTarget or type(target.context) is not DesktopPhoneContext
                or not callable(current_target) or not callable(choose_file)):
            raise TypeError("trusted native setup target required")
        self._target, self._current_target, self._choose_file = target, current_target, choose_file
        self._paths = {}
        self._pending = self.checklist = None
        self._model_missing = not target.context.model
        self.ordinary_unix = target.ordinary_unix
        self.closed = self.stale = False
        self.notice = _START

    @property
    def busy(self):
        return self._pending is not None

    @property
    def can_check_readiness(self):
        return not (self.closed or self.stale or self.busy)

    @property
    def can_choose(self):
        return not (self.closed or self.stale or self.busy or self._model_missing or self.ordinary_unix)

    @property
    def can_check(self):
        return self.can_choose and self._paths.keys() == _ROLES

    def chosen(self, role):
        return role in self._paths

    def _discard(self):
        self._paths.clear()
        self.checklist = None
        if self._pending is not None:
            self._pending[1].set()
        self._pending = None
        self._target = self._choose_file = self._current_target = None

    def close(self):
        self.closed = True
        self._discard()

    def _scope_current(self):
        if self.closed or self.stale:
            return False
        try:
            current = self._current_target()
        except Exception:
            current = None
        if type(current) is DesktopPhoneSetupTarget and current == self._target:
            return True
        self.stale = True
        self._discard()
        self.notice = _STALE
        return False

    def copyable_checklist(self):
        return self.checklist if self.checklist is not None and self._scope_current() else None

    def pick(self, role):
        if role not in _ROLES or not self.can_choose or not self._scope_current():
            return False
        self.checklist = None
        # Tk's native picker may run its own event loop; recheck the target
        # before retaining a path that came back after a selection or close.
        try:
            selected = self._choose_file(role)
        except Exception:
            selected = None
        if not self._scope_current():
            return False
        if type(selected) is not str or not selected:
            self._paths.pop(role, None)
            self.notice = ("未选择文件", "没有保留这一项。可继续选择，也可以直接关闭。")
            return False
        self._paths[role] = selected
        self.notice = ("文件已选择", "可手动检查已有证书，也可以直接返回桌面。")
        return True

    def begin(self):
        if not self._scope_current() or not self.can_check:
            return False
        files = DesktopPhoneTLSFiles(**self._paths)
        return self._start_check(self._target.context, files)

    def begin_readiness(self):
        if not self._scope_current() or not self.can_check_readiness:
            return False
        return self._start_check(self._target.context, None)

    def _start_check(self, target, files):
        result_box, cancelled = SimpleQueue(), Event()
        self._pending = (result_box, cancelled)
        self.checklist = None
        self.notice = _CHECKING

        def check():
            if cancelled.is_set():
                return
            try:
                if files is None:
                    view = check_desktop_phone_readiness(enabled=True, context=target,
                                                        confirmed_thread_id=target.selected_thread_id)
                    kind = DesktopPhoneReadiness
                else:
                    view = check_desktop_phone_setup(enabled=True, context=target,
                        confirmed_thread_id=target.selected_thread_id, tls_files=files).view
                    kind = DesktopPhoneSetupView
                view = view if type(view) is kind else None
            except Exception:
                view = None  # No paths, exceptions, or diagnostic secrets in Tk/logs.
            if not cancelled.is_set():
                result_box.put(view)

        try:
            _launch(check)
        except RuntimeError:
            self._pending = None
            self.notice = _FAILED
            return False
        return True

    def poll(self):
        if not self._scope_current() or not self.busy:
            return
        try:
            view = self._pending[0].get_nowait()
        except Empty:
            return
        self._pending = None
        if view is None:
            self.notice = _FAILED
        elif type(view) is DesktopPhoneReadiness:
            self.checklist = _readiness_checklist(view, model_missing=self._model_missing,
                                                   ordinary_unix=self.ordinary_unix)
            self.notice = (view.title, self.checklist or view.detail)
        elif view.state == "validated_local_only":
            self.notice = ("只完成检查 · 尚未配对", view.detail)
        else:
            self.notice = (view.title, view.detail)


class DesktopPhoneSetupDialog:
    def __init__(self, parent, target, current_target):
        import tkinter as tk
        from tkinter import ttk, filedialog

        self.window = win = tk.Toplevel(parent)
        self._timer = self._result_scroll = None
        win.title("手机续聊设置检查")
        win.transient(parent)
        win.minsize(460, 470)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _event: self.close())
        win.bind("<Destroy>", self._destroyed, add="+")
        names = dict(_FIELDS)

        def choose_file(role):
            return filedialog.askopenfilename(parent=win, title=f"选择{names[role]}",
                initialdir=str(Path(target.context.workspace_db).parent),
                filetypes=(("PEM / CRT / KEY", "*.pem *.crt *.key *.cer"), ("所有文件", "*")))

        self.preview = DesktopPhoneSetupPreview(target, current_target, choose_file)
        self._advanced_visible = False
        shell = ttk.Frame(win, padding=(16, 12))
        shell.pack(fill="both", expand=True)
        # Reserve the full action strip first. Long results or a larger system
        # font must not push the actions outside a resized window.
        self._action_bar = bar = ttk.Frame(shell)
        self._copy_bar = ttk.Frame(shell)
        self._copy_checklist = ttk.Button(self._copy_bar, text="复制核对清单", command=self._copy_readiness)
        self._copy_checklist.pack(side="right")
        bar.pack(side="bottom", fill="x", pady=(10, 0))
        self._readiness = ttk.Button(bar, text="检查本机工作区", command=self._begin_readiness,
                                     default="active")
        self._readiness.pack(side="left")
        self._back = ttk.Button(bar, text="返回桌面", command=self.close)
        self._back.pack(side="right")
        self._workspace_commands = None
        if _native_workspace_menu(win):
            # Direct native commands stay reachable by keyboard or a screen
            # reader even if a scaled desktop makes the compact buttons hard
            # to reach. There is no shortcut to certificate or pairing actions.
            commands = self._workspace_commands = tk.Menu(win, tearoff=False)
            for label, key, action in (("检查本机工作区(W)", "W", self._readiness),
                                       ("复制核对清单(C)", "C", self._copy_checklist)):
                commands.add_command(label=label, underline=label.index(key), command=action.invoke)
            win.configure(menu=commands)
        region = ttk.Frame(shell)
        region.pack(fill="both", expand=True)
        canvas = self._scroll = tk.Canvas(region, width=410, height=400, borderwidth=0,
            highlightthickness=0, background=ttk.Style(win).lookup("TFrame", "background"),
            takefocus=True)
        scrollbar = ttk.Scrollbar(region, orient="vertical", command=canvas.yview)
        scrollbar.pack(side="right", fill="y")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        body = ttk.Frame(canvas)
        item = canvas.create_window(0, 0, anchor="nw", window=body)
        body.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox(item)))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(item, width=event.width))
        for key, pages in (("Prior", -1), ("Next", 1)):
            canvas.bind(f"<{key}>", lambda _e, n=pages: canvas.yview_scroll(n, "pages"))
        canvas.bind("<Home>", lambda _e: canvas.yview_moveto(0))
        canvas.bind("<End>", lambda _e: canvas.yview_moveto(1))
        ttk.Label(body, text="预览 · 仅本机").pack(anchor="w")
        ttk.Label(body, text="手机续聊设置检查", font=("TkDefaultFont", 15, "bold")).pack(anchor="w", pady=(3, 5))
        ttk.Label(body, text="当前会话：" + _short_title(target.title), wraplength=410,
                  justify="left").pack(anchor="w")
        self._intro = ttk.Label(body, text="此界面不能配对手机。检查本机工作区无需准备证书或模型。",
                                wraplength=390, justify="left")
        self._intro.pack(anchor="w", pady=(4, 10))
        self._advanced_toggle = ttk.Button(body, command=self._toggle_advanced)
        if not target.ordinary_unix:
            self._advanced_toggle.pack(anchor="w")
        self._advanced_panel = ttk.Frame(body)
        ttk.Label(self._advanced_panel, text=_TLS_HELP if self.preview.can_choose else _NO_MODEL,
                  wraplength=390, justify="left").pack(anchor="w", pady=(4, 6))
        files = ttk.LabelFrame(self._advanced_panel, text="已有 TLS 文件", padding=(9, 6))
        files.pack(fill="x")
        files.columnconfigure(1, weight=1)
        self._choices, self._buttons = {}, {}
        for index, (role, title) in enumerate(_FIELDS):
            variable = self._choices[role] = tk.StringVar(master=win)
            ttk.Label(files, text=title).grid(row=index, column=0, sticky="w", padx=(3, 8), pady=3)
            ttk.Label(files, textvariable=variable).grid(row=index, column=1, sticky="w", pady=3)
            button = self._buttons[role] = ttk.Button(files, text="选取…", command=lambda r=role: self._pick(r))
            button.grid(row=index, column=2, sticky="e", pady=3)
        self._check = ttk.Button(self._advanced_panel, text="检查已有证书", command=self._begin)
        self._check.pack(anchor="e", pady=(6, 0))
        self._heading, self._detail = tk.StringVar(master=win), tk.StringVar(master=win)
        self._heading_label = ttk.Label(body, textvariable=self._heading, font=("TkDefaultFont", 10, "bold"))
        self._heading_label.pack(anchor="w", pady=(8, 1))
        self._detail_label = ttk.Label(body, textvariable=self._detail, wraplength=390, justify="left")
        self._detail_label.pack(anchor="w")
        self._render()
        self._readiness.focus_set()
        self._timer = win.after(100, self._pump)

    def _toggle_advanced(self):
        if self.preview.closed or self.preview.stale or self.preview.busy or self.preview.ordinary_unix:
            return
        self._advanced_visible = not self._advanced_visible
        self._render()
        self._advanced_toggle.focus_set()

    def _pick(self, role):
        if self._advanced_visible:
            self.preview.pick(role)
            if not self.preview.closed:
                self._render()

    def _begin(self):
        if self._advanced_visible:
            self.preview.begin()
            self._render()

    def _begin_readiness(self):
        self.preview.begin_readiness()
        self._render()

    def _copy_readiness(self):
        from tkinter import TclError

        if self.preview.closed:
            return False
        text = self.preview.copyable_checklist()
        if text is None:
            self._render()
            return False
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(text)
        except TclError:
            self._set_copy_status("未能复制核对清单")
            return False
        self._set_copy_status("已复制核对清单")
        return True

    def _set_copy_status(self, text):
        if self._copy_checklist.cget("text") == text:
            return
        self._copy_checklist.configure(text=text)
        if self._workspace_commands is not None:
            label = text + "(C)"
            self._workspace_commands.entryconfigure(1, label=label, underline=label.index("C"))

    def _render(self):
        self._heading.set(self.preview.notice[0])
        self._detail.set(self.preview.notice[1])
        if self.preview.stale:
            self._advanced_visible = False
        self._advanced_toggle.configure(
            text="收起离线证书检查" if self._advanced_visible else "展开离线证书检查（可选）",
            state="normal" if self.preview.can_check_readiness else "disabled")
        if self._advanced_visible and not self._advanced_panel.winfo_manager():
            self._advanced_panel.pack(fill="x", before=self._heading_label)
        elif not self._advanced_visible and self._advanced_panel.winfo_manager():
            self._advanced_panel.pack_forget()
        for role, button in self._buttons.items():
            self._choices[role].set("已选择" if self.preview.chosen(role) else "未选择")
            button.configure(state="normal" if self._advanced_visible and self.preview.can_choose else "disabled")
        self._check.configure(state="normal" if self._advanced_visible and self.preview.can_check else "disabled")
        readiness_state = "normal" if self.preview.can_check_readiness else "disabled"
        self._readiness.configure(state=readiness_state)
        has_checklist = self.preview.checklist is not None
        copy_state = "normal" if has_checklist else "disabled"
        self._copy_checklist.configure(state=copy_state)
        if self._workspace_commands is not None:
            for index, state in ((0, readiness_state), (1, copy_state)):
                if self._workspace_commands.entrycget(index, "state") != state:
                    self._workspace_commands.entryconfigure(index, state=state)
        if has_checklist and not self._copy_bar.winfo_manager():
            self._copy_bar.pack(side="bottom", fill="x", before=self._action_bar)
        elif not has_checklist:
            self._set_copy_status("复制核对清单")
            if self._copy_bar.winfo_manager():
                self._copy_bar.pack_forget()

    def _pump(self):
        self._timer = None
        was_busy = self.preview.busy
        self.preview.poll()
        if not self.preview.closed:
            self._render()
            if was_busy and not self.preview.busy and not self.preview.stale:
                # Let Tk size the result before scrolling it into view.
                self._result_scroll = self._scroll.after_idle(self._show_result)
            if not self.preview.stale:
                self._timer = self.window.after(100, self._pump)

    def _show_result(self):
        self._result_scroll = None
        if not (self.preview.closed or self.preview.stale):
            # A large verdict may be taller than the viewport. Reveal its
            # heading first, not only its closing lines. Tk clamps to the
            # bottom when the full verdict fits. Do not take keyboard focus.
            scroll = self._scroll
            bounds = scroll.bbox("all")
            if bounds and bounds[3] > bounds[1]:
                y = scroll.canvasy(0) + self._heading_label.winfo_rooty() - scroll.winfo_rooty()
                scroll.yview_moveto((y - bounds[1]) / (bounds[3] - bounds[1]))

    def refresh_scope(self):
        self.preview.poll()
        if not self.preview.closed:
            self._render()

    def _teardown(self):
        self.preview.close()
        if self._result_scroll is not None:
            pending, self._result_scroll = self._result_scroll, None
            self._scroll.after_cancel(pending)
        if self._timer is not None:
            timer, self._timer = self._timer, None
            self.window.after_cancel(timer)

    def _destroyed(self, event):
        if event.widget is self.window:
            self._teardown()

    def close(self):
        if not self.preview.closed:
            self._teardown()
            self.window.destroy()
