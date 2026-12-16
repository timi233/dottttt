"""Separate-process native operation proof; authorized synthetic records only.

Run in the same disposable network namespace and private X11 display as
run_native_stage_process_acceptance.py. A stock Chromium composer creates the
request. The actual Tk desktop and coordinator run in different processes, and
the product's own two private inherited channels carry authorization. A local
synthetic terminal exercises the exact production per-operation review function.
No user device, external endpoint, real account, model weights, or release.
"""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from multiprocessing import Pipe
from multiprocessing.connection import Connection
import os
from pathlib import Path
from select import select
import re
from shutil import which
import signal
import sqlite3
from subprocess import DEVNULL, Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread, enumerate as threads
from unittest.mock import patch
from time import monotonic
from uuid import uuid4

from assistant_store import AssistantStore
from evidence.mobile import run_standalone_coordinator_acceptance as common
from evidence.mobile.test_outbound_owner_process_ipc import _isolated, _answer
from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate
from mobile_coordinator_phone import open_coordinator_phone_adapter
from mobile_coordinator_service import open_loopback_coordinator
from mobile_coordinator_operator import _anchor_pairing_wal
from mobile_coordinator_proposals import open_quarantined_operations
from mobile_native_operation_authority import open_native_operation_authority
from mobile_coordinator_inherited_review import open_inherited_operation_review
from mobile_local_operation_ipc import adopt_local_operation_control, open_local_operation_channel
from evidence.mobile.run_native_stage_process_acceptance import _control_button, _pump
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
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


class FixtureTerminal:
    def __init__(self, choice):
        self.choice, self.lines = choice, []

    def usable(self):
        return True

    def write(self, line):
        self.lines.append(line)

    def read(self):
        ensure(any(common.PROMPT in line for line in self.lines), "actual operator review did not show the full draft")
        ensure(any(line.startswith("请求编号：") for line in self.lines), "local review missed the exact operation label")
        return self.choice


@contextmanager
def spawn(role, args, endpoints=()):
    parent, handoff = Pipe()
    with closing(parent), closing(handoff):
        handle = None
        stage_fds = tuple(endpoint.fileno() for endpoint in endpoints)
        proc = Popen(["/usr/bin/python3", "-B", __file__, "--owned-child", role, str(handoff.fileno()),
                      *(str(fd) for fd in stage_fds)], close_fds=True,
                     pass_fds=(handoff.fileno(), *stage_fds), stdin=DEVNULL, stdout=DEVNULL)
        handoff.close()
        for endpoint in endpoints:
            # Neither duplicate remains to absorb peer EOF.
            endpoint.close()
        try:
            common._send(parent, {"phase": "start", "args": args})
            hello = common.receive(parent, "ready")
            ensure(proc.pid == hello["pid"] != os.getpid(), "expected a distinct child process")
            handle = Child(proc, parent, hello["data"])
            yield handle
        finally:
            if proc.poll() is None:
                try:
                    proc.send_signal(signal.SIGCONT)
                    common._send(parent, {"phase": "command", "action": "stop"})
                    common.receive(parent, "stopped", timeout=5)
                finally:
                    try:
                        proc.wait(timeout=3)
                    except TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
                        raise AssertionError("owned component needed forced termination") from None
            expected = -signal.SIGKILL if handle is not None and handle.intentional_eof else 0
            ensure(proc.returncode == expected, "owned test process had an unplanned exit")


class Child(common.OwnerControl):
    intentional_eof = False

    def step(self, action, data=None):
        common._send(self.pipe, {"phase": "command", "action": action, "data": data})
        ensure(self.pipe.poll(9), "owned component did not respond")
        result = json.loads(self.pipe.recv_bytes(common.LIMIT))
        if result.get("phase") != "done":
            raise AssertionError(f"owner-control action {action} failed ({result.get('kind', 'unconfirmed')})")
        return result["data"]


@contextmanager
def supervisor(assets, directory, thread, db, model_port, case):
    assets, directory = Path(assets), Path(directory)
    registry = directory / "registry"
    registry.mkdir(mode=0o700)
    cert = DesktopCertificatePin(common.DEPLOYMENT, common.DESKTOP, common.WORKSPACE,
                                 sha256(_der(assets / "desktop.pem")).hexdigest())
    ensure(enroll_desktop_certificate(enabled=True, confirmed=True, directory=registry, expected=cert),
           "native operator did not enroll the exact disposable certificate")
    with ExitStack() as stack:
        pairing_path = directory / "sessions.sqlite"
        sessions = MobileSessionStore(pairing_path, common.WORKSPACE)
        # Same private-only profile as the actual operator: a stable idle WAL
        # anchor keeps ordinary session updates from tripping zero-wait reads.
        stack.enter_context(closing(_anchor_pairing_wal(pairing_path)))
        stack.callback(sessions.revoke_all)
        service = stack.enter_context(open_loopback_coordinator(enabled=True, confirmed=True, desktop_pin=cert,
                    enrollment_directory=registry, server_name=common.HOST, certfile=assets / "primary.pem",
                    keyfile=assets / "primary.key", client_ca_pem=(assets / "client.pem").read_text(), port=0))
        pairing = OwnerMobilePairing(sessions, private_transport_ready=lambda: service.phone_origin is not None)
        authority = open_native_operation_authority(enabled=True)
        gates = []

        def make_phone(endpoint, resolve):
            gate = open_quarantined_operations(enabled=True, resolve=resolve, operator=authority)
            gates.append(gate)
            return open_coordinator_phone_adapter(enabled=True, endpoint=endpoint, sessions=sessions,
                                                   resolve=gate.resolve)

        ensure(service.open_phone(confirmed=True, certfile=assets / "fixture.pem", keyfile=assets / "fixture.key",
                 make_adapters=make_phone), "stock phone entry not mounted")
        gate, = gates
        desktop = reviewer = operation_parent = None
        fault_counts = {"auth_offers": 0, "mailbox_admissions_attempted": 0}
        if case in {"lost_install_ack", "install_ack_unobserved"}:
            import mobile_local_operation_ipc as ipc
            from mobile_coordinator_mailbox import _Mailbox
            send_frame, mailbox_submit = ipc._send, _Mailbox.submit

            def observe_actual_frame(sock, frame):
                if operation_parent is not None and sock is operation_parent._sock and frame[:4] == ipc._OFFER:
                    fault_counts["auth_offers"] += 1
                return send_frame(sock, frame)

            def observe_actual_admission(mailbox, *args):
                if mailbox is service._box:
                    fault_counts["mailbox_admissions_attempted"] += 1
                return mailbox_submit(mailbox, *args)

            stack.enter_context(patch.object(ipc, "_send", observe_actual_frame))
            stack.enter_context(patch.object(_Mailbox, "submit", observe_actual_admission))
            if case == "install_ack_unobserved":
                read_frame = ipc._packet
                fault_counts["kernel_install_receipts_discarded"] = 0
                offers = []

                def observe_offer(sock, frame):
                    if operation_parent is not None and sock is operation_parent._sock and frame[:4] == ipc._OFFER:
                        offers.append(ipc._tag(frame))
                    return observe_actual_frame(sock, frame)

                def read_but_discard_install(sock, deadline, running, *, limit):
                    frame = read_frame(sock, deadline, running, limit=limit)
                    # Drop only the exact genuine matching response after recv.
                    # Returning None immediately would test EOF instead of expiry.
                    if (operation_parent is not None and sock is operation_parent._sock
                            and len(offers) == 1 and frame == ipc._CTL.pack(ipc._INSTALL, offers[0])):
                        fault_counts["kernel_install_receipts_discarded"] += 1
                        return read_frame(sock, deadline, running, limit=limit)
                    return frame

                stack.enter_context(patch.object(ipc, "_send", observe_offer))
                stack.enter_context(patch.object(ipc, "_packet", read_but_discard_install))

        def control(action, data):
            nonlocal desktop, reviewer, operation_parent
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
                stage = service.stage_scope(scope, expires=expires, derive_authorize=gate.derive_authorize, confirmed=True)
                ensure(stage is not None, "scope stage was not inert")
                control_end, desktop_end = open_local_stage_channel(enabled=True, confirmed=True, stage=stage)
                stack.enter_context(control_end)
                operation_parent, operation_end = open_local_operation_channel(enabled=True, confirmed=True, stage=stage)
                stack.enter_context(operation_parent)
                reviewer = open_inherited_operation_review(enabled=True, confirmed=True, quarantine=gate,
                         authority=authority, control=operation_parent, origin=service.desktop_origin)
                ensure(reviewer is not None, "inherited operation review entry refused to start")
                with closing(desktop_end), closing(operation_end):
                    desktop = stack.enter_context(spawn("desktop", [str(assets), thread, db, service.port,
                                        model_port, scope, expires, case], endpoints=(desktop_end, operation_end)))
                ensure(desktop.proc.pid != os.getpid(), "desktop process did not separate from coordinator")
                return desktop.ready["shown"]
            if action == "click":
                ensure(data in ("approve", "decline"), "unknown local owner UI decision")
                return desktop.step("click", data)
            if action == "review_draft":
                ensure(data in ("", "APPROVE"), "fixture review required a deliberate exact operator choice")
                return reviewer.review_next(_terminal=FixtureTerminal(data))
            if action == "install_ack_fault" and case in {"lost_install_ack", "install_ack_unobserved"}:
                return {**fault_counts, **desktop.step("install_ack_fault")}
            if action == "freeze_desktop":
                desktop.proc.send_signal(signal.SIGSTOP)
                return True
            if action == "resume_desktop":
                desktop.proc.send_signal(signal.SIGCONT)
                return True
            if action == "drain_operation":
                # True may only represent an actual matching desktop DRAINED
                # acknowledgement; an EOF or timeout does not prove a drain.
                result = reviewer.retire()
                return result is True
            if action == "worker_finished":
                return desktop.step("worker_finished")
            if action == "desktop_eof":
                ensure(data is True and desktop.proc.poll() is None, "expected live owned test desktop")
                # Simulated power/process loss of our own child, without giving
                # its closer a chance to send an explicit cancel frame.
                desktop.intentional_eof = True
                desktop.proc.kill()
                desktop.proc.wait(timeout=3)
                return True
            raise AssertionError("unexpected supervisor test action")

        yield {"origin": service.phone_origin}, control


@contextmanager
def observe_or_withhold_real_install_ack(operation_control, *, forward=False):
    """One child-only fault, AFTER real permit creation; no grant is simulated.

    The baseline holds the frame before send and witnesses genuine EOF.
    Forward mode observes successful kernel handoff unchanged; the parent
    harness discards only the matching received frame before its state machine.
    Neither mode simulates an authorization or changes any other packet.
    """
    import mobile_local_operation_ipc as ipc
    original = ipc._send
    lock = Lock()
    permit_ref = []
    observed = dict(install_ack_send_attempts=0, install_ack_frames_sent=0,
                    exact_live_permit_before_loss=False, wrong_digest_or_op_refused=False,
                    peer_eof_while_held=False)

    def hold(endpoint, frame):
        if endpoint is not operation_control._sock or frame[:4] != ipc._INSTALL:
            return original(endpoint, frame)
        permit, route = operation_control._permit, operation_control._route
        with lock:
            observed["install_ack_send_attempts"] += 1
            if permit is not None and route is not None:
                operation = permit._projection.operation_id
                permit_ref.append(permit)
                observed["exact_live_permit_before_loss"] = (
                    permit.live() and operation_control.verify_delivery(route, operation, common.PROMPT) is permit)
                observed["wrong_digest_or_op_refused"] = (
                    operation_control.verify_delivery(route, operation, common.PROMPT + "！") is None
                    and operation_control.verify_delivery(route, str(uuid4()), common.PROMPT) is None)
        if forward:
            sent = original(endpoint, frame)
            with lock:
                observed["install_ack_frames_sent"] += int(sent)
            return sent
        try:
            # Actual EOF, not a fake acknowledgement or a clock override.
            readable, _, _ = select((endpoint,), (), (), ipc._WAIT + 1.5)
            eof = bool(readable) and endpoint.recv(ipc._CTL.size + 1) == b""
        except OSError:
            eof = False
        with lock:
            observed["peer_eof_while_held"] = eof
        return False

    def snapshot_fault():
        with lock:
            return dict(observed, child_permit_retired=(len(permit_ref) == 1 and not permit_ref[0].live()
                                                        and operation_control._permit is None))

    with patch.object(ipc, "_send", hold):
        yield snapshot_fault


@contextmanager
def desktop_ui(assets, thread, db, port, model_port, expected, expires, case, *, stage_fd, operation_fd):
    import tkinter as tk
    assets, db = Path(assets), Path(db)
    coordinator = f"{common.ORIGIN}:{port}"
    control = adopt_local_desktop_stage(enabled=True, confirmed=True, inherited_fd=stage_fd,
                                         scope=expected, coordinator=coordinator, expires=expires)
    operation_control = adopt_local_operation_control(enabled=True, confirmed=True, inherited_fd=operation_fd,
                                                       scope=expected, coordinator=coordinator, expires=expires, stage=control)
    ensure(control is not None and operation_control is not None,
           "desktop did not adopt the two project-owned inherited anonymous channels")
    with ExitStack() as stack:
        fault = None
        if case in {"lost_install_ack", "install_ack_unobserved"}:
            fault = stack.enter_context(observe_or_withhold_real_install_ack(
                operation_control, forward=case == "install_ack_unobserved"))
        stack.callback(control.cancel)
        peer = DesktopOutboundPeer(**{key: expected[key] for key in ("deployment", "desktop", "device", "session")})
        der = _der(assets / "primary.pem")
        pin = OutboundIdentityPin(peer, expected["workspace"], common.ORIGIN, sha256(der).hexdigest(), port=port)
        channel = AuthenticatedChannel(replace(peer), expected["workspace"], common.ORIGIN, monotonic() + 100, der, port=port)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        stack.callback(identity.revoke)
        transport = open_loopback_desktop_https(enabled=True, identity=identity, channel=channel, port=port,
                         ca_pem=(assets / "server.pem").read_text(), certfile=str(assets / "desktop.pem"),
                         keyfile=str(assets / "desktop.key"), operation_control=operation_control)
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
            if command == "install_ack_fault" and fault is not None:
                return fault()
            if command == "worker_finished":
                return not any(t.name == "owned-desktop-outbound" for t in threads())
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


def run_child(role, channel, stage_fd=None, operation_fd=None):
    with closing(channel):
        ensure(_isolated() and re.fullmatch(r"127\.0\.0\.1:[0-9]+", os.environ.get("DISPLAY", "")),
               "native child requires sealed loopback namespace and private X11")
        try:
            data = common.receive(channel, "start")["args"]
            app = supervisor(*data) if role == "supervisor" else desktop_ui(*data, stage_fd=stage_fd, operation_fd=operation_fd)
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
            raise SystemExit(2) from None




def browser_case(page, owner, thread):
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
    ensure(owner.step("click", "approve") == "approved", "real native window did not approve scope")
    until = monotonic() + 5
    draft = page.locator("[data-el=draft]")
    while draft.is_disabled() and monotonic() < until:
        with page.expect_response(origin + BOOTSTRAP_ROUTE):
            page.locator("#connection-action").tap()
        page.wait_for_timeout(35)
    expect(draft).to_be_enabled()
    status, auth = boot()
    ensure(status == 200 and auth["thread_id"] == thread, "actual exact scope never established")
    return origin, draft, boot, post, auth


@contextmanager
def model_endpoint():
    """Count exact test inputs and complete one real loopback HTTP response."""
    started, release, replied = Event(), Event(), Event()
    model_inputs = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.connection.settimeout(3)
            length = int(self.headers.get("Content-Length", "0"))
            if self.path != "/v1/chat/completions" or not 0 < length <= 65536:
                self.send_error(400)
                return
            document = json.loads(self.rfile.read(length))
            model_inputs.append(document["messages"][1:])
            started.set()
            if not release.wait(7):
                self.send_error(503)
                return
            content = json.dumps({"choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": _answer(1)}}]}).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                self.wfile.flush()
            finally:
                replied.set()  # Provider attempted the late response even if transport retired.

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        thread = Thread(target=model.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            yield model.server_port, started, release, replied, model_inputs
        finally:
            release.set()
            model.shutdown()
            thread.join(timeout=3)


def snapshot(path):
    """Read only; full row values ensure no fenced local mutation is overlooked."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as store:
        return tuple(store.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall() for table, order in (
            ("assistant_threads", "id"), ("assistant_messages", "rowid"), ("assistant_turn_operations", "id"),
            ("assistant_mobile_turn_origins", "operation_id")))


def wait(page, predicate, reason, seconds=4.0):
    until = monotonic() + seconds
    while monotonic() < until:
        if predicate():
            return
        page.wait_for_timeout(30)
    raise AssertionError(reason)


def exact_draft(page, owner, db, thread, other, case, model):
    from playwright.sync_api import expect
    origin, field, boot, post, auth = browser_case(page, owner, thread)
    _, started, release, replied, inputs = model
    baseline = snapshot(db)
    observed_acks = []
    page.on("response", lambda res: observed_acks.append(res.status)
            if res.url == origin + "/api/mobile/chat/ack" else None)
    field.fill(common.PROMPT)
    with page.expect_response(origin + SEND_ROUTE) as sent:
        page.locator("[data-el=send]").tap()
    ensure(sent.value.status == 200 and sent.value.json() == {"state": "pending_review"},
           "stock composer did not enter actual quarantine")
    submitted = sent.value.request.post_data_json
    from assistant_store import TURN_ID
    operation = submitted["operation_id"]
    ensure(TURN_ID.fullmatch(operation) and submitted["prompt"] == common.PROMPT and submitted["thread_id"] == thread,
           "unexpected stock composer operation")
    expect(page.locator("[data-el=state]")).to_have_text("等待人工确认")
    with page.expect_response(origin + REPLY_ROUTE) as pending:
        page.locator("[data-el=check]").tap()
    ensure(pending.value.json() == {"state": "pending_review"} and snapshot(db) == baseline and not inputs,
           "pending/auth-not-installed operation wrote locally or invoked model")

    def send(packet):
        return post(SEND_ROUTE, packet, BROWSER_CSRF_HEADER, auth["send_csrf"])

    if case == "decline":
        ensure(owner.step("review_draft", "") == "declined", "explicit decline was not terminal")
        ensure(send(submitted)[0] == 403, "declined request could be replayed")
    elif case == "eof":
        ensure(owner.step("desktop_eof", True), "dedicated desktop child did not exit")
        ensure(owner.step("review_draft", "APPROVE") != "queued", "EOF was treated as an operation ACK")
        wait(page, lambda: boot()[0] == 403, "EOF failed to retire actual scope")
    elif case in {"lost_install_ack", "install_ack_unobserved"}:
        forwarded = case == "install_ack_unobserved"
        wait_start = monotonic()
        ensure(owner.step("review_draft", "APPROVE") == "unavailable",
               "coordinator claimed receipt of the deliberately lost installation acknowledgement")
        if forwarded:
            ensure(monotonic() - wait_start >= 2.5,
                   "discarded receipt short-circuited instead of allowing actual no-ACK timeout")
        wait(page, lambda: owner.step("install_ack_fault")["child_permit_retired"],
             "child did not retire the truly installed but unacknowledged permit")
        ensure(owner.step("review_draft", "APPROVE") == "unavailable"
               and send(submitted)[0] == 403 and boot()[0] == 403,
               "late or repeated review recovered a lost installation acknowledgement")
        expected_fault = {
               "auth_offers": 1, "mailbox_admissions_attempted": 0,
               "install_ack_send_attempts": 1, "install_ack_frames_sent": int(forwarded),
               "exact_live_permit_before_loss": True, "wrong_digest_or_op_refused": True,
               "peer_eof_while_held": not forwarded, "child_permit_retired": True}
        if forwarded:
            expected_fault["kernel_install_receipts_discarded"] = 1
        ensure(owner.step("install_ack_fault") == expected_fault,
               "permit installation, authentic lost ACK, explicit no-retry or observed no-admission unproven")
        ensure(page.locator("[data-el=reply]").text_content() == "", "unacknowledged turn produced a reply")
    elif case == "timeout":
        ensure(owner.step("freeze_desktop"), "could not pause dedicated desktop receiver")
        try:
            ensure(owner.step("review_draft", "APPROVE") == "unavailable",
                   "missing desktop ACK did not fail explicitly")
            ensure(snapshot(db) == baseline and not inputs, "missing ACK authorized execution")
        finally:
            ensure(owner.step("resume_desktop"), "could not resume dedicated test desktop")
        page.wait_for_timeout(550)
        ensure(boot()[0] == 403, "late response after no-ACK timeout restored permission")
    else:
        ensure(owner.step("review_draft", "APPROVE") == "queued", "exact native review did not obtain matching ACK")
        ensure(started.wait(4) and inputs == [[{"role": "user", "content": common.PROMPT}]],
               "desktop model did not receive one current-only synthetic turn")
        ensure(send(dict(submitted, operation_id=str(uuid4())))[0] == 403
               and send(dict(submitted, prompt=common.PROMPT + "！"))[0] == 403,
               "another operation or changed prompt escaped approval")
        duplicate = send(submitted)
        ensure(duplicate[0] == 200 and duplicate[1].get("state") in {"waiting", "unconfirmed"},
               "exact retry opened or lost the in-flight turn")
        if case == "revoke":
            ensure(owner.step("drain_operation") is True, "no matching remote DRAINED result")
            drained = snapshot(db)
            ensure(len(drained[1]) == len(baseline[1]) + 1 and len(drained[2]) == len(baseline[2]) + 1,
                   "no pre-revoke parked exact operation to fence")
            release.set()
            ensure(replied.wait(3), "synthetic provider did not attempt its post-drain response")
            wait(page, lambda: owner.step("worker_finished"), "desktop worker did not leave the parked operation")
            ensure(snapshot(db) == drained and len(inputs) == 1 and boot()[0] == 403 and not observed_acks,
                   "local write, second model call or phone reply appeared after acknowledged drain")
            return drained
        release.set()
        ensure(replied.wait(3), "synthetic provider did not send its original output")
        def check_reply():
            with page.expect_response(origin + REPLY_ROUTE) as step:
                page.locator("[data-el=check]").tap()
            return step.value.status == 200 and step.value.json() == {"text": _answer(1)}
        wait(page, check_reply, "phone never saw original approved reply", seconds=5)
        expect(page.locator("[data-el=reply]")).to_have_text(_answer(1))
        wait(page, lambda: observed_acks == [200], "phone did not acknowledge that one reply")
        same = send(submitted)
        ensure(same[0] == 200 and same[1] == {"state": "acknowledged"} and len(inputs) == 1,
               "approved exact duplicate created a second call")
        common._tree_state(db, thread, other, operation, True)
        return snapshot(db)

    ensure(snapshot(db) == baseline and not inputs and not observed_acks,
           "denied, unacknowledged or cancelled operation had side effects")
    return baseline


def run():
    from evidence.mobile.test_mobile_browser_origin_contract import _make_tls_assets
    from playwright.sync_api import sync_playwright
    ensure(_isolated() and re.fullmatch(r"127\.0\.0\.1:[0-9]+", os.environ.get("DISPLAY", "")),
           "use sealed Linux and a private disposable X11 display")
    chrome = os.environ.get("CHROME") or which("chromium")
    ensure(chrome and Path(chrome).is_absolute() and os.access(chrome, os.X_OK), "preinstalled browser required")
    with TemporaryDirectory(prefix="dot-operation-process-proof-") as root:
        base = Path(root)
        assets = base / "tls"
        assets.mkdir(mode=0o700)
        _certificates(assets)
        _, _, spki = _make_tls_assets(assets)
        for path in assets.glob("*.key"):
            path.chmod(0o600)
        home = base / "browser-home"
        home.mkdir(mode=0o700)
        with ExitStack() as resources:
            pw = resources.enter_context(sync_playwright())
            browser = resources.enter_context(closing(pw.chromium.launch(executable_path=chrome,
                env={"HOME": str(home), "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin", "XDG_CACHE_HOME": str(home)},
                args=["--disable-background-networking", "--disable-quic", "--proxy-server=direct://",
                      f"--ignore-certificate-errors-spki-list={spki}"])))
            for case in ("positive", "decline", "eof", "timeout", "revoke", "lost_install_ack",
                         "install_ack_unobserved"):
                work = base / case
                work.mkdir(mode=0o700)
                app = work / "app"
                app.mkdir(mode=0o700)
                db = app / "app.sqlite"
                with closing(AssistantStore(db)) as store:
                    thread = store.new_thread("原有合成会话")["id"]
                    other = store.new_thread("不共享的合成会话")["id"]
                    for role, text in common.HISTORY:
                        store.append(thread, role, text)
                    store.append(other, "user", common.OTHER)
                db.chmod(0o600)
                with model_endpoint() as model, spawn("supervisor", [str(assets), str(work), thread, str(db), model[0], case]) as owner:
                    with closing(browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True,
                                                      has_touch=True, service_workers="block")) as context:
                        try:
                            retained = exact_draft(context.new_page(), owner, db, thread, other, case, model)
                        finally:
                            model[2].set()
                ensure(snapshot(db) == retained, "after process close, durable state diverged")
                # Fixed labels only, no prompt, response, UUID, credentials or paths.
                print(json.dumps({"case": case, "passed": True}, sort_keys=True), flush=True)

    print(json.dumps(dict(stock_composer_turn=True, separate_native_processes=True, native_channels=2,
                          before_auth_no_write=True, exact_turn_executed_once=True,
                          wrong_browser_op_or_prompt_refused=True, exact_replay_idempotent=True,
                          child_eof_refused=True, no_ack_timeout_refused=True,
                          post_drain_late_result_no_write=True, physical_device_verified=False,
                          post_install_ack_loss_withheld_before_kernel_verified=True,
                          post_kernel_received_ack_discard_verified=True,
                          physical_packet_loss_claimed=False, release_approved=False), sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) in (4, 6) and sys.argv[1] == "--owned-child":
        fds = tuple(int(fd) for fd in sys.argv[4:])
        run_child(sys.argv[2], Connection(int(sys.argv[3])), *fds)
    else:
        run()
