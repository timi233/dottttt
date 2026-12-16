"""Exercise the explicit operator entry and the stock phone browser on loopback.

Uses a fresh synthetic workspace and isolated trust fixtures only. Browser
pairing, pending request, native exact review, one synthetic model response,
same-thread persistence, guarded read and revoke go through the actual
operator entry. Coordinator and desktop share one process for the owner
stage; this does not attest cross-process launch, physical devices or release.

Use the namespace command from run_standalone_coordinator_acceptance with
this as the final script. Supply a preinstalled Chromium; no download.
"""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from multiprocessing import Pipe
from multiprocessing.connection import Connection
import os
import sqlite3
from pathlib import Path
from shutil import which
from subprocess import DEVNULL, Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from assistant_store import AssistantStore, TURN_ID
from evidence.mobile import run_standalone_coordinator_acceptance as prior
from evidence.mobile.test_outbound_owner_process_ipc import _isolated, _model, _answer
from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate
from mobile_coordinator_phone import ACK_ROUTE, open_coordinator_phone_adapter
from mobile_coordinator_operator import OperatorTLS, LoopbackOperatorSettings, open_loopback_operator
from mobile_coordinator_proposals import open_quarantined_operations
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER
from mobile_native_operation_authority import open_native_operation_authority
from mobile_operator_review_cli import review_operation
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import DesktopOutboundLaunch, select_local_outbound_workspace
from mobile_pairing_owner import OwnerMobilePairing
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import MobileSessionStore
from windows_launcher import Backend


ensure = prior.ensure


class FixtureConsole:
    """Exercise the real operator review without logging even synthetic IDs."""
    def __init__(self, choice, review):
        self.choice, self.review, self.lines = choice, review, []

    def usable(self):
        return True

    def write(self, line):
        self.lines.append(line)

    def read(self):
        ensure(any(self.review.operation_id in line for line in self.lines), "review omitted exact operation")
        ensure(any(prior.PROMPT in line for line in self.lines), "review omitted exact full prompt")
        ensure(all(any(part in line for line in self.lines) for part in self.review.scope.values()),
               "operator did not see all exact scope labels")
        return self.choice


@contextmanager
def product(base, thread, model_port, db):
    base, db = Path(base), Path(db)
    registry = base / "registry"
    registry.mkdir(mode=0o700)
    pin = DesktopCertificatePin(prior.DEPLOYMENT, prior.DESKTOP, prior.WORKSPACE,
                                sha256(_der(base / "desktop.pem")).hexdigest())
    ensure(enroll_desktop_certificate(enabled=True, confirmed=True, directory=registry, expected=pin),
           "fixture must independently enroll its existing desktop certificate")
    def files(stem):
        return OperatorTLS(base / (stem + ".pem"), base / (stem + ".key"))
    settings = LoopbackOperatorSettings(
        workspace_directory=db.parent, thread_id=thread, enrollment_directory=registry,
        desktop_pin=pin, coordinator_name=prior.HOST,
        coordinator_sha256=sha256(_der(base / "primary.pem")).hexdigest(),
        coordinator_tls=files("primary"), desktop_tls=files("desktop"), phone_tls=files("fixture"),
        desktop_client_ca=base / "client.pem", coordinator_server_ca=base / "server.pem",
        model_name=prior.MODEL, model_port=model_port)
    with open_loopback_operator(enabled=True, confirmed=True, settings=settings) as owner:
        review = selected = None
        def control(action, data):
            nonlocal review, selected
            if action == "invite":
                return owner.invite(confirmed=data is True).secret
            if action == "comparison":
                return owner.pairing_view().comparison.code
            if action == "confirm_pair":
                return owner.confirm_pair(owner.pairing_view().comparison, data)
            if action == "stage":
                selected, = owner.pairing_view().phones
                review = owner.prepare_desktop(selected, confirmed=data is True)
                ensure(review is not None and owner.desktop_state(review) == "pending",
                       "product typed entry did not stage the exact live paired phone")
                return owner.desktop_port
            if action == "approve_scope":
                return owner.approve_desktop(review, confirmed=data is True)
            if action == "review_pending":
                class Terminal:
                    def __init__(self):
                        self.lines = []
                    def usable(self):
                        return True
                    def write(self, line):
                        self.lines.append(line)
                    def read(self):
                        ensure(any(prior.PROMPT in line for line in self.lines), "console did not show exact browser text")
                        return data
                return owner.review_next(_terminal=Terminal()) == "queued"
            if action == "reply_ready":
                # Evidence-only observer: no write, no release, no model action.
                service = owner._service
                return service._box is not None and service._box.status(service._ref, data) == "reply"
            if action == "revoke":
                return owner.revoke_phone(selected, confirmed=data is True)
            raise AssertionError("unknown product evidence control action")
        yield {"origin": owner.phone_origin}, control


def tree_state(db, thread, _other, op, done):
    with closing(sqlite3.connect(Path(db).as_uri() + "?mode=ro", uri=True)) as store:
        messages = store.execute("SELECT role,text FROM assistant_messages WHERE thread_id=? ORDER BY rowid", (thread,)).fetchall()
        turns = store.execute("SELECT id,state FROM assistant_turn_operations WHERE thread_id=?", (thread,)).fetchall()
    ensure(messages == ([("user", prior.PROMPT), ("assistant", _answer(1))] if done else []),
           "durable thread mismatch")
    ensure(turns == ([(op, "complete")] if done else []), "durable operation mismatch")


def service_child(pipe):
    with closing(pipe):
        ensure(_isolated(), "a sealed loopback-only namespace is required")
        phase = "start"
        try:
            args = prior.receive(pipe, "start")["args"]
            with product(*args) as (data, control):
                prior._send(pipe, {"phase": "ready", "pid": os.getpid(), "data": data})
                while pipe.poll(25):
                    event = prior.receive(pipe, "command", timeout=0)
                    phase = event["action"]
                    if phase == "stop":
                        break
                    prior._send(pipe, {"phase": "done", "data": control(phase, event.get("data"))})
            prior._send(pipe, {"phase": "stopped"})
        except BaseException as error:
            # Only fixed labels: never leak console output, invitation or grants.
            kind = type(error).__name__
            if kind not in {"TypeError", "AttributeError", "AssertionError", "ValueError", "ImportError", "IndexError"}:
                kind = "runtime_error"
            prior._send(pipe, {"phase": "failed", "step": phase, "kind": kind})


class Control(prior.OwnerControl):
    def step(self, action, data=None):
        prior._send(self.pipe, {"phase": "command", "action": action, "data": data})
        ensure(self.pipe.poll(6), "controlled owner process timed out")
        result = json.loads(self.pipe.recv_bytes(prior.LIMIT))
        if result.get("phase") != "done":
            # Action came from this fixed local harness. Error type was sanitized in child.
            raise AssertionError(f"owner step {action} failed ({result.get('kind', 'no_result')})")
        return result["data"]


@contextmanager
def launch_product(base, thread, model_port, db):
    parent, child = Pipe()
    with closing(parent), closing(child):
        proc = Popen(["/usr/bin/python3", "-B", __file__, "--owner-child", str(child.fileno())],
                     pass_fds=(child.fileno(),), stdin=DEVNULL, stdout=DEVNULL)
        child.close()
        try:
            prior._send(parent, {"phase": "start", "args": [str(base), thread, model_port, str(db)]})
            ready = prior.receive(parent, "ready")
            ensure(ready["pid"] == proc.pid != os.getpid(), "product proof process did not separate from controller")
            yield Control(proc, parent, ready["data"])
        finally:
            if proc.poll() is None:
                try:
                    prior._send(parent, {"phase": "command", "action": "stop"})
                    proc.wait(timeout=5)
                except (BrokenPipeError, TimeoutExpired):
                    proc.kill()
                    proc.wait(timeout=3)
            ensure(proc.returncode == 0, "operator process did not close cleanly")


def browser_flow(page, handle, db, thread, other, started, release, captured):
    from playwright.sync_api import Error as BrowserError, expect
    origin = handle.ready["origin"]
    ensure(origin.startswith("https://127.0.0.1:"), "actual product leaked a non-loopback browser route")
    page.set_default_timeout(5200)
    page.goto(origin + prior.PAIR_PAGE, wait_until="domcontentloaded")
    invite = handle.step("invite", True)
    try:
        page.locator("#invite").fill(invite)
        with page.expect_response(origin + CLAIM_ROUTE) as claim:
            page.locator("#claim-action").tap()
        ensure(claim.value.status == 200, "stock pairing claim failed")
        page.wait_for_function("/^\\d{6}$/.test(document.querySelector('#comparison-code').textContent)")
        code = page.locator("#comparison-code").text_content()
    except BrowserError:
        raise AssertionError("stock phone pair did not show a comparison") from None
    ensure(handle.step("comparison") == code and handle.step("confirm_pair", code), "owner comparison denied")
    code = invite = None
    with page.expect_response(origin + REDEEM_ROUTE) as redeemed:
        page.locator("#redeem-action").tap()
    ensure(redeemed.value.status == 200, "stock phone pair did not redeem")
    page.wait_for_url(origin + prior.CHAT_PAGE)

    def post(path, body, header, value):
        return page.evaluate("""async([path,body,head,token])=>{
          const response=await fetch(path,{method:'POST', mode:'same-origin', credentials:'same-origin',
            headers:{'Content-Type':'application/json',[head]:token},body:JSON.stringify(body)});
          return [response.status,await response.json()];
        }""", [path, body, header, value])

    def boot():
        return post(BOOTSTRAP_ROUTE, {}, BOOTSTRAP_HEADER, "v1")

    expect(page.locator("[data-el=draft]")).to_be_disabled()
    desktop_port = handle.step("stage", True)
    ensure(boot()[0] == 403, "staged but not approved desktop granted phone access")
    tree_state(db, thread, other, None, False)
    ensure(not captured() and handle.step("approve_scope", True), "approval was not explicit or inferred early")
    deadline = monotonic() + 4
    result = boot()
    while result[0] != 200 and monotonic() < deadline:
        page.wait_for_timeout(25)
        result = boot()
    ensure(result[0] == 200 and result[1]["thread_id"] == thread, "real staged scope did not become ready")
    authority = result[1]
    draft = page.locator("[data-el=draft]")
    until = monotonic() + 5
    while draft.is_disabled() and monotonic() < until:
        with page.expect_response(origin + BOOTSTRAP_ROUTE):
            page.locator("#connection-action").tap()
        page.wait_for_timeout(40)
    expect(draft).to_be_enabled()
    draft.fill(prior.PROMPT)
    with page.expect_response(origin + SEND_ROUTE) as sent:
        page.locator("[data-el=send]").tap()
    ensure(sent.value.status == 200 and sent.value.json() == {"state": "pending_review"},
           "stock composer did not submit exact pending-review status")
    posted = sent.value.request.post_data_json
    accepted = posted["operation_id"]
    ensure(TURN_ID.fullmatch(accepted) and posted["prompt"] == prior.PROMPT,
           "stock composer changed the proposed operation")
    expect(page.locator("[data-el=state]")).to_have_text("等待人工确认")
    with page.expect_response(origin + REPLY_ROUTE) as pending:
        page.locator("[data-el=check]").tap()
    ensure(pending.value.json() == {"state": "pending_review"}, "request escaped quarantine")
    tree_state(db, thread, other, None, False)
    ensure(not captured() and handle.step("review_pending", "APPROVE"), "model called before exact approval")
    ensure(started.wait(4), "one explicitly approved operation did not reach desktop")
    ensure(captured() == [[{"role": "user", "content": prior.PROMPT}]], "unexpected desktop context")
    release.set()
    deadline = monotonic() + 4
    while not handle.step("reply_ready", accepted) and monotonic() < deadline:
        page.wait_for_timeout(30)
    with page.expect_response(origin + REPLY_ROUTE) as replied, page.expect_response(origin + ACK_ROUTE) as ack:
        page.locator("[data-el=check]").tap()
    ensure(replied.value.status == 200 and ack.value.status == 200, "guarded read/ack did not complete")
    expect(page.locator("[data-el=reply]")).to_have_text(_answer(1))
    tree_state(db, thread, other, accepted, True)
    ensure(handle.step("revoke", True) and boot()[0] == 403, "exact scope did not retire")
    ensure(len(captured()) == 1, "stock browser triggered more than one operation")
    return accepted


def run():
    from evidence.mobile.test_mobile_browser_origin_contract import _make_tls_assets
    from playwright.sync_api import sync_playwright
    ensure(_isolated(), "requires a fresh isolated loopback-only namespace")
    chrome = os.environ.get("CHROME") or which("chromium")
    ensure(chrome and Path(chrome).is_absolute() and os.access(chrome, os.X_OK), "cached Chromium not found; no download")
    with TemporaryDirectory(prefix="dot-native-staging-evidence-") as root:
        base = Path(root)
        with ExitStack() as resources:
            _certificates(base)
            _, _, spki = _make_tls_assets(base)
            for key in base.glob("*.key"):
                key.chmod(0o600)
            app = base / "app"
            app.mkdir(mode=0o700)
            db = app / "app.sqlite"
            with closing(AssistantStore(db)) as store:
                thread = store.new_thread("原始合成会话")["id"]
                other = None
            db.chmod(0o600)
            port, started, release, captured = resources.enter_context(_model())
            handle = resources.enter_context(launch_product(base, thread, port, db))
            pw = resources.enter_context(sync_playwright())
            home = base / "browser"
            home.mkdir(mode=0o700)
            browser = resources.enter_context(closing(pw.chromium.launch(executable_path=chrome,
                      env={"HOME": str(home), "XDG_CACHE_HOME": str(home), "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"},
                      args=["--disable-background-networking", "--disable-quic", "--proxy-server=direct://",
                            f"--ignore-certificate-errors-spki-list={spki}"])))
            context = resources.enter_context(closing(browser.new_context(viewport={"width": 390, "height": 844},
                                                      is_mobile=True, has_touch=True, service_workers="block")))
            try:
                op = browser_flow(context.new_page(), handle, db, thread, other, started, release, captured)
            finally:
                release.set()
        tree_state(db, thread, other, op, True)
    print(json.dumps(dict(typed_operator_entry=True, fresh_workspace=True, native_staging=True, explicit_operator_choices=True, pending_no_write=True,
                          synthetic_model_calls=1, durable_turns=1,
                          old_read_refused_after_revoke=True,
                          coordinator_and_desktop_co_resident=True,
                          stock_composer_send_verified=True, cross_process_native_activation_verified=False,
                          physical_device_verified=False, release_approved=False), sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--owner-child":
        service_child(Connection(int(sys.argv[2])))
    else:
        run()
