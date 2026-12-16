"""Separate-process first-party phone/coordinator/desktop acceptance (synthetic).

Run explicitly from the repository root, with a preinstalled Chromium, Python
with Playwright, the system /usr/bin/python3 with clean OpenSSL roots, and
OpenSSL. No browser/runtime/model downloads or modifications to OS trust.

    export CHROME=/absolute/path/to/cached/chromium
    export PYTHONPATH="$PWD" DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)"
    timeout -k 5s 60s unshare -Urn sh -ec '
      python3 -B evidence/local-model/qwen_pinned_compare.py --prepare-loopback
      exec python3 -B evidence/mobile/run_standalone_coordinator_acceptance.py'

Only one disposable loopback namespace and synthetic policy-approved records.
Real stock Chromium DOM, HTTPS pairing, standalone relay child, installed
source Backend child, outbound mTLS and workspace-bound durable SQLite. The
owner-control pipes supply ephemeral test PKI, an explicit chosen grant and
one exact operation. They are not a production desktop enrollment/bootstrap.
Playwright passes through an unchanged SEND after exact fixture authorization;
it drops one reply read before the wire. We prove a subsequent explicit read
of the original reply, not a physical Wi-Fi/TLS session migration. The only
model is the loopback synthetic server. No account, real model, physical phone,
actual Windows installation, production network or release is certified.
"""
from contextlib import closing, contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from multiprocessing import Pipe
from multiprocessing.connection import Connection
from time import monotonic
import os
from pathlib import Path
from shutil import which
from queue import Queue
from subprocess import DEVNULL, Popen, TimeoutExpired
import sys
import ssl
from threading import Event

from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import DesktopOutboundLaunch, DesktopOutboundRuntime, select_local_outbound_workspace
from windows_launcher import Backend


LIMIT = 4096
WORKSPACE = "acceptance-synthetic-workspace"
HOST = "coordinator.invalid"
ORIGIN = "https://" + HOST
PROMPT = "沿用这条合成会话，只处理此消息。"
MODEL = "synthetic"


def ensure(condition, label):
    if not condition:
        raise AssertionError(label)


def _send(pipe, data):
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
    ensure(len(raw) <= LIMIT, "owner-control frame exceeds test bound")
    pipe.send_bytes(raw)


def receive(pipe, expected, *, timeout=6):
    ensure(pipe.poll(timeout), "independent owner-control process did not respond")
    try:
        data = json.loads(pipe.recv_bytes(LIMIT))
    except (OSError, EOFError, ValueError):
        raise AssertionError("independent owner-control process closed unexpectedly") from None
    ensure(type(data) is dict and data.get("phase") == expected,
           "independent process did not complete the requested owner step")
    return data


def _child(pipe):
    with closing(pipe):
        ensure(_isolated(), "not in the sealed loopback-only test namespace")
        phase = "boot"
        try:
            config = receive(pipe, "start")
            callback = {"coordinator": coordinator, "desktop": desktop}[config["component"]]
            with callback(*config["args"]) as (data, control):
                _send(pipe, {"phase": "ready", "pid": os.getpid(), "data": data})
                while pipe.poll(30):
                    message = receive(pipe, "command", timeout=0)
                    phase = message.get("action")
                    if phase == "stop":
                        break
                    answer = control(phase, message.get("data"))
                    _send(pipe, {"phase": "done", "data": answer})
            _send(pipe, {"phase": "stopped"})
        except (OSError, EOFError):
            pass
        except Exception:
            # Never print arbitrary exception text or a pipe message. In
            # particular, a fixture key or invitation must not leak on fail.
            if phase in {"boot", "invite", "comparison", "confirm", "grant", "prepare",
                         "allow_operation", "approve", "revoke", "register", "start_polling", "paired_device", "reply_ready", "state"}:
                _send(pipe, {"phase": "failed", "step": phase})
            else:
                _send(pipe, {"phase": "failed", "step": "unknown"})


class OwnerControl:
    def __init__(self, proc, pipe, ready):
        self.proc, self.pipe, self.ready = proc, pipe, ready

    def step(self, action, data=None):
        _send(self.pipe, {"phase": "command", "action": action, "data": data})
        return receive(self.pipe, "done")["data"]


@contextmanager
def launch(callback, *args):
    ensure(_isolated(), "requires a sealed fresh Linux network namespace")
    parent, child = Pipe()
    with closing(parent), closing(child):
        # Keep the coordinator on the system SSL implementation, with no
        # injected CA from the managed Playwright interpreter. No user
        # credentials, IPC config or private paths appear on its command line.
        proc = Popen(["/usr/bin/python3", "-B", __file__, "--service-child", str(child.fileno())],
                     pass_fds=(child.fileno(),), stdin=DEVNULL, stdout=DEVNULL)
        child.close()
        try:
            _send(parent, {"phase": "start", "component": callback.__name__,
                           "args": [str(arg) if isinstance(arg, Path) else arg for arg in args]})
            ready = receive(parent, "ready")
            ensure(ready["pid"] == proc.pid != os.getpid(), "component must own a distinct process")
            yield OwnerControl(proc, parent, ready["data"])
        finally:
            try:
                if proc.poll() is None:
                    _send(parent, {"phase": "command", "action": "stop"})
                    receive(parent, "stopped", timeout=6)
            finally:
                try:
                    proc.wait(timeout=3)
                except TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
                    raise AssertionError("component needed forced termination") from None


@contextmanager
def desktop(base, thread, relay_port, model_port, peer_labels, db):
    """Production desktop hosting/TLS with test-only out-of-band approvals.

    The process owns the app DB and real outbound model adapter. The separate
    owner-control pipe preapproves only the exact synthetic message+UUID in its
    own process. No coordinator-supplied operation self-authorizes. Pipe local
    bootstrap supplies ephemeral PKI/pin and peer labels, not product enrollment.
    """
    ensure(_isolated(), "desktop escaped the sealed network")
    base, db = Path(base), Path(db)
    peer = DesktopOutboundPeer(**peer_labels)
    der = ssl.PEM_cert_to_DER_cert((base / "primary.pem").read_text(encoding="ascii"))
    pin = OutboundIdentityPin(peer, WORKSPACE, ORIGIN, sha256(der).hexdigest(), port=relay_port)
    channel = AuthenticatedChannel(replace(peer), WORKSPACE, ORIGIN, monotonic() + 120, der, port=relay_port)
    identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
    allow = set()
    activation, routes = Event(), Queue(1)

    def verify(route, operation, prompt):
        return (route.peer is identity.peer and route.thread_id == thread and route.workspace == WORKSPACE
                and (operation, prompt) in allow)

    transport = open_loopback_desktop_https(
        enabled=True, identity=identity, channel=channel, port=relay_port,
        ca_pem=(base / "server.pem").read_text(encoding="ascii"),
        certfile=str(base / "desktop.pem"), keyfile=str(base / "desktop.key"), verify_delivery=verify)
    selection = DesktopOutboundLaunch(WORKSPACE, identity.peer, transport.endpoint, transport, MODEL, model_port)
    launch_config = select_local_outbound_workspace(enabled=True, launch=selection, db=db,
                                                    thread_id=thread, confirmed_thread_id=thread)
    try:
        with closing(Backend(db, 0, desktop_outbound=launch_config)) as backend:
            port = backend.start()
            owner = backend.desktop_outbound_owner
            ensure(type(owner) is DesktopOutboundRuntime, "desktop did not start installed outbound runtime")
            review = owner.prepare_review(thread)
            ensure(review is not None and owner.state(review) == "pending", "desktop owner review is missing")

            # Only the QA process bridges the two independently confirmed scopes.
            # A generation is copied from the actual installed owner's approved
            # native state before any network request; no poll can self-authorize.
            native_run = owner._run

            def controlled_start(view, client):
                _, route = client._active
                routes.put_nowait({**peer_labels, "workspace": route.workspace,
                                   "thread_id": route.thread_id, "generation": route.generation})
                if activation.wait(8) and owner.state(view) == "active":
                    native_run(view, client)
                else:
                    owner.close()

            owner._run = controlled_start

            def control(action, data):
                if action == "allow_operation":
                    from assistant_store import TURN_ID
                    ensure(not allow and type(data) is str and TURN_ID.fullmatch(data),
                           "exactly one independently selected operation must be pinned")
                    allow.add((data, PROMPT))
                    return True
                if action == "approve":
                    ensure(owner.approve(review, confirmed=data is True), "native owner did not approve the exact scope")
                    return routes.get(timeout=4)
                if action == "start_polling":
                    ensure(data is True and not activation.is_set(), "poll activation missing or repeated")
                    activation.set()
                    return True
                if action == "revoke":
                    return owner.revoke(review) if data is True else False
                if action == "state":
                    return owner.state(review)
                raise AssertionError("invalid desktop owner test action")

            try:
                yield {"port": port}, control
            finally:
                owner.close()
                activation.set()
    finally:
        identity.revoke()

# This file is appended to the private process support and installed only in
# evidence/mobile, never imported by a product entry point.
from contextlib import ExitStack
from http.client import HTTPConnection
import re
import sqlite3
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4

from assistant_store import AssistantStore, TURN_ID
from evidence.mobile.test_outbound_owner_process_ipc import _answer, _model
from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_pairing_owner import OwnerMobilePairing
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import MobileSessionStore, SessionContext


OTHER = "另一个会话只包含此条合成记录。"
HISTORY = [("user", "早先的合成历史，仅保留在电脑。"), ("assistant", "早先的合成回复，仅保留在电脑。")]
ACK = "/api/mobile/chat/ack"
CSRF = "x-dot-mobile-chat-csrf"
DEPLOYMENT = "isolated-evidence"
DESKTOP = "local-runtime-acceptance"
PAIR_PAGE, CHAT_PAGE = "/mobile/pair/", "/mobile/chat/"


@contextmanager
def coordinator(base, thread):
    from mobile_coordinator_service import open_loopback_coordinator
    from mobile_coordinator_phone import open_coordinator_phone_adapter

    ensure(_isolated(), "coordinator escaped the sealed network")
    base = Path(base)
    registry = base / "pinned-enrollment"
    registry.mkdir(mode=0o700)
    pin = DesktopCertificatePin(DEPLOYMENT, DESKTOP, WORKSPACE, sha256(_der(base / "desktop.pem")).hexdigest())
    ensure(enroll_desktop_certificate(enabled=True, confirmed=True, directory=registry, expected=pin),
           "operator-local client certificate enrollment was refused")
    service = open_loopback_coordinator(enabled=True, confirmed=True, desktop_pin=pin,
            enrollment_directory=registry, server_name=HOST,
            certfile=base / "primary.pem", keyfile=base / "primary.key",
            client_ca_pem=(base / "client.pem").read_text(encoding="ascii"), port=0)
    ensure(service is not None, "standalone coordinator did not start")
    with closing(service):
        sessions = MobileSessionStore(base / "phone-sessions.sqlite", WORKSPACE)
        pairing = OwnerMobilePairing(sessions, private_transport_ready=lambda: service.phone_origin is not None)
        paired_wire = []

        def make_phone(endpoint, resolve):
            browser_pair, browser_chat = open_coordinator_phone_adapter(
                enabled=True, endpoint=endpoint, sessions=sessions, resolve=resolve)
            paired_wire.append(browser_pair)
            return browser_pair, browser_chat

        ensure(service.open_phone(confirmed=True, certfile=base / "fixture.pem", keyfile=base / "fixture.key",
                                  make_adapters=make_phone), "standalone HTTPS browser entry refused activation")
        ensure(re.fullmatch(r"https://127\.0\.0\.1:[0-9]{1,5}", service.phone_origin or ""),
               "browser entry must bind literal loopback over TLS")
        ensure(service.desktop_origin == f"{ORIGIN}:{service.port}", "unexpected desktop TLS authority")
        allow = set()
        picked = None

        def control(action, data):
            nonlocal picked
            if action == "invite":
                invitation = pairing.new_invitation(confirmed=data is True)
                ensure(invitation is not None, "owner did not receive a pairing invitation")
                return invitation.secret
            if action == "comparison":
                comparison = pairing.snapshot().comparison
                ensure(comparison is not None, "owner did not receive a comparison code")
                return comparison.code
            if action == "confirm":
                comparison = pairing.snapshot().comparison
                return comparison is not None and pairing.approve(comparison, data)
            if action == "paired_device":
                phones = pairing.snapshot().phones
                ensure(len(phones) == 1, "the expected unique paired phone did not exist")
                return phones[0].device_id
            if action == "allow_operation":
                ensure(not allow and type(data) is str and TURN_ID.fullmatch(data),
                       "exactly one independently selected operation must be pinned")
                allow.add((data, PROMPT))
                return True
            if action == "grant":
                phones = pairing.snapshot().phones
                ensure(picked is None and len(phones) == 1 and type(data) is dict and data.get("device") == phones[0].device_id
                       and data.get("thread_id") == thread and data.get("workspace") == WORKSPACE,
                       "desktop's native approval did not match the actually paired scope")
                result = service.approve_scope(scope=data, expires=monotonic() + 100,
                                               authorize=lambda op, text: (op, text) in allow, confirmed=True)
                if result:
                    picked = phones[0]
                return result
            if action == "reply_ready":
                if picked is None or type(data) is not str or not TURN_ID.fullmatch(data):
                    return False
                view = service.resolve(SessionContext(picked.device_id, WORKSPACE))
                return view is not None and view[2].status(view[3], data) == "reply"
            if action == "revoke":
                ensure(data is True and picked is not None, "no exact approved grant selected for revocation")
                return paired_wire[0].revoke(picked, confirmed=True, retire=service.revoke_device)
            raise AssertionError("invalid coordinator owner test action")

        yield {"phone_origin": service.phone_origin, "desktop_port": service.port}, control


def _tree_state(db, thread, other, op, after):
    uri = db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        ensure(connection.execute("SELECT count(*) FROM assistant_threads").fetchone()[0] == 2,
               "desktop created a different thread")
        def history(key):
            return connection.execute("SELECT role,text FROM assistant_messages WHERE thread_id=? ORDER BY rowid",
                                      (key,)).fetchall()
        ensure(history(other) == [("user", OTHER)], "other conversation changed")
        ensure(history(thread) == HISTORY + ([("user", PROMPT), ("assistant", _answer(1))] if after else []),
               "durable history was not exactly one expected turn")
        turns = connection.execute("SELECT id,state,attempts FROM assistant_turn_operations WHERE thread_id=?",
                                   (thread,)).fetchall()
        ensure(turns == ([(op, "complete", 1)] if after else []), "durable attempt differs")
        origins = connection.execute("SELECT operation_id FROM assistant_mobile_turn_origins").fetchall()
        ensure(origins == ([(op,)] if after else []), "durable binding differs")


def _desktop_snapshot(port, thread, other):
    with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as connection:
        for key, expected in ((thread, HISTORY + [("user", PROMPT), ("assistant", _answer(1))]),
                              (other, [("user", OTHER)])):
            connection.request("GET", "/api/assistant/threads/" + key)
            with closing(connection.getresponse()) as reply:
                ensure(reply.status == 200, "actual desktop history API could not read its selected conversation")
                entries = json.loads(reply.read(32768))["messages"]
                ensure([(row["role"], row["text"]) for row in entries] == expected,
                       "actual desktop history API did not show the same exact turn")


def _real_browser(context, origin, relay, desktop_for, db, thread, other, started, release, captured):
    from playwright.sync_api import Error as BrowserError, expect

    handset = context.new_page()
    handset.set_default_timeout(5500)
    # Prior network traffic stays actual network traffic. Count only route names
    # for diagnostics; do not record request bodies, headers, or tokens.
    traffic, failed, operations, first_reply, replay = [], [], [], [], []

    def observe(request):
        if request.method != "POST":
            return
        parsed = urlsplit(request.url)
        if parsed._replace(path="", query="", fragment="").geturl() != origin or parsed.query or parsed.fragment:
            failed.append(True)
        else:
            traffic.append(parsed.path)
            if parsed.path == REPLY_ROUTE and not replay:
                # Keep only the exact fixture request in memory through revoke;
                # this intentionally attempts the old protected read after revoke.
                replay.append((request.post_data_json, request.headers.get(CSRF)))

    handset.on("request", observe)
    safe = lambda selector: handset.locator(selector)
    open_chat = lambda: handset.goto(origin + CHAT_PAGE, wait_until="domcontentloaded")
    ensure(open_chat().status == 200, "stock mobile chat entry did not load")
    expect(safe("#connection-title")).to_have_text("未获得续聊权限")
    expect(safe("[data-el=draft]")).to_be_disabled()
    ensure(handset.goto(origin + PAIR_PAGE, wait_until="domcontentloaded").status == 200,
           "stock mobile pairing entry did not load")
    invitation = relay.step("invite", True)
    try:
        safe("#invite").fill(invitation)
        with handset.expect_response(origin + CLAIM_ROUTE) as reply:
            safe("#claim-action").tap()
        ensure(reply.value.status == 200, "phone pairing claim failed")
        handset.wait_for_function("/^\\d{6}$/.test(document.querySelector('#comparison-code').textContent)")
        code = safe("#comparison-code").text_content()
    except BrowserError:
        raise AssertionError("browser could not show the ephemeral pairing comparison") from None
    finally:
        invitation = None
    ensure(relay.step("comparison") == code, "phone and owner did not see the same code")
    with handset.expect_response(origin + REDEEM_ROUTE) as reply:
        safe("#redeem-action").tap()
    ensure(reply.value.status == 403, "an unapproved pair was allowed to redeem")
    ensure(relay.step("confirm", code), "owner comparison was not confirmed")
    code = None
    with handset.expect_response(origin + REDEEM_ROUTE) as reply:
        safe("#redeem-action").tap()
    ensure(reply.value.status == 200, "explicitly confirmed pair was not redeemed")
    handset.wait_for_url(origin + CHAT_PAGE)
    expect(safe("#connection-title")).to_have_text("未获得续聊权限")
    expect(safe("[data-el=draft]")).to_be_disabled()
    # Confirm the actually paired device hasn't implicitly granted a thread.
    pair_device = relay.step("paired_device")
    desktop_handle = desktop_for(pair_device)
    _tree_state(db, thread, other, None, False)
    scope = desktop_handle.step("approve", True)
    ensure(scope["device"] == pair_device and scope["thread_id"] == thread,
           "native approval selected an unexpected device or thread")
    ensure(relay.step("grant", scope), "first-party standalone coordinator rejected the exact approved grant")
    ensure(desktop_handle.step("start_polling", True), "desktop did not begin mTLS polling")

    until = monotonic() + 5
    while safe("[data-el=draft]").is_disabled() and monotonic() < until:
        with handset.expect_response(origin + BOOTSTRAP_ROUTE) as checked:
            safe("#connection-action").tap()
        if checked.value.status == 200:
            break
        handset.wait_for_timeout(80)
    expect(safe("[data-el=draft]")).to_be_enabled()
    cookies = context.cookies()
    ensure(len(cookies) == 1 and cookies[0]["secure"] and cookies[0]["httpOnly"],
           "browser did not establish a single protected pairing cookie")
    ensure(handset.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"),
           "browser exposed or persisted secrets in script-accessible storage")

    def approve_exact_send(route):
        if operations:
            route.continue_()
            return
        try:
            packet = route.request.post_data_json
            op = packet["operation_id"]
            ensure(packet["thread_id"] == thread and packet["prompt"] == PROMPT and TURN_ID.fullmatch(op),
                   "browser did not submit the exact independently approved fixture text")
            # Pass through an unchanged real browser request. Independent
            # trusted owner-control Pipes pin the browser's generated UUID before
            # handoff. No body/response is injected or changed.
            ensure(relay.step("allow_operation", op) and desktop_handle.step("allow_operation", op),
                   "class of exact per-operation approval did not complete")
            operations.append(op)
        except Exception:
            failed.append(True)
            route.abort()
            return
        route.continue_()

    def first_read_loss(route):
        if len(first_reply) == 0:
            first_reply.append(True)
            route.abort("internetdisconnected")  # controlled browser link failure, no invented reply
            return
        route.continue_()

    handset.route(origin + SEND_ROUTE, approve_exact_send, times=1)
    handset.route(origin + REPLY_ROUTE, first_read_loss, times=1)
    safe("[data-el=draft]").fill(PROMPT)
    # Hold the only model event independently; pending receipt is not a result.
    with handset.expect_response(origin + SEND_ROUTE) as sent:
        safe("[data-el=send]").tap()
    ensure(sent.value.status == 200 and len(operations) == 1, "browser send was not accepted")
    expect(safe("[data-el=state]")).to_have_text("等待电脑接收")
    ensure(started.wait(4), "desktop did not call its isolated local model adapter")
    expect(safe("[data-el=reply]")).to_have_text("")
    ensure(captured() == [[{"role": "user", "content": PROMPT}]], "model received an unexpected context or count")
    release.set()

    # Only test waits for SQLite to establish backend completion, then act as
    # the phone would. The first read is interrupted; the second reads the same
    # reply without another SEND, reinference or new conversation.
    until = monotonic() + 5
    ready = False
    while not ready and monotonic() < until:
        ready = relay.step("reply_ready", operations[0])
        if not ready:
            handset.wait_for_timeout(20)
    ensure(ready, "independent relay never observed a published same-scope result")
    _tree_state(db, thread, other, operations[0], True)
    _desktop_snapshot(desktop_handle.ready["port"], thread, other)
    expect(safe("[data-el=check]")).to_be_visible()
    safe("[data-el=check]").tap()
    expect(safe(".mc-shell")).to_have_attribute("data-phase", "relay_read_interrupted")
    expect(safe("[data-el=reply]")).to_have_text("")
    ensure(first_reply == [True], "the browser read interruption never happened")
    with handset.expect_response(origin + ACK) as receipt, handset.expect_response(origin + REPLY_ROUTE) as read:
        safe("[data-el=check]").tap()
    ensure(read.value.status == 200 and receipt.value.status == 200,
           "restored phone did not read and acknowledge its original reply")
    expect(safe("[data-el=reply]")).to_have_text(_answer(1))
    ensure(traffic.count(SEND_ROUTE) == 1 and traffic.count(REPLY_ROUTE) == 2 and traffic.count(ACK) == 1,
           "browser did not use one SEND and the two expected guarded reads")
    ensure(not failed, "unexpected browser URL or failed owner-control observation")

    ensure(relay.step("revoke", True), "coordinator did not revoke the exact paired device")
    ensure(len(replay) == 1 and type(replay[0][1]) is str, "did not capture an old protected read")
    status = handset.evaluate("""async ([path, body, header, token]) => {
      const r = await fetch(path, {method:'POST', mode:'same-origin', credentials:'same-origin',
        headers:{'Content-Type':'application/json', [header]:token}, body:JSON.stringify(body)});
      return r.status;
    }""", [REPLY_ROUTE, replay[0][0], CSRF, replay[0][1]])
    replay.clear()
    ensure(status == 403, "a previously protected read still succeeded after revoke")
    # This is intentionally a newly established HTTP connection in the same
    # browser context; a protected previously paired cookie grants no access.
    ensure(open_chat().status == 200, "disabled stock chat UI unexpectedly disappeared")
    expect(safe("#connection-title")).to_have_text("未获得续聊权限")
    expect(safe("[data-el=draft]")).to_be_disabled()
    expect(safe("[data-el=reply]")).to_have_text("")
    _tree_state(db, thread, other, operations[0], True)
    ensure(captured() == [[{"role": "user", "content": PROMPT}]], "recovery or revoke caused a second inference")
    deadline = monotonic() + 4
    ended = False
    while not ended and monotonic() < deadline:
        ended = desktop_handle.step("state") == "ended"
        if not ended:
            handset.wait_for_timeout(30)
    ensure(ended, "the separate desktop worker did not stop polling after coordinator revocation")
    return operations[0]


def run():
    from playwright.sync_api import sync_playwright
    from evidence.mobile.test_mobile_browser_origin_contract import _make_tls_assets

    ensure(_isolated(), "fresh Linux network namespace with only loopback is mandatory")
    chrome = os.environ.get("CHROME") or which("chromium")
    ensure(chrome and Path(chrome).is_absolute() and os.access(chrome, os.X_OK), "preinstalled Chromium was not found; no browser will be downloaded")
    with TemporaryDirectory(prefix="dot-process-browser-evidence-") as directory:
        with ExitStack() as exits:
            base = Path(directory).resolve()
            _certificates(base)
            _, _, spki = _make_tls_assets(base)
            for path in base.glob("*.key"):
                path.chmod(0o600)
            app = base / "desktop-app"
            app.mkdir(mode=0o700)
            db = app / "app.sqlite"
            with closing(AssistantStore(db)) as store:
                thread = store.new_thread("真实进程之间的合成续聊")['id']
                other = store.new_thread("未授权的合成会话")['id']
                for role, text in HISTORY:
                    store.append(thread, role, text)
                store.append(other, "user", OTHER)
            db.chmod(0o600)
            model_port, started, release, captured = exits.enter_context(_model())
            relay = exits.enter_context(launch(coordinator, base, thread))

            def desktop_for(device):
                peer = dict(deployment=DEPLOYMENT, desktop=DESKTOP, device=device, session=uuid4().hex)
                handle = exits.enter_context(launch(desktop, base, thread, relay.ready["desktop_port"], model_port, peer, db))
                ensure(handle.proc.pid != relay.proc.pid, "relay shared the desktop process")
                return handle

            browser_home = base / "browser-home"
            browser_home.mkdir(mode=0o700)
            pw = exits.enter_context(sync_playwright())
            browser_env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(browser_home),
                           "XDG_CACHE_HOME": str(browser_home), "XDG_CONFIG_HOME": str(browser_home)}
            b = exits.enter_context(closing(pw.chromium.launch(executable_path=chrome, env=browser_env, args=[
                "--disable-background-networking", "--disable-quic", "--proxy-server=direct://",
                f"--ignore-certificate-errors-spki-list={spki}",
            ])))
            page_context = exits.enter_context(closing(b.new_context(viewport={"width": 390, "height": 844},
                                                        is_mobile=True, has_touch=True, service_workers="block")))
            try:
                operation = _real_browser(page_context, relay.ready["phone_origin"], relay, desktop_for, db,
                                          thread, other, started, release, captured)
            finally:
                release.set()
        _tree_state(db, thread, other, operation, True)
    print(json.dumps({"mode": "isolated_loopback_browser_processes", "physical_device_verified": False,
                      "real_model_verified": False, "release_approved": False,
                      "browser_send_count": 1, "synthetic_model_count": 1, "durable_attempt_count": 1,
                      "recovered_original_reply": True, "revoked_browser_refused": True, "desktop_worker_retired": True,
                      "persisted_after_process_exit": True}, sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--service-child":
        _child(Connection(int(sys.argv[2])))
    else:
        run()
