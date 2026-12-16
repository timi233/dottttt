"""Independent native owner approval across the inherited POSIX stage channel.

Run with the same root/PYTHONPATH/Chromium and sealed unshare namespace as
run_standalone_coordinator_acceptance.py, plus a disposable X11 display bound
only inside that namespace. This uses visible real Tk product widgets driven
through their own commands. It uses no user desktop, public or LAN listener,
accounts, trusted OS certificate changes, downloaded binaries or real models.

A native desktop subprocess inherits one project-created private endpoint from
its coordinator/supervisor process. The test controller invokes stock widgets;
it neither copies an approved generation into another owner control nor alters
wire requests for the positive case. Browser uses stock pairing and genuine
same-origin bootstrap. No per-operation permission is granted in this test.
"""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPConnection
import json
from multiprocessing import Pipe
from multiprocessing.connection import Connection
import os
from pathlib import Path
import re
from shutil import which
import socket
import ssl
from subprocess import DEVNULL, Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

from assistant_store import AssistantStore
from evidence.mobile import run_standalone_coordinator_acceptance as common
from evidence.mobile.test_outbound_owner_process_ipc import _isolated, _model
from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate
from mobile_coordinator_phone import open_coordinator_phone_adapter
from mobile_coordinator_service import open_loopback_coordinator
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER
from mobile_local_stage_ipc import adopt_local_desktop_stage, open_local_stage_channel
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import DesktopOutboundLaunch, select_local_outbound_workspace
from mobile_pairing_owner import OwnerMobilePairing
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import MobileSessionStore
from windows_launcher import AssistantAPI, Backend, InstalledWindow, _clear_owned_timers

ensure = common.ensure


@contextmanager
def spawn(role, args, stage_endpoint=None):
    parent, handoff = Pipe()
    with closing(parent), closing(handoff):
        stage_fds = () if stage_endpoint is None else (stage_endpoint.fileno(),)
        proc = Popen(["/usr/bin/python3", "-B", __file__, "--owned-child", role, str(handoff.fileno()),
                      *(str(fd) for fd in stage_fds)], close_fds=True,
                     pass_fds=(handoff.fileno(), *stage_fds), stdin=DEVNULL, stdout=DEVNULL)
        handoff.close()
        if stage_endpoint is not None:
            # No duplicate live copy in the supervisor can mask desktop EOF.
            stage_endpoint.close()
        try:
            common._send(parent, {"phase": "start", "args": args})
            hello = common.receive(parent, "ready")
            ensure(proc.pid == hello["pid"] != os.getpid(), "expected a distinct child process")
            yield Child(proc, parent, hello["data"])
        finally:
            if proc.poll() is None:
                try:
                    common._send(parent, {"phase": "command", "action": "stop"})
                    common.receive(parent, "stopped", timeout=5)
                finally:
                    try:
                        proc.wait(timeout=3)
                    except TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
                        raise AssertionError("owned component needed forced termination") from None


class Child(common.OwnerControl):
    def step(self, action, data=None):
        common._send(self.pipe, {"phase": "command", "action": action, "data": data})
        ensure(self.pipe.poll(9), "owned component did not respond")
        result = json.loads(self.pipe.recv_bytes(common.LIMIT))
        if result.get("phase") != "done":
            raise AssertionError(f"owner-control action {action} failed ({result.get('kind', 'unconfirmed')})")
        return result["data"]


def _poll_status(assets, port, scope):
    """A bounded defensive denial probe for another/missing/retired generation."""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_verify_locations(cafile=assets / "server.pem")
    tls.load_cert_chain(assets / "desktop.pem", assets / "desktop.key")
    host = f"{common.HOST}:{port}"
    with socket.create_connection(("127.0.0.1", port), timeout=2) as raw:
        with tls.wrap_socket(raw, server_hostname=common.HOST) as channel:
            with closing(HTTPConnection(common.HOST, port, timeout=2)) as client:
                client.auto_open = False
                client.sock = channel
                body = json.dumps({"scope": scope}, separators=(",", ":")).encode()
                client.request("POST", "/v1/desktop/poll", body, {"Host": host, "Content-Type": "application/json",
                               "Accept": "application/json", "Connection": "close"})
                with closing(client.getresponse()) as response:
                    response.read(4096)
                    return response.status


@contextmanager
def supervisor(assets, directory, thread, db, model_port):
    assets, directory = Path(assets), Path(directory)
    registry = directory / "registry"
    registry.mkdir(mode=0o700)
    cert = DesktopCertificatePin(common.DEPLOYMENT, common.DESKTOP, common.WORKSPACE,
                                 sha256(_der(assets / "desktop.pem")).hexdigest())
    ensure(enroll_desktop_certificate(enabled=True, confirmed=True, directory=registry, expected=cert),
           "native operator did not enroll the exact disposable certificate")
    with ExitStack() as stack:
        service = stack.enter_context(open_loopback_coordinator(enabled=True, confirmed=True, desktop_pin=cert,
                    enrollment_directory=registry, server_name=common.HOST, certfile=assets / "primary.pem",
                    keyfile=assets / "primary.key", client_ca_pem=(assets / "client.pem").read_text(), port=0))
        sessions = MobileSessionStore(directory / "sessions.sqlite", common.WORKSPACE)
        pairing = OwnerMobilePairing(sessions, private_transport_ready=lambda: service.phone_origin is not None)
        ensure(service.open_phone(confirmed=True, certfile=assets / "fixture.pem", keyfile=assets / "fixture.key",
                 make_adapters=lambda endpoint, resolve: open_coordinator_phone_adapter(enabled=True,
                        endpoint=endpoint, sessions=sessions, resolve=resolve)), "stock phone entry not mounted")
        desktop = stage = scope = None
        committed = []  # Observation only; no raw generation copied to another authority.

        def derive(full_scope):
            committed.append(full_scope["generation"])
            return lambda _op, _text: False   # No individual operation authority in this acceptance.

        def control(action, data):
            nonlocal desktop, stage, scope
            if action == "invite":
                return pairing.new_invitation(confirmed=data is True).secret
            if action == "comparison":
                return pairing.snapshot().comparison.code
            if action == "confirm_pair":
                return pairing.approve(pairing.snapshot().comparison, data)
            if action == "open_review":
                ensure(data is True and desktop is None, "attempted implicit or duplicate desktop review")
                device, = pairing.snapshot().phones
                scope = dict(deployment=common.DEPLOYMENT, desktop=common.DESKTOP, workspace=common.WORKSPACE,
                             device=device.device_id, session=uuid4().hex, thread_id=thread)
                # Same kernel/boot clock only; each side stays independently bounded.
                expires = monotonic() + 80
                stage = service.stage_scope(scope, expires=expires, derive_authorize=derive, confirmed=True)
                ensure(stage is not None and not committed, "scope stage was not inert")
                control_end, desktop_end = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
                stack.enter_context(control_end)
                with closing(desktop_end):
                    desktop = stack.enter_context(spawn("desktop", [str(assets), thread, db, service.port,
                                                           model_port, scope, expires], stage_endpoint=desktop_end))
                ensure(desktop.proc.pid != os.getpid() and not committed, "native dialog implicitly activated the stage")
                return desktop.ready["shown"]
            if action == "click":
                ensure(data in ("approve", "decline"), "unknown local owner UI decision")
                return desktop.step("click", data)
            if action == "poll_negative":
                ensure(data in ("missing", "new", "old"), "unknown defensive variant")
                entry = scope.copy()
                if data == "new":
                    entry["generation"] = uuid4().hex
                elif data == "old":
                    ensure(len(committed) == 1 and desktop.proc.poll() is not None,
                           "retired-generation probe requires observed process exit")
                    entry["generation"] = committed[0]
                return _poll_status(assets, service.port, entry)
            if action == "activation_count":
                return len(committed)
            if action == "desktop_eof":
                ensure(data is True and desktop.proc.poll() is None, "expected live owned test desktop")
                # Simulated power/process loss of our own child, without giving
                # its closer a chance to send an explicit cancel frame.
                desktop.proc.kill()
                desktop.proc.wait(timeout=3)
                return True
            raise AssertionError("unexpected supervisor test action")

        yield {"origin": service.phone_origin}, control


def _pump(root, predicate, seconds=4):
    until = monotonic() + seconds
    while monotonic() < until:
        root.update()
        value = predicate()
        if value:
            return value
        sleep(.011)
    raise AssertionError("native window did not reach the expected real widget state")


def _control_button(root, caption):
    pending = [root]
    while pending:
        node = pending.pop()
        if (node.winfo_ismapped() and node.winfo_class() in ("TButton", "Button")
                and node.cget("text") == caption):
            return node
        pending.extend(node.winfo_children())
    return None


@contextmanager
def desktop_ui(assets, thread, db, port, model_port, expected, expires, *, stage_fd):
    import tkinter as tk
    assets, db = Path(assets), Path(db)
    coordinator = f"{common.ORIGIN}:{port}"
    control = adopt_local_desktop_stage(enabled=True, confirmed=True, inherited_fd=stage_fd,
                                         scope=expected, coordinator=coordinator, expires=expires)
    ensure(control is not None, "desktop did not adopt the project-owned inherited anonymous channel")
    with ExitStack() as stack:
        stack.callback(control.cancel)
        peer = DesktopOutboundPeer(**{key: expected[key] for key in ("deployment", "desktop", "device", "session")})
        der = _der(assets / "primary.pem")
        pin = OutboundIdentityPin(peer, expected["workspace"], common.ORIGIN, sha256(der).hexdigest(), port=port)
        channel = AuthenticatedChannel(replace(peer), expected["workspace"], common.ORIGIN, monotonic() + 100, der, port=port)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        stack.callback(identity.revoke)
        transport = open_loopback_desktop_https(enabled=True, identity=identity, channel=channel, port=port,
                         ca_pem=(assets / "server.pem").read_text(), certfile=str(assets / "desktop.pem"),
                         keyfile=str(assets / "desktop.key"), verify_delivery=lambda *_: False)
        launch = DesktopOutboundLaunch(expected["workspace"], identity.peer, transport.endpoint, transport,
                                       common.MODEL, model_port, staged_scope=control)
        launch = select_local_outbound_workspace(enabled=True, launch=launch, db=db,
                                                 thread_id=thread, confirmed_thread_id=thread)
        backend = stack.enter_context(closing(Backend(db, 0, desktop_outbound=launch)))
        app_port = backend.start()
        root = tk.Tk()
        stack.callback(root.destroy)
        stack.callback(_clear_owned_timers, root)
        ensure(root.tk.call("tk", "windowingsystem") == "x11", "disposable X11 Tk display required")
        root.geometry("1024x720")
        view = InstalledWindow(root, AssistantAPI(app_port), desktop_outbound_owner=backend.desktop_outbound_owner)
        stack.callback(view._release_native_view)
        stack.callback(view.close_outbound_controls)
        _pump(root, lambda: any(row["id"] == thread for row in view.thread_rows))
        view.activate(thread)
        _pump(root, lambda: view.chat_id == thread and view.mobile_button.winfo_ismapped())
        view.mobile_button.invoke()
        _pump(root, lambda: _control_button(root, "允许本次续聊"))
        _pump(root, lambda: _control_button(root, "不允许"))

        def action(command, value):
            if command != "click":
                raise AssertionError("native proof only permits explicit visible UI choice")
            label = "允许本次续聊" if value == "approve" else "不允许"
            _pump(root, lambda: _control_button(root, label)).invoke()
            root.update()
            if value == "approve":
                _pump(root, lambda: _control_button(root, "撤销续聊"))
                return "approved"
            _pump(root, lambda: _control_button(root, "允许本次续聊") is None)
            return "declined"

        yield {"shown": True}, action


def run_child(role, channel, stage_fd=None):
    with closing(channel):
        ensure(_isolated() and re.fullmatch(r"127\.0\.0\.1:[0-9]+", os.environ.get("DISPLAY", "")),
               "native child requires sealed loopback namespace and private X11")
        try:
            data = common.receive(channel, "start")["args"]
            app = supervisor(*data) if role == "supervisor" else desktop_ui(*data, stage_fd=stage_fd)
            with app as (ready, control):
                common._send(channel, {"phase": "ready", "pid": os.getpid(), "data": ready})
                while channel.poll(22):
                    event = common.receive(channel, "command", timeout=0)
                    if event["action"] == "stop":
                        break
                    result = control(event["action"], event.get("data"))
                    common._send(channel, {"phase": "done", "data": result})
            common._send(channel, {"phase": "stopped"})
        except Exception as problem:
            kind = type(problem).__name__
            if kind not in ("TypeError", "ValueError", "AttributeError", "AssertionError", "OSError"):
                kind = "component_error"
            common._send(channel, {"phase": "failed", "kind": kind})


def browser_case(page, owner, thread, decision):
    from playwright.sync_api import Error as BrowserError, expect
    origin = owner.ready["origin"]
    ensure(re.fullmatch(r"https://127\.0\.0\.1:[0-9]+", origin), "stock browser endpoint not literal loopback")
    page.set_default_timeout(5500)
    page.goto(origin + common.PAIR_PAGE, wait_until="domcontentloaded")
    invitation = owner.step("invite", True)
    try:
        page.locator("#invite").fill(invitation)
        with page.expect_response(origin + CLAIM_ROUTE) as claim:
            page.locator("#claim-action").tap()
        ensure(claim.value.status == 200, "stock browser pair claim failed")
        page.wait_for_function("/^\\d{6}$/.test(document.querySelector('#comparison-code').textContent)")
        code = page.locator("#comparison-code").text_content()
    except BrowserError:
        raise AssertionError("stock browser did not expose the comparison safely") from None
    finally:
        invitation = None
    ensure(owner.step("comparison") == code and owner.step("confirm_pair", code), "native pairing confirm failed")
    code = None
    with page.expect_response(origin + REDEEM_ROUTE) as redeem:
        page.locator("#redeem-action").tap()
    ensure(redeem.value.status == 200, "stock browser pair did not redeem")
    page.wait_for_url(origin + common.CHAT_PAGE)

    def post(route, payload, header, token):
        return page.evaluate("""async ([route, body, header, token]) => {
            const r = await fetch(route, {method:'POST', mode:'same-origin', credentials:'same-origin',
                headers:{'Content-Type':'application/json',[header]:token},body:JSON.stringify(body)});
            return [r.status, await r.json()];
        }""", [route, payload, header, token])

    def boot():
        return post(BOOTSTRAP_ROUTE, {}, BOOTSTRAP_HEADER, "v1")

    expect(page.locator("[data-el=draft]")).to_be_disabled()
    ensure(owner.step("open_review", True), "actual native review was not visible")
    ensure(boot()[0] == 403, "scope ready before owner confirmed the genuine native window")
    ensure(owner.step("poll_negative", "missing") == 403 and owner.step("poll_negative", "new") == 403,
           "mTLS with absent or unexpected generation activated phone scope")
    ensure(owner.step("activation_count") == 0 and boot()[0] == 403, "a wire generation was learned")

    answer = owner.step("click", decision)
    if decision == "decline":
        ensure(answer == "declined" and owner.step("activation_count") == 0 and boot()[0] == 403,
               "the stock native decline activated a browser scope")
        ensure(owner.step("poll_negative", "new") == 403 and boot()[0] == 403,
               "a poll resurrected a declined stage")
        return
    ensure(answer == "approved", "explicit native control did not transition to revoke option")
    until = monotonic() + 5
    while monotonic() < until:
        status, result = boot()
        if status == 200:
            break
        page.wait_for_timeout(40)
    ensure(status == 200 and result["thread_id"] == thread and owner.step("activation_count") == 1,
           "primary browser scope not activated once by observed native click + inherited channel")
    ensure(owner.step("poll_negative", "new") == 403 and boot()[0] == 200,
           "wrong active generation was accepted or disturbed the legitimately active scope")
    # A scope is not an operation grant. The already-paired browser has the
    # actual CSRF token but no independent human turn approval on either side.
    send = {"thread_id": thread, "operation_id": str(uuid4()), "prompt": common.PROMPT}
    ensure(post(SEND_ROUTE, send, BROWSER_CSRF_HEADER, result["send_csrf"])[0] == 403,
           "scope authorization was incorrectly used as per-operation permission")
    ensure(owner.step("desktop_eof", True), "native child did not exit")
    until = monotonic() + 4
    while boot()[0] != 403 and monotonic() < until:
        page.wait_for_timeout(30)
    ensure(boot()[0] == 403 and owner.step("poll_negative", "old") == 403 and boot()[0] == 403,
           "EOF retained the browser scope or allowed the retired exact generation to reactivate")
    ensure(owner.step("activation_count") == 1, "retired generation recreated activation")


def run():
    from evidence.mobile.test_mobile_browser_origin_contract import _make_tls_assets
    from playwright.sync_api import sync_playwright
    ensure(_isolated() and re.fullmatch(r"127\.0\.0\.1:[0-9]+", os.environ.get("DISPLAY", "")),
           "use sealed loopback-only Linux and a disposable local X11 display")
    chrome = os.environ.get("CHROME") or which("chromium")
    ensure(chrome and Path(chrome).is_absolute() and os.access(chrome, os.X_OK), "preinstalled browser required")
    with TemporaryDirectory(prefix="dot-cross-process-stage-test-") as root:
        base = Path(root)
        assets = base / "tls"
        assets.mkdir(mode=0o700)
        _certificates(assets)
        _, _, spki = _make_tls_assets(assets)
        for path in assets.glob("*.key"):
            path.chmod(0o600)
        browser_home = base / "browser-home"
        browser_home.mkdir(mode=0o700)
        with ExitStack() as resources:
            port, _, release, captures = resources.enter_context(_model())
            resources.callback(release.set)
            pw = resources.enter_context(sync_playwright())
            browser = resources.enter_context(closing(pw.chromium.launch(executable_path=chrome,
                env={"HOME": str(browser_home), "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin",
                     "XDG_CACHE_HOME": str(browser_home)},
                args=["--disable-background-networking", "--disable-quic", "--proxy-server=direct://",
                      f"--ignore-certificate-errors-spki-list={spki}"])))
            for decision in ("decline", "approve"):
                case = base / decision
                case.mkdir(mode=0o700)
                app = case / "app"
                app.mkdir(mode=0o700)
                db = app / "app.sqlite"
                with closing(AssistantStore(db)) as store:
                    thread = store.new_thread("原有合成会话")["id"]
                    other = store.new_thread("不共享的合成会话")["id"]
                    for role, text in common.HISTORY:
                        store.append(thread, role, text)
                    store.append(other, "user", common.OTHER)
                db.chmod(0o600)
                with spawn("supervisor", [str(assets), str(case), thread, str(db), port]) as owner:
                    with closing(browser.new_context(viewport={"width": 390, "height": 844},
                                  is_mobile=True, has_touch=True, service_workers="block")) as context:
                        browser_case(context.new_page(), owner, thread, decision)
                common._tree_state(db, thread, other, None, False)
                ensure(not captures(), "unexpected model call despite no per-operation permission")
    print(json.dumps(dict(distinct_desktop_and_coordinator_processes=True, real_tk_operator_approve_decline=True,
                          stock_pairing_and_bootstrap=True, preapproval_poll_denied=True,
                          wrong_generation_denied=True, replay_after_child_eof_denied=True,
                          no_per_operation_permission_refused=True, model_calls=0, saved_new_turns=0,
                          physical_device_verified=False, stock_composer_turn_verified=False,
                          release_approved=False), sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) in (4, 5) and sys.argv[1] == "--owned-child":
        run_child(sys.argv[2], Connection(int(sys.argv[3])), int(sys.argv[4]) if len(sys.argv) == 5 else None)
    else:
        run()
