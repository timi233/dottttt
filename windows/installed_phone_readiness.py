"""Installed Windows readiness evidence: actual frozen Tk; zero network.

Run after the existing same-commit Windows Inno build and stage step:
    python -B windows/installed_phone_readiness.py --installer "$env:DOT_QA_INSTALLER"

Runs only in disposable GitHub Windows CI with the already-built installer and
pinned PyInstaller reader. The driver invokes the ordinary compiled launcher
main and the runner Python's native Tcl/Tk, not the installed bootloader. Substitutes ordinary local
HTTP with a synthetic in-process read-only projection, so the evidence opens
no listener. The real workspace readiness policy and exact GUI are unchanged.
The test does not adjust the temporary profile's ACL: if its privacy cannot
be proven, a truthful unverified verdict passes, but a connected claim never
does. Reproduces a close with the Native Tk idle scroll still pending.
"""
import argparse
import faulthandler
from contextlib import ExitStack, closing
from hashlib import sha256
import os
from pathlib import Path
import socket
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, current_thread, get_native_id
from time import monotonic, sleep
from traceback import extract_tb
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evidence.desktop.windows_target_preflight import any_registration
from windows.installed_attachment_edge import FrozenProduct, INSTALL_FLAGS, INSTALLED_LAUNCHER

REQUIRED = {INSTALLED_LAUNCHER, "assistant_desktop", "assistant_store", "mobile_desktop_phone_setup",
            "mobile_desktop_phone_setup_dialog", "mobile_pairing_dialog", "mobile_first_party_host"}
TITLE = "合成会话 · 手机设置检查"
OTHER = "合成会话 · 不沿用检查结果"
WORKER = "desktop-phone-setup-preview"
_PREREQUISITES_TITLE = "手机续聊接入条件"
# KillTimer cannot retract an already queued WM_TIMER. Keep its callback
# address valid until this one disposable frozen worker exits.
_NATIVE_PREREQUISITES_TIMER = None
_UI_FAILURES = frozenset({
    "main_window_mapping_timeout", "main_window_action_label", "main_window_model_mode",
    "setup_panel_missing", "setup_panel_mapping_timeout", "setup_panel_title",
    "readiness_action_label", "readiness_action_disabled", "certificate_action_enabled",
    "setup_already_chose_files", "pairing_dialog_opened",
    "readiness_result_timeout", "readiness_unknown_result", "readiness_result_unmapped",
    "readiness_pairing_status_missing", "readiness_phone_limit_missing",
    "readiness_attachments_limit_missing", "readiness_unexpected_private_info",
    "readiness_selection_retained", "readiness_preview_not_closed",
    "prerequisites_not_blank", "prerequisites_copy", "prerequisites_modal",
    "prerequisites_side_effect",
})


class _UIFailure(RuntimeError):
    pass


def _ui_check(condition, label):
    if label not in _UI_FAILURES:
        raise AssertionError("invalid fixture check label")
    if not condition:
        raise _UIFailure(label)


def check(condition, label):
    if not condition:
        raise RuntimeError(label)


def _ci_root():
    check(sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true",
          "requires a disposable hosted Windows runner")
    return Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)


def _plain(path, kind):
    info = path.lstat()
    check(kind(info.st_mode) and not getattr(info, "st_file_attributes", 0)
          & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400), "unexpected fixture path type")


def _phase(label):
    print("Installed phone readiness phase: " + label, flush=True)


def _show_native_prerequisites(show, title_text, message, *, detail, parent):
    """Use this thread's Win32 modal pump, never a blocking reader thread."""
    import ctypes as c
    from ctypes import wintypes as w

    global _NATIVE_PREREQUISITES_TIMER
    check(_NATIVE_PREREQUISITES_TIMER is None, "duplicate prerequisite modal in one worker")
    user32 = c.WinDLL("user32", use_last_error=True)
    ui_thread, process = get_native_id(), os.getpid()
    enum_proc = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    timer_proc = c.WINFUNCTYPE(None, w.HWND, w.UINT, c.c_size_t, w.DWORD)

    def native(name, result, *arguments):
        fn = getattr(user32, name)
        fn.restype, fn.argtypes = result, arguments
        return fn

    enumerate_thread = native("EnumThreadWindows", w.BOOL, w.DWORD, enum_proc, w.LPARAM)
    owner = native("GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
    title = native("GetWindowTextW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
    class_name = native("GetClassNameW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
    visible = native("IsWindowVisible", w.BOOL, w.HWND)
    enabled = native("IsWindowEnabled", w.BOOL, w.HWND)
    child = native("GetDlgItem", w.HWND, w.HWND, c.c_int)
    read = native("SendMessageTimeoutW", c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM,
                  w.UINT, w.UINT, c.POINTER(c.c_size_t))
    post = native("PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    start_timer = native("SetTimer", c.c_size_t, w.HWND, c.c_size_t, w.UINT, timer_proc)
    stop_timer = native("KillTimer", w.BOOL, w.HWND, c.c_size_t)

    def own(window):
        pid = w.DWORD()
        return owner(window, c.byref(pid)) == ui_thread and pid.value == process

    matches = []
    deadline = monotonic() + 4
    stage = "timer_armed"
    diagnostic_close = False
    active = False

    @enum_proc
    def collect(window, _param):
        caption, kind = c.create_unicode_buffer(64), c.create_unicode_buffer(32)
        # GetWindowText can send WM_GETTEXT in-process. Only do it on this
        # exact thread and on a native dialog, not arbitrary Tk windows.
        if (visible(window) and own(window) and class_name(window, kind, len(kind))
                and kind.value == "#32770" and title(window, caption, len(caption))
                and caption.value == _PREREQUISITES_TITLE):
            matches.append(window)
        return True

    @timer_proc
    def tick(_window, _message, _timer_id, _ticks):
        nonlocal stage, diagnostic_close
        if not active or diagnostic_close or stage == "observer_error":
            return
        try:
            matches.clear()
            enumerate_thread(ui_thread, collect, 0)
            expired = monotonic() >= deadline
            if len(matches) != 1:
                if expired and stage != "missing_or_ambiguous":
                    stage = "missing_or_ambiguous"
                    _phase("first-run modal missing or ambiguous")
                return
            window, = matches
            if not own(window):
                return
            if expired:
                # Never count recovery close as success. Never send any
                # message to an unknown, ambiguous, or third-party HWND.
                diagnostic_close = True
                _phase("first-run modal diagnostic close: " + stage)
                post(window, 0x0010, 0, 0)  # WM_CLOSE
                return
            if stage == "default_posted":
                return
            if stage != "matching_dialog":
                stage = "matching_dialog"
                _phase("first-run native dialog identified")
            button = child(window, 1)  # IDOK
            if button and own(button) and visible(button) and enabled(button):
                default_id = c.c_size_t()
                default_ok = (read(window, 0x400, 0, 0, 0x0002, 250, c.byref(default_id))
                              and default_id.value == 0x534B0001)  # DM_GETDEFID, DC_HASDEFID | IDOK
                if default_ok and post(window, 0x0111, 1, button):  # WM_COMMAND / IDOK
                    stage = "default_posted"
                    _phase("first-run native default OK posted")
        except Exception:
            stage = "observer_error"
            _phase("first-run native observer error")

    _NATIVE_PREREQUISITES_TIMER = tick
    timer_id = 0
    stopped = False
    try:
        timer_id = start_timer(None, 0, 25, tick)
        check(bool(timer_id), "could not arm native prerequisite observer")
        active = True
        _phase("first-run entering native modal")
        dismissed = show(title_text, message, detail=detail, parent=parent)
    finally:
        active = False
        if timer_id:
            stopped = bool(stop_timer(None, timer_id))
    if not stopped:
        _phase("first-run native timer did not cancel")
    passed = stopped and stage == "default_posted" and not diagnostic_close
    _phase("first-run native modal returned: " + ("default" if passed else stage))
    return dismissed, passed


def _run_product_ui(profile):
    import tkinter as tk
    from tkinter import filedialog, messagebox
    from assistant_store import AssistantStore
    import mobile_desktop_phone_setup_dialog as dialog
    import mobile_first_party_host
    import mobile_pairing_dialog
    import windows_launcher as launcher

    outcomes, attempted, errors, ordinary = [], [], [], []
    row_snapshot = []
    baselines = []
    db_holder = []
    ready = Event()
    stop = Event()
    blank_projection = Event()
    reveal_threads = Event()
    checking_prerequisites = Event()
    first_run = []
    real_connect = sqlite3.connect
    native_info = messagebox.showinfo
    actual_readiness = dialog.check_desktop_phone_readiness

    def deny(*_a, **_k):
        attempted.append(True)
        raise AssertionError("readiness attempted a forbidden effect")

    def guarded_connect(*args, **kwargs):
        if current_thread().name == WORKER or checking_prerequisites.is_set():
            return deny(*args, **kwargs)
        return real_connect(*args, **kwargs)

    def guarded_readiness(*args, **kwargs):
        if not reveal_threads.is_set():
            return deny(*args, **kwargs)
        return actual_readiness(*args, **kwargs)

    def no_http_service(db, port, model, model_url, *, on_ready):
        # No opt-in kwargs. The product Backend/main must choose its ordinary
        # path. Only the HTTP boundary is replaced with a local database seam.
        check(Path(db) == profile / "Dottttt" / "data" / "assistant.sqlite" and model is None,
              "ordinary startup did not use the isolated, default offline workspace")
        with closing(AssistantStore(db)) as store:
            row_snapshot.extend(store.new_thread(name) for name in (TITLE, OTHER))
            baselines.append(Path(db).read_bytes())
            db_holder.append(Path(db))
            on_ready(SimpleNamespace(server_port=port, assistant=SimpleNamespace(store=store),
                                     shutdown=stop.set))
            ready.set()
            check(stop.wait(25), "ordinary readiness runner did not shut down")

    def read_only_projection(_api, path, body=None, **kw):
        check(ready.wait(3) and body is None and not kw, "unexpected non-read UI command")
        if path == "/api/assistant":
            if not reveal_threads.is_set():
                blank_projection.set()
                return {"threads": [], "model_enabled": False}
            return {"threads": list(reversed(row_snapshot)), "model_enabled": False}
        # These views are only surrounding UI bookkeeping; the readiness
        # function still reads the genuine existing AssistantStore itself.
        check(path.startswith("/api/assistant/threads/"), "unexpected ordinary UI route")
        return {"messages": [], "links": [], "proposals": [], "turns": []}

    actual_init = launcher.InstalledWindow.__init__
    actual_run_gui = launcher.run_gui
    actual_pump = dialog.DesktopPhoneSetupDialog._pump
    observed = []

    def run_gui_observed(port, web, **kw):
        check(not web and set(kw) == {"phone_setup_context", "model_setup"},
              "ordinary CArchive entry did not pass the expected native preview")
        ordinary.append(True)
        _phase("ordinary native GUI starting")
        return actual_run_gui(port, web, **kw)

    def record_error(exc, phase):
        frames = [frame.lineno for frame in extract_tb(exc.__traceback__)
                  if Path(frame.filename).name == Path(__file__).name
                  and frame.name not in {"check", "_ui_check"}]
        code = exc.args[0] if type(exc) is _UIFailure and exc.args[0] in _UI_FAILURES else "unexpected"
        errors.append(f"{phase}:{code}:{type(exc).__name__}:{frames[-1] if frames else 'external'}")

    def init_observed(app, root, api, **kw):
        actual_init(app, root, api, **kw)
        deadline = monotonic() + 12

        def no_pairing_or_files(panel):
            _ui_check(not any(panel.preview.chosen(role) for role in panel._buttons), "setup_already_chose_files")
            _ui_check(app._mobile_dialog is None, "pairing_dialog_opened")

        def panel_mapped(panel):
            try:
                _ui_check(monotonic() < deadline, "setup_panel_mapping_timeout")
                if not (panel.window.winfo_viewable() and panel._readiness.winfo_viewable()
                        and panel._check.winfo_viewable()):
                    root.after(25, panel_mapped, panel)
                    return
                _ui_check(str(panel.window.title()) == "手机续聊设置检查", "setup_panel_title")
                _ui_check(str(panel._readiness.cget("text")) == "检查本机工作区", "readiness_action_label")
                _ui_check(panel._readiness.instate(["!disabled"]), "readiness_action_disabled")
                _ui_check(panel._check.instate(["disabled"]), "certificate_action_enabled")
                no_pairing_or_files(panel)
                observed.append((panel, app, root))
                _phase("selected local check starting")
                panel._readiness.invoke()
                root.after(8000, result_timeout)
            except Exception as exc:
                record_error(exc, "setup_panel")
                root.quit()

        def result_timeout():
            if not outcomes:
                errors.append("result:readiness_result_timeout")
                root.quit()

        def stage():
            try:
                _ui_check(monotonic() < deadline, "main_window_mapping_timeout")
                if (not root.winfo_viewable() or not app.mobile_button.winfo_viewable()
                        or len(app.thread_rows) != 2 or not app.chat_id):
                    root.after(25, stage)
                    return
                _ui_check(str(app.mobile_button.cget("text")) == "手机续聊设置检查", "main_window_action_label")
                _ui_check("离线模式" in str(app.connection.get()), "main_window_model_mode")
                app.activate(row_snapshot[0]["id"])
                app.mobile_button.invoke()
                panel = app._phone_setup_dialog
                _ui_check(panel is not None, "setup_panel_missing")
                # Native mapping is asynchronous on Win32. Wait for the actual
                # widgets instead of assuming invoke synchronously mapped them.
                root.after(25, panel_mapped, panel)
            except Exception as exc:
                record_error(exc, "main_window")
                root.quit()
        def blank_stage():
            try:
                _ui_check(monotonic() < deadline, "main_window_mapping_timeout")
                if (not root.winfo_viewable() or not app.mobile_button.winfo_viewable()
                        or app.active or not blank_projection.is_set()):
                    root.after(25, blank_stage)
                    return
                _ui_check(not app.thread_rows and app.chat_id is None, "prerequisites_not_blank")
                _phase("first-run unselected native action visible")
                modal_calls = []

                def checked_info(title, message, *, detail, parent):
                    _ui_check(title == _PREREQUISITES_TITLE and parent is root
                              and "安装版尚不能配对或连接真机" in message
                              and all(word in detail for word in ("新建会话", "检查本机工作区",
                                                                  "不需要证书或本机模型", "不会开通手机续聊")),
                              "prerequisites_copy")
                    dismissed, proved = _show_native_prerequisites(
                        native_info, title, message, detail=detail, parent=parent)
                    _ui_check(proved and dismissed == messagebox.OK, "prerequisites_modal")
                    modal_calls.append(True)
                    return dismissed

                checking_prerequisites.set()
                try:
                    with patch.object(messagebox, "showinfo", checked_info):
                        app.mobile_button.invoke()
                finally:
                    checking_prerequisites.clear()
                _ui_check(modal_calls == [True], "prerequisites_modal")
                _ui_check(app.chat_id is None and not app.thread_rows and app._phone_setup_dialog is None
                          and app._mobile_dialog is None and len(db_holder) == 1 and not attempted
                          and db_holder[0].read_bytes() == baselines[0], "prerequisites_side_effect")
                first_run.append(True)
                reveal_threads.set()
                app.refresh(True)
                root.after(25, stage)
            except Exception as exc:
                record_error(exc, "prerequisites")
                root.quit()
        root.after(25, blank_stage)

    def observe_result(panel):
        actual_pump(panel)
        if not observed or panel is not observed[0][0] or panel._result_scroll is None:
            return
        _panel, app, root = observed.pop()
        try:
            heading, detail = str(panel._heading.get()), str(panel._detail.get())
            status = {
                "已核对当前会话和工作区，尚不能连接手机": "local_scope_only",
                "未能核对当前会话和私有工作区": "workspace_not_proved",
            }.get(heading)
            _ui_check(status is not None, "readiness_unknown_result")
            _ui_check(panel.window.winfo_viewable() and panel._detail_label.winfo_viewable(),
                      "readiness_result_unmapped")
            _ui_check("配对：未启动" in detail and "没有可给手机使用的配对卡" in detail,
                      "readiness_pairing_status_missing")
            _ui_check("Windows 安装版还没有能连接真机的入口" in detail, "readiness_phone_limit_missing")
            _ui_check("手机上传三份文件：尚不可用" in detail, "readiness_attachments_limit_missing")
            _ui_check(TITLE not in detail and str(profile) not in detail, "readiness_unexpected_private_info")
            _ui_check(panel._readiness.instate(["!disabled"]), "readiness_action_disabled")
            _ui_check(panel._check.instate(["disabled"]), "certificate_action_enabled")
            _ui_check(app._mobile_dialog is None, "pairing_dialog_opened")
            # Deliberately close before the already scheduled idle scroll.
            app.activate(row_snapshot[1]["id"])
            _ui_check(str(panel._heading.get()) == "当前会话已变化" and panel._readiness.instate(["disabled"]),
                      "readiness_selection_retained")
            app.close_phone_setup()
            _ui_check(panel.preview.closed and not panel.window.winfo_exists(), "readiness_preview_not_closed")
            outcomes.append(status)
        except Exception as exc:
            record_error(exc, "result")
        root.quit()

    with ExitStack() as patches:
        for obj, attr, fake in (
            (launcher, "serve", no_http_service),
            (launcher, "run_gui", run_gui_observed),
            (launcher.InstalledWindow, "__init__", init_observed),
            (launcher.AssistantAPI, "request", read_only_projection),
            (socket, "socket", deny), (socket, "getaddrinfo", deny),
            (sqlite3, "connect", guarded_connect),
            (filedialog, "askopenfilename", deny), (messagebox, "showerror", deny),
            (dialog, "check_desktop_phone_setup", deny),
            (dialog, "check_desktop_phone_readiness", guarded_readiness),
            (dialog.DesktopPhoneSetupDialog, "_pump", observe_result),
            (mobile_first_party_host, "open_first_party_mobile_host", deny),
            (mobile_pairing_dialog, "MobilePairingDialog", deny),
            (launcher, "run_trusted_mobile_desktop", deny), (launcher, "run_trusted_outbound_desktop", deny),
        ):
            patches.enter_context(patch.object(obj, attr, fake))
        check(launcher.main([]) == 0, "ordinary launcher did not return")
    check(not errors, "native readiness checks failed: " + ",".join(errors))
    check(first_run == [True] and len(outcomes) == len(ordinary) == len(db_holder) == 1
          and not attempted and stop.is_set(), "readiness evidence incomplete")
    check(db_holder[0].read_bytes() == baselines[0]
          and not list(db_holder[0].parent.glob(".dot-mobile-*")), "readiness changed the local workspace")
    return outcomes[0]


def _frozen_worker(executable):
    runner = _ci_root()
    box = executable.parent.parent
    profile = Path(os.environ["LOCALAPPDATA"])
    check(box.parent == runner and box.name.startswith("dot-readiness-ci-")
          and executable == box / "Installed" / "Dottttt.exe" and profile == box / "LocalProfile"
          and not (profile / "Dottttt").exists(), "not a fresh, dedicated hosted install")
    for target in (box, profile, executable.parent, executable.parent / "_internal"):
        _plain(target, stat.S_ISDIR)
    _plain(executable, stat.S_ISREG)
    # A missing/different modal can block Tcl before any Tk after callback.
    # In this disposable child, fail with an owning-thread stack well before
    # the parent install timeout rather than closing any unproved window.
    _phase("frozen worker mount starting")
    faulthandler.dump_traceback_later(28, repeat=False, exit=True)
    try:
        mount = FrozenProduct(executable, required=REQUIRED, installed_launcher=True)
        sys.meta_path.insert(0, mount)
        _phase("frozen worker mounted")
        status = _run_product_ui(profile)
    finally:
        faulthandler.cancel_dump_traceback_later()
    check(REQUIRED <= mount.loaded and all(getattr(sys.modules[name], "__loader__", None) is mount
              for name in mount.product & sys.modules.keys()), "ordinary Tk modules not loaded from installed code")
    print("Installed native first-run phone prerequisites: default dismissal; no conversation or service created.")
    print(f"Installed native phone readiness: {status}; no pairing, TLS picker, sockets or new database.")


def _installed_test(setup):
    runner = _ci_root()
    _plain(setup, stat.S_ISREG)
    check(setup.name == "Dottttt-Setup-x64.exe" and setup.parent.parent == ROOT / "windows-output"
          and setup.parent.name.startswith("qa-"), "use the exact installer staged by Windows CI")
    before = sha256(setup.read_bytes()).digest()
    # LOCALAPPDATA isolates app data, not Inno's shared AppId in the
    # runner user's Windows uninstall registry. Never reuse a prior install.
    check(not any_registration(), "an earlier package registration is still present")
    with TemporaryDirectory(prefix="dot-readiness-ci-", dir=runner) as temp:
        box = Path(temp).resolve(strict=True)
        installed, profile = box / "Installed", box / "LocalProfile"
        profile.mkdir()
        env = {**os.environ, "LOCALAPPDATA": str(profile), "PYTHONUTF8": "1"}
        env.pop("PYTHONPATH", None)
        executable = installed / "Dottttt.exe"
        try:
            subprocess.run([str(setup), *INSTALL_FLAGS, "/DIR=" + str(installed)],
                           cwd=box, env=env, check=True, timeout=120)
            check(any_registration(), "the disposable installer did not register")
            subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                            "--frozen-worker", str(executable)], cwd=box, env=env, check=True, timeout=60)
        finally:
            # A setup error can happen after writing its uninstaller. Use
            # only this fixture's own plain EXE+DAT pair, never a registry
            # command, and never remove registry keys directly.
            uninstallers = tuple(installed.glob("unins*.exe"))
            if uninstallers:
                check(len(uninstallers) == 1, "ambiguous disposable uninstaller; cleanup unconfirmed")
                tool, = uninstallers
                _plain(installed, stat.S_ISDIR)
                _plain(tool, stat.S_ISREG)
                _plain(tool.with_suffix(".dat"), stat.S_ISREG)
                subprocess.run([str(tool), *INSTALL_FLAGS], cwd=box, env=env, check=True, timeout=90)
            deadline = monotonic() + 3
            while executable.exists() or any_registration():
                check(monotonic() < deadline, "disposable installation cleanup unconfirmed")
                sleep(.05)
            check(sha256(setup.read_bytes()).digest() == before, "staged installer changed")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_mutually_exclusive_group(required=True)
    modes.add_argument("--installer", type=Path)
    modes.add_argument("--frozen-worker", type=Path, help=argparse.SUPPRESS)
    args = cli.parse_args()
    if args.installer:
        _installed_test(args.installer.resolve(strict=True))
    else:
        _frozen_worker(args.frozen_worker.resolve(strict=True))
