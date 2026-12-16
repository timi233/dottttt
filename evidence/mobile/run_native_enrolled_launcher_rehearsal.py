"""Opt-in Linux native startup + enrolled permission rehearsal (no SEND/model).

Run only on an isolated, authenticated private X11 display in a fresh Linux
loopback-only network namespace. No existing profile, cert, server, or phone
is accepted. Disposable synthetic leaf keys never enter system trust.
"""
from contextlib import ExitStack, closing, contextmanager
import ctypes
import json
import os
from pathlib import Path
import re
from select import select
import signal
import socket
import sqlite3
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired, run
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from time import monotonic, sleep

from evidence.desktop.frozen_unix_acceptance import (
    await_condition, display, isolated_environment, listeners, no_listener, request, x11_visible,
)
from evidence.mobile.run_enrolled_joined_egress_race import HANDSET_HOST
from evidence.mobile.run_enrolled_pairing_provisional_wire import check, decode_complete, fixture_certs
from evidence.mobile.run_enrolled_text_pre_send_control import fresh_request
from evidence.mobile.run_enrolled_text_restart_lifetimes import _digest_cert, tls_client, tls_server
from evidence.mobile.test_outbound_owner_process_ipc import _isolated

from assistant_desktop import row_id
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate, open_desktop_verifier
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import CONFIRM_ROUTE, ENROLLED_BOOTSTRAP_HEADER, ENROLLED_BOOTSTRAP_ROUTE, ENROLLED_COOKIE, open_enrolled_pairing
from mobile_enrolled_pairing_listener import open_enrolled_pairing_listener
from mobile_enrolled_phone_identity import (
    EnrolledPhonePin, approve_enrolled_phone_listener, bind_enrolled_phone_sni,
    enroll_phone_certificate, open_enrolled_phone_verifier,
)
from mobile_enrolled_text import REPLY_ROUTE, TEXT_HEADER, open_enrolled_text_channel
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_native_enrolled_desktop import open_enrolled_desktop_pilot
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE, TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore
from server import LoopbackPortUnavailable, serve
from unix_launcher import _OwnedService


_ROOT = Path(__file__).resolve().parents[2]
_TITLE = "Synthetic existing desktop conversation"


@contextmanager
def _launcher(root, env):
    # Execute the unmodified source entry just as the built launcher does.
    cmd = [sys.executable, "-EB", str(_ROOT / "unix_frozen_entry.py")]
    with Popen(cmd, cwd=root, env=env, stdin=DEVNULL, stdout=PIPE, stderr=PIPE) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.send_signal(signal.SIGINT)
                try:
                    child.communicate(timeout=9)
                except TimeoutExpired:
                    child.kill()
                    child.communicate(timeout=4)
                    raise


def _window_geometry(env, title):
    # One explicitly reserved private display; never click a guessed global
    # screen coordinate or another application's window.
    tree = run(["xwininfo", "-root", "-tree"], env=env, stdout=PIPE,
               stderr=DEVNULL, check=True, timeout=3).stdout
    matches = []
    for line in tree.splitlines():
        match = re.match(rb'\s*(0x[0-9a-f]+)\s+"([^"]+)"', line)
        if not match:
            continue
        if not match[2].decode("utf-8", errors="replace").startswith(title):
            continue
        info = run(["xwininfo", "-id", match[1].decode("ascii")], env=env,
                   stdout=PIPE, stderr=DEVNULL, check=True, timeout=3).stdout
        if b"Map State: IsViewable" in info:
            dimensions = [int(re.search(rb"  " + name + rb":\s*(-?[0-9]+)", info)[1]) for name in
                          (b"Absolute upper-left X", b"Absolute upper-left Y", b"Width", b"Height")]
            matches.append(dimensions)
    check(len(matches) <= 1, "expected exactly one owned private X11 startup dialog")
    return matches[0] if matches else None


def _click(env, x, y):
    x11 = ctypes.CDLL("libX11.so.6")
    xtst = ctypes.CDLL("libXtst.so.6")
    cptr, cint, culong = ctypes.c_void_p, ctypes.c_int, ctypes.c_ulong
    x11.XOpenDisplay.argtypes = (ctypes.c_char_p,)
    x11.XOpenDisplay.restype = cptr
    x11.XCloseDisplay.argtypes = (cptr,)
    x11.XCloseDisplay.restype = cint
    x11.XSync.argtypes = (cptr, cint)
    xtst.XTestFakeMotionEvent.argtypes = (cptr, cint, cint, cint, culong)
    xtst.XTestFakeButtonEvent.argtypes = (cptr, ctypes.c_uint, cint, culong)
    connection = x11.XOpenDisplay(env["DISPLAY"].encode("ascii"))
    check(connection is not None, "cannot reach the reserved X11 display")
    try:
        check(xtst.XTestFakeMotionEvent(connection, 0, x, y, 0)
              and xtst.XTestFakeButtonEvent(connection, 1, 1, 0)
              and xtst.XTestFakeButtonEvent(connection, 1, 0, 0),
              "private X11 did not accept native pointer input")
        x11.XSync(connection, 0)
    finally:
        x11.XCloseDisplay(connection)


def _first_run(root, env):
    db = Path(env["HOME"]) / ".local/share/dottttt/assistant.sqlite"
    check(not db.parent.exists(), "disposable profile is not empty")
    dialog_title = "创建本地工作区"

    def geometry():
        return await_condition(lambda: _window_geometry(env, dialog_title), "native first-run window", 12)

    with _launcher(root, env) as cancelled:
        x, y, width, height = geometry()
        check(not db.parent.exists(), "workspace appeared before the owner's confirmation")
        _click(env, x + 66, y + height - 36)
        out, err = cancelled.communicate(timeout=10)
        check(cancelled.returncode == 0 and not db.parent.exists() and not out and not err,
              "choosing native Cancel should not open a listener or create a workspace")

    with _launcher(root, env) as created:
        x, y, width, height = geometry()
        check(not db.parent.exists(), "second launch silently provisioned the workspace")
        _click(env, x + width - 66, y + height - 36)
        stdout = bytearray()

        def ready():
            if select([created.stdout], [], [], 0)[0]:
                stdout.extend(os.read(created.stdout.fileno(), 4096))
            started = re.search(rb"Local Assistant: http://127\.0\.0\.1:(\d+)/  \[offline\]", stdout)
            if started and b"Local Desktop: ready (x11, Tk " in stdout:
                return int(started[1])

        port = await_condition(ready, "ordinary launcher offline and native desktop readiness", 12)
        check(x11_visible(env, created.pid) and db.stat().st_mode & 0o077 == 0,
              "no real visible default app or profile is not private")
        check(listeners(created.pid, env) == [f"127.0.0.1:{port}"],
              "ordinary launch mounted an unexpected private or public listener")
        state = request(port, "/api/assistant")
        check(state["threads"] == [] and state["model_enabled"] is False, "ordinary initial workspace not offline/empty")
        # Prepare only an empty synthetic conversation via the ordinary
        # app's local route. This is not a mobile message or synthetic DB row.
        original = request(port, "/api/assistant/threads", {"title": _TITLE})
        thread = original["id"]
        created.send_signal(signal.SIGINT)
        _, errors = created.communicate(timeout=9)
        check(created.returncode == 130 and not errors and no_listener(port),
              "ordinary launcher did not cleanly stop its own backend")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as state:
        check(state.execute("PRAGMA integrity_check").fetchone() == ("ok",)
              and state.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'mobile_%'").fetchone() == (0,),
              "ordinary launcher provisioned hidden phone capabilities or an invalid workspace")
    return db, thread


def _paired_listener(stack, root):
    assets, desktop_dir, phone_dir, session_dir = (root / name for name in ("certs", "desktop", "phone", "sessions"))
    for destination in (assets, desktop_dir, phone_dir, session_dir):
        destination.mkdir(mode=0o700)
    fixture_certs(assets)
    listener = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    port = listener.getsockname()[1]
    endpoint = TrustedMobileEndpoint(f"https://{HANDSET_HOST}:{port}")
    desk = DesktopCertificatePin("fixture", "desktop", "workspace", _digest_cert(assets / "desktop.pem"))
    phone = EnrolledPhonePin(desk.deployment, desk.desktop, desk.workspace, "d" * 32, endpoint.origin,
                             _digest_cert(assets / "phone-client.pem"), _digest_cert(assets / "phone-root.pem"))
    phone_tls = tls_server(assets, "phone-server", "phone-root")
    desk_tls = tls_server(assets, "primary", "client")
    check(bind_enrolled_phone_sni(enabled=True, confirmed=True, expected=phone, tls_context=phone_tls)
          and enroll_desktop_certificate(enabled=True, confirmed=True, expected=desk, directory=desktop_dir)
          and enroll_phone_certificate(enabled=True, confirmed=True, expected=phone, directory=phone_dir),
          "private rehearsal was not explicitly provisioned")
    profile = approve_enrolled_phone_listener(enabled=True, confirmed=True, expected=phone, tls_context=phone_tls,
                                               desktop_issuer_sha256=_digest_cert(assets / "client.pem"))
    check(profile is not None, "missing exact provisioned enrollment profile")
    pv = open_enrolled_phone_verifier(enabled=True, directory=phone_dir, listener=profile)
    dv = open_desktop_verifier(enabled=True, directory=desktop_dir, expected=desk, tls_context=desk_tls)
    sessions = MobileSessionStore(session_dir / "pilot.sqlite", desk.workspace)
    opts = dict(enabled=True, endpoint=endpoint, phone_verifier=pv, phone_listener=profile,
                desktop_verifier=dv, sessions=sessions)
    check(open_enrolled_pairing(**opts, confirmed=False) is None, "unprovisioned owner attempted pairing")
    pairing = open_enrolled_pairing(**opts, confirmed=True)
    check(pairing is not None, "could not open independently provisioned enrolled owner")
    stack.callback(pairing.close)
    host = open_enrolled_pairing_listener(
        enabled=True, confirmed=True, listener=listener, pairing=pairing, fixed_port=port,
        trusted_name_binding=(HANDSET_HOST, ("127.0.0.1",)), probe_tls=tls_client(assets, "different"),
        expected_server_leaf_sha256=_digest_cert(assets / "phone-server.pem"),
        expected_server_issuer_sha256=_digest_cert(assets / "server.pem"))
    check(host is not None, "could not mount actual private mTLS rehearsal")
    stack.callback(host.close)
    handset = SimpleNamespace(port=port, origin=endpoint.origin, right=tls_client(assets, "phone-client"))
    return pairing, host, handset, sessions._path


def _enrolled_handshake(root, app, owner, handset, pairing_db):
    controls = app._outbound_ui
    _click_widget(root, app.mobile_button)
    dialog = controls._pairing_view
    check(dialog is not None and dialog.title() == "手机与设备" and dialog.winfo_viewable()
          and dialog._state.get() == "尚未配对" and owner.phone() is None,
          "ordinary Phone & Devices button did not open provisioned enrolled pairing")

    def device_count():
        with closing(sqlite3.connect(pairing_db.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            return db.execute("SELECT count(*) FROM mobile_device").fetchone()[0]

    def claim():
        _click_widget(root, dialog._make_invite)
        invite = dialog._invite.get()
        check(len(invite) == 43 and dialog._invite_frame.winfo_viewable(), "no actual one-time invite displayed")
        receipt = decode_complete(fresh_request(handset, CLAIM_ROUTE, {"invite": invite}))
        check(receipt is not None and receipt[0] == 200, "genuine local enrolled claim failed")
        body = receipt[1]
        _pump(root, lambda: dialog._comparison is not None)
        check(dialog._desktop_code.get().endswith(body["code"]) and dialog._invite.get() == "",
              "desktop did not display the exact user comparison")
        return body

    def enter(code):
        dialog._code_entry.delete(0, "end")
        dialog._code_entry.insert(0, code)
        _click_widget(root, dialog._approve)

    declined = claim()
    enter(f"{(int(declined['code']) + 1) % 1000000:06d}")
    check("号码不匹配" in dialog._notice.get() and device_count() == 0,
          "native comparison accepted a mismatched code")
    _click_widget(root, dialog._decline)
    check(dialog._state.get() == "尚未配对" and "已拒绝" in dialog._notice.get(),
          "native decline did not retire that exact comparison")
    check(fresh_request(handset, REDEEM_ROUTE, {"claim": declined["claim"]}) == b"",
          "declined pairing yielded a provisional session")

    body = claim()
    enter(body["code"])
    check("请回到手机确认" in dialog._state.get() and not dialog._device.winfo_manager()
          and not dialog._comparison_frame.winfo_manager() and not dialog._make_invite.instate(["!disabled"])
          and device_count() == 0, "native code approval was misreported as a completed pair")
    pending = decode_complete(fresh_request(handset, REDEEM_ROUTE, {"claim": body["claim"]}))
    attempt = body["attempt"]
    check(pending is not None and pending[:2] == (200, {"state": "provisional", "attempt": attempt})
          and owner.phone() is None, "paired before explicit handset confirmation")
    root.update()
    check("尚未完成配对" in dialog._state.get() and not dialog._device.winfo_manager()
          and device_count() == 0, "provisional receipt was shown as completed pairing")
    cookie = re.fullmatch(ENROLLED_COOKIE.encode("ascii")
                          + rb"=([A-Za-z0-9_-]{43}); Path=/; Secure; HttpOnly; SameSite=Strict",
                          pending[2].get(b"set-cookie", b""))
    check(cookie is not None, "no exact provisional enrolled cookie")
    secret = cookie[1].decode("ascii")
    answer = decode_complete(fresh_request(handset, CONFIRM_ROUTE, {"attempt": attempt}, cookie=secret))
    check(answer is not None and answer[:2] == (200, {"state": "paired", "attempt": attempt})
          and device_count() == 1, "explicit handset confirmation did not commit")
    _pump(root, lambda: dialog._device.winfo_viewable())
    check(owner.phone() is not None and dialog._paired_phone.get() == owner.phone().label
          and "设备已配对" in dialog._state.get() and controls._grant is None,
          "desktop did not recognize the exact durable device or auto-shared a conversation")
    with closing(sqlite3.connect(pairing_db, isolation_level=None, timeout=0)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        _pump(root, lambda: not dialog._device.winfo_viewable())
        check("暂时无法核对" in dialog._state.get() and dialog._paired_phone.get() == "",
              "database busy retained falsely verified paired UI")
        writer.rollback()
    _pump(root, lambda: dialog._device.winfo_viewable())
    _click_widget(root, dialog._leave)
    check(dialog._closed and owner.phone() is not None and controls._grant is None,
          "closing managed device view changed the pairing or sharing")
    return secret


def _click_widget(root, widget):
    root.update()
    check(widget.winfo_viewable() and widget.instate(["!disabled"]), "target product control is not usable")
    _click(os.environ, widget.winfo_rootx() + widget.winfo_width() // 2,
           widget.winfo_rooty() + widget.winfo_height() // 2)
    root.update()


def _native_choice(root, button, answer):
    # Standard X11 Tk messagebox; schedule the actual native button rather
    # than replacing the messagebox, callback, owner, or selected scope.
    widget_path = ".__tk__messagebox"
    acted = []
    deadline = monotonic() + 4
    scheduled = None

    def choose():
        nonlocal scheduled
        scheduled = None
        exists = root.tk.getboolean(root.tk.call("winfo", "exists", widget_path))
        if exists and root.tk.getboolean(root.tk.call("winfo", "viewable", widget_path)):
            root.tk.call(widget_path + "." + answer, "invoke")
            acted.append(answer)
        elif monotonic() < deadline:
            scheduled = root.after(15, choose)
        elif exists:
            # Do not strand a modal on an unexpected display/layout.
            root.tk.eval(root.tk.call("wm", "protocol", widget_path, "WM_DELETE_WINDOW"))

    scheduled = root.after(15, choose)
    try:
        _click_widget(root, button)
    finally:
        if scheduled is not None:
            root.after_cancel(scheduled)
    check(acted == [answer], "did not drive the stock native modal button")


def _pump(root, ready):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        root.update()
        if ready():
            return
        sleep(.015)
    raise AssertionError("existing native pilot controls did not reach the next state")


def _pilot(work, db, thread):
    import tkinter as tk

    with ExitStack() as stack:
        service = _OwnedService(db, 0, serve, LoopbackPortUnavailable)
        service.worker.start()
        stack.callback(service.close)
        check(service.available.wait(8) and service.server is not None and not service.finished.is_set()
              and service.server.assistant.model is None, "exact owned native service not available")
        pairing, host, handset, pairing_db = _paired_listener(stack, work)
        server = service.server
        owner = open_enrolled_conversation_owner(enabled=True, confirmed=True, listener=host,
                                                  assistant=server.assistant.store, workbench=server.workbench)
        check(owner is not None, "same daemon did not supply exact native owner objects")
        stack.callback(owner.close)

        # Idle connection detector only: no provider process, no model
        # server, no egress or synthetic inference. Socket never read/written.
        detector = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        detector.bind(("127.0.0.1", 0))
        detector.listen(1)
        channel = open_enrolled_text_channel(enabled=True, confirmed=True, owner=owner,
                    local_model=LoopbackMobileTextProvider("unused-fixture", detector.getsockname()[1], enabled=True))
        check(channel is not None, "could not mount the exact protected local text channel")
        stack.callback(channel.close)
        root = tk.Tk()
        app = None
        try:
            app = open_enrolled_desktop_pilot(enabled=True, root=root, service=service, owner=owner,
                                              send_channel=channel, pairing_listener=host)
            controls = app._outbound_ui
            _pump(root, lambda: len(app.thread_rows) == 1 and not app.active)
            check(row_id(app.thread_rows[0]) == thread, "same unopened original workspace was not restored")
            app.threads.selection_set(0)
            app.threads.event_generate("<<ListboxSelect>>")
            _pump(root, lambda: app.chat_id == thread and not app.active)
            _click_widget(root, controls._share_button)
            check(controls._review is None and "没有共享" in app.status.get(),
                  "ordinary app share button bypassed physical pairing")

            cookie = _enrolled_handshake(root, app, owner, handset, pairing_db)

            def boot():
                return fresh_request(handset, ENROLLED_BOOTSTRAP_ROUTE, {}, cookie=cookie,
                                     header=(ENROLLED_BOOTSTRAP_HEADER, "v1"))

            def permission():
                # Empty readiness observation only; never contacts SEND.
                return fresh_request(handset, REPLY_ROUTE, {}, cookie=cookie, header=(TEXT_HEADER, "v1"))

            check(boot() == permission() == b"", "enrolled pairing itself opened a scope or SEND")
            _click_widget(root, controls._share_button)
            review = controls._review
            check(review is not None and review._thread_title.cget("text") == "当前会话：" + _TITLE,
                  "visible native review not bound to original workspace thread")
            _click_widget(root, review._approve)
            grant = controls._grant
            status = decode_complete(boot())
            check(grant is not None and status is not None and status[:2] ==
                  (200, {"state": "scope_ready", "thread_id": thread, "expires_at": grant.expires})
                  and permission() == b"", "native review did not grant only exact metadata")
            panel = controls._send
            _native_choice(root, panel._allow, "no")
            check(channel.snapshot(grant) == "off" and permission() == b"", "native decline accidentally granted SEND")
            _native_choice(root, panel._allow, "yes")
            granted = decode_complete(permission())
            check(granted is not None and granted[0] == 200 and granted[1]["state"] == "send_ready"
                  and set(granted[1]) == {"state", "expires_at", "grant"} and channel.snapshot(grant) == "available"
                  and "不代表手机已发送" in panel._status.get(), "native SEND permit not proved by wire readiness")
            _click_widget(root, panel._revoke)
            check(channel.snapshot(grant) == "off" and permission() == b"" and boot() != b"",
                  "withdrawal removed wrong scope or left SEND exposed")
            _click_widget(root, controls._revoke_button)
            check(boot() == permission() == b"" and owner.phone() is not None,
                  "withdrawal removed wrong enrollment or left permission exposed")
            check(channel._worker is None and channel._accepted == 0 and not select([detector], [], [], 0)[0]
                  and server.assistant.store.history(thread) == [], "readiness drove inference or wrote user history")
        finally:
            try:
                if app is not None:
                    app.close_outbound_controls()
            finally:
                if root._tclCommands is not None:
                    for timer in root.tk.splitlist(root.tk.call("after", "info")):
                        root.tk.call("after", "cancel", timer)
                    root.destroy()
                if app is not None:
                    app.release_native_view()
        check(host.close() is True, "explicit rehearsal close did not retire device")
    with closing(sqlite3.connect(pairing_db.as_uri() + "?mode=ro", uri=True)) as observe:
        check(all(observe.execute(f"SELECT count(*) FROM main.{name}").fetchone() == (0,)
             for name in ("mobile_device", "mobile_enrolled_chat_scope", "mobile_enrolled_text_permission")),
              "grants survived explicit rehearsal stop")


@contextmanager
def _private_profile_environment(env):
    # Use the disposable HOME and cache directories for the in-process GUI
    # as well as the independent ordinary launcher child.
    keys = ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "FONTCONFIG_FILE", "FONTCONFIG_PATH")
    previous = {key: os.environ.get(key) for key in keys}
    try:
        for key in keys:
            if key in env:
                os.environ[key] = env[key]
            else:
                os.environ.pop(key, None)
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def verify():
    # Product remains untouched: there is no profile/path argument or
    # environment toggle to turn this assembly into an ordinary launcher.
    check(sys.platform == "linux" and _isolated(), "isolated Linux loopback network required")
    with TemporaryDirectory(prefix="dot-native-enrolled-rehearsal-") as tmp:
        root = Path(tmp).resolve(strict=True)
        env = display(isolated_environment(root))
        db, thread = _first_run(root, env)
        with _private_profile_environment(env):
            _pilot(root, db, thread)
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as profile:
            check(profile.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                  and profile.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'mobile_%'").fetchone() == (0,),
                  "paired pilot mixed mobile state into the ordinary workspace")
    return {"source_first_run_cancel_no_data": True, "source_first_run_approved": True,
            "same_workspace_reopened": True, "existing_native_share_and_send_controls": True,
            "enrolled_mtls_with_explicit_pair_confirmation": True, "enrolled_pairing_via_provisioned_native_devices": True, "ordinary_install_enables_pairing": False,
            "native_send_allow_and_revoke": True, "mobile_messages_sent": 0, "model_calls": 0,
            "credentials_installed": False, "production_entry_changed": False}


if __name__ == "__main__":
    if sys.argv[1:] != ["--private-synthetic-rehearsal"]:
        raise SystemExit("refused: explicit private synthetic rehearsal is required")
    if sys.platform != "linux" or not _isolated():
        raise SystemExit("refused: a fresh isolated Linux loopback network is required")
    print(json.dumps(verify(), sort_keys=True), flush=True)
