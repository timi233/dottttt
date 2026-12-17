"""Separate real native pilot processes, one persistent synthetic workspace.

Both are explicitly launched local test owners of the same loopback service.
No installed launchers, external credentials, device, network, or inference.
The only provider server sends a fixed fixture response or holds a pending
operation so process shutdown can be observed without an automatic replay.
"""
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from queue import Queue
from select import select
import socket
import sqlite3
from subprocess import PIPE, Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace

from assistant_store import AssistantStore
from evidence.mobile.enrolled_text_evidence_fixture import (
    CURRENT_MOBILE_OPERATION, CURRENT_TEXT, SELECTED_TITLE,
    seeded_desktop, snapshot, verify_current_only_execution_input,
)
from evidence.mobile.run_enrolled_joined_egress_race import HANDSET_HOST
from evidence.mobile.run_enrolled_pairing_confirm_wire import check, decode_complete, fixture_certs
from evidence.mobile.run_enrolled_pairing_provisional_wire import tls_client, tls_server
from evidence.mobile.run_enrolled_text_pre_send_control import fresh_request
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.test_outbound_transport_acceptance import _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate, open_desktop_verifier
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import (
    CONFIRM_ROUTE, ENROLLED_BOOTSTRAP_HEADER, ENROLLED_BOOTSTRAP_ROUTE, open_enrolled_pairing,
)
from mobile_enrolled_pairing_listener import open_enrolled_pairing_listener
from mobile_enrolled_phone_identity import (
    EnrolledPhonePin, approve_enrolled_phone_listener, bind_enrolled_phone_sni,
    enroll_phone_certificate, open_enrolled_phone_verifier,
)
from mobile_enrolled_text import REPLY_ROUTE, SEND_ROUTE, TEXT_HEADER, open_enrolled_text_channel
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE, TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore
from server import Workbench


_MODULE = "evidence.mobile.run_enrolled_text_restart_lifetimes"
_ANSWER = "合成回执 · 跨完整进程重启核对"
_PENDING = "手机本轮尚未回复 · synthetic restart pending"
_PENDING_OP = "fd7af81d-4fbe-4ddd-bc81-a818dffd3a60"
_AFTER_RESTART = "重新配对后的新消息 · synthetic new turn"
_AFTER_RESTART_OP = "dbd62bb8-59f4-48e0-a408-34e299fabb7a"
_AFTER_RESTART_ANSWER = "合成回执 · 重新配对后新消息"
_PROBE_MODEL = "synthetic-restart-deterministic-response"
_HANDSET = "d32b12efd7174f81b53931e1838cb80a"


def _digest_cert(path):
    return sha256(_der(path)).hexdigest()


def _reply_control(value):
    print(json.dumps(value, ensure_ascii=True, separators=(",", ":")), flush=True)


def _part(stack, root, listener, model_port, *, first):
    assets = root / "certs"
    port = listener.getsockname()[1]
    endpoint = TrustedMobileEndpoint(f"https://{HANDSET_HOST}:{port}")
    desk = DesktopCertificatePin("fixture", "desktop", "workspace", _digest_cert(assets / "desktop.pem"))
    phone = EnrolledPhonePin(desk.deployment, desk.desktop, desk.workspace, _HANDSET, endpoint.origin,
                             _digest_cert(assets / "phone-client.pem"), _digest_cert(assets / "phone-root.pem"))
    pri = tls_server(assets, "phone-server", "phone-root")
    desk_context = tls_server(assets, "primary", "client")
    check(bind_enrolled_phone_sni(enabled=True, confirmed=True, expected=phone, tls_context=pri),
          "exact synthetic listener SNI setup denied")
    phone_profile = approve_enrolled_phone_listener(enabled=True, confirmed=True, expected=phone,
              tls_context=pri, desktop_issuer_sha256=_digest_cert(assets / "client.pem"))
    check(phone_profile is not None, "native reviewed handset trust unavailable")
    phone_db, desk_db = root / "handset", root / "desktop"
    if first:
        check(enroll_phone_certificate(enabled=True, confirmed=True, directory=phone_db, expected=phone)
              and enroll_desktop_certificate(enabled=True, confirmed=True, directory=desk_db, expected=desk),
              "private synthetic enrollment failed")
    trusted_phone = open_enrolled_phone_verifier(enabled=True, directory=phone_db, listener=phone_profile)
    trusted_desk = open_desktop_verifier(enabled=True, directory=desk_db, expected=desk, tls_context=desk_context)
    check(trusted_phone is not None and trusted_desk is not None, "durable enrolled certificates not rediscovered")

    app_db = root / "app" / "native.sqlite"
    if first:
        app, work, before = stack.enter_context(seeded_desktop(app_db))
        selected = before.selected
    else:
        app = stack.enter_context(closing(AssistantStore(app_db)))
        work = stack.enter_context(closing(Workbench(app_db)))
        exact = [row["id"] for row in app.threads() if row["title"] == SELECTED_TITLE]
        check(len(exact) == 1, "restarted app did not find exactly one old thread")
        selected = exact[0]
    options = dict(enabled=True, confirmed=True, endpoint=endpoint, phone_verifier=trusted_phone,
                   phone_listener=phone_profile, desktop_verifier=trusted_desk)
    first_path = root / "session" / "lifetime-a.sqlite"
    same_file_declined = None
    if not first:
        retired = MobileSessionStore(first_path, desk.workspace)
        same_file_declined = open_enrolled_pairing(**options, sessions=retired) is None
        check(same_file_declined, "retired one-use native pairing database reopened")
    sessions = MobileSessionStore(first_path if first else first_path.with_name("lifetime-b.sqlite"), desk.workspace)
    pairing = open_enrolled_pairing(**options, sessions=sessions)
    check(pairing is not None, "dedicated synthesized lifetime pairing store not opened")
    stack.callback(pairing.close)
    host = open_enrolled_pairing_listener(enabled=True, confirmed=True, listener=listener, pairing=pairing,
           fixed_port=port, trusted_name_binding=(HANDSET_HOST, ("127.0.0.1",)),
           probe_tls=tls_client(assets, "different"),
           expected_server_leaf_sha256=_digest_cert(assets / "phone-server.pem"),
           expected_server_issuer_sha256=_digest_cert(assets / "server.pem"))
    check(host is not None, "verified actual pilot listener did not mount")
    stack.callback(host.close)
    owner = open_enrolled_conversation_owner(enabled=True, confirmed=True, listener=host,
                                            assistant=app, workbench=work)
    check(owner is not None, "new native owner cannot open existing app")
    stack.callback(owner.close)
    worker = open_enrolled_text_channel(enabled=True, confirmed=True, owner=owner,
               local_model=LoopbackMobileTextProvider(_PROBE_MODEL, port=model_port, enabled=True, timeout_seconds=12))
    check(worker is not None, "explicit local pilot was not mounted")
    stack.callback(worker.close)
    _reply_control({"pid": os.getpid(), "selected": selected, "old_pair_store_declined": same_file_declined,
                    "private_enrollment_reopened": not first, "selected_phone": owner.phone() is not None})
    scope = permission = None
    for line in sys.stdin:
        command = json.loads(line)
        action = command["action"]
        if action == "invite":
            invitation = pairing.new_invitation(confirmed=True)
            check(invitation is not None, "normal native invitation unavailable")
            _reply_control({"invite": invitation.secret})
        elif action == "approve":
            shown = pairing.pending_comparison()
            check(shown is not None and pairing.approve(shown, command["code"], confirmed=True),
                  "native owner comparison did not match")
            _reply_control({"done": True})
        elif action == "share":
            native_phone = owner.phone()
            check(native_phone is not None, "native pair did not precede explicit share")
            shown = owner.review(native_phone, selected)
            scope = owner.grant(shown, confirmed=True)
            check(scope is not None and scope.thread == selected, "native share failed")
            _reply_control({"thread": selected, "expires": scope.expires})
        elif action == "allow":
            prior = worker._worker
            if prior is not None:
                prior.join(.4)  # test command observes an already-completed first run before re-enabling.
            permission = worker.allow_send(scope, confirmed=True)
            check(permission is not None, "second explicit SEND permission not granted")
            _reply_control({"expires": permission.expires})
        elif action == "withdraw":
            check(worker.revoke_send(permission, confirmed=True), "normal opt-in SEND withdrawal failed")
            _reply_control({"done": True})
        elif action == "close":
            check(worker.close() and host.close(), "normal shutdown did not verify retirement")
            _reply_control({"stopped": True})
            return
        else:
            raise AssertionError("unexpected synthetic native test control")


def _child(argv):
    check(_isolated(), "child allowed only inside the existing private test namespace")
    path, fd, port, first = argv
    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket(fileno=int(fd)))
        _part(stack, Path(path), listener, int(port), first=first == "true")


@contextmanager
def _pilot(root, log_path, model_port, fixed_port=None):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP) as selected:
        selected.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        selected.bind(("127.0.0.1", fixed_port or 0))
        selected.listen(5)
        port = selected.getsockname()[1]
        fd = selected.fileno()
        with log_path.open("w", encoding="utf-8") as log:
            child = Popen([sys.executable, "-BS", "-m", _MODULE, "_child", str(root), str(fd),
                           str(model_port), "true" if fixed_port is None else "false"],
                          stdin=PIPE, stdout=PIPE, stderr=log, pass_fds=(fd,),
                          encoding="utf-8", text=True, bufsize=1)
            selected.close()

            def read():
                ready, _, _ = select((child.stdout,), (), (), 8)
                check(bool(ready), "actual desktop process control deadline")
                line = child.stdout.readline()
                check(bool(line), "desktop pilot closed before normal response: " + log_path.read_text())
                return json.loads(line)

            def action(name, **fields):
                child.stdin.write(json.dumps(dict(action=name, **fields)) + "\n")
                child.stdin.flush()
                return read()

            try:
                started = read()
                check(child.pid == started["pid"] and child.poll() is None, "not an actual independent desktop role")
                yield SimpleNamespace(port=port, origin=f"https://{HANDSET_HOST}:{port}",
                          right=tls_client(root / "certs", "phone-client"), child=child,
                          action=action, started=started)
                check(child.poll() == 0, "native lifetime did not exit cleanly")
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=4)
                    except TimeoutExpired:
                        child.kill()
                        child.wait(timeout=4)
                child.stdin.close()
                child.stdout.close()


@contextmanager
def _model_input_probe():
    observed = Queue(maxsize=8)
    parked = Event()
    release_pending = Event()
    request_count = []

    class FixtureProvider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.connection.settimeout(3)
            length = self.headers.get("Content-Length")
            check(length and length.isdecimal() and 1 <= int(length) <= 32768 and self.path == "/v1/chat/completions",
                  "unexpected synthetic local provider envelope")
            packet = json.loads(self.rfile.read(int(length)))
            request_count.append(True)
            observed.put_nowait(packet)
            prompt = packet["messages"][-1]["content"]
            if prompt == _PENDING:
                parked.set()
                release_pending.wait(8)
                # This last response is deliberately omitted; the first PID
                # exited while the admitted exact operation was in flight.
                self.send_response(503)
                result = b""
            else:
                check(prompt in (CURRENT_TEXT, _AFTER_RESTART), "unexpected authorized current prompt")
                self.send_response(200)
                result = json.dumps({"choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": (_ANSWER if prompt == CURRENT_TEXT else _AFTER_RESTART_ANSWER),
                }}]}, ensure_ascii=False).encode("utf-8")
            try:
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(result)))
                self.end_headers()
                if result:
                    self.wfile.write(result)
            except OSError:
                if prompt != _PENDING:
                    raise

    with HTTPServer(("127.0.0.1", 0), FixtureProvider) as service:
        player = Thread(target=service.serve_forever, kwargs={"poll_interval": .04}, daemon=True)
        player.start()
        try:
            yield SimpleNamespace(port=service.server_port, observed=observed, parked=parked,
                                  release=release_pending, count=request_count)
        finally:
            release_pending.set()
            service.shutdown()
            player.join(2)
            check(not player.is_alive(), "fixture provider did not stop")


def _pair(f):
    invite = f.action("invite")["invite"]
    claim = decode_complete(fresh_request(f, CLAIM_ROUTE, {"invite": invite}))
    check(claim is not None and claim[0] == 200, "ordinary mobile claim failed")
    check(f.action("approve", code=claim[1]["code"]) == {"done": True}, "native compare failed")
    redeemed = decode_complete(fresh_request(f, REDEEM_ROUTE, {"claim": claim[1]["claim"]}))
    attempt = claim[1]["attempt"]
    check(redeemed is not None and redeemed[:2] == (200, {"state": "provisional", "attempt": attempt}),
          "ordinary handset redeem not provisional")
    cookie = redeemed[2][b"set-cookie"].decode("ascii").split(";", 1)[0].split("=", 1)[1]
    confirm = decode_complete(fresh_request(f, CONFIRM_ROUTE, {"attempt": attempt}, cookie=cookie))
    check(confirm is not None and confirm[:2] == (200, {"state": "paired", "attempt": attempt}),
          "fresh same handset confirm failed")
    return cookie, attempt


def _boot(f, cookie):
    return fresh_request(f, ENROLLED_BOOTSTRAP_ROUTE, {},
                         header=(ENROLLED_BOOTSTRAP_HEADER, "v1"), cookie=cookie)


def _text(f, path, body, cookie):
    return fresh_request(f, path, body, header=(TEXT_HEADER, "v1"), cookie=cookie)


def _allow(f, cookie):
    granted = f.action("allow")
    ready = decode_complete(_text(f, REPLY_ROUTE, {}, cookie))
    check(ready is not None and ready[0] == 200 and set(ready[1]) == {"state", "expires_at", "grant"}
          and ready[1]["state"] == "send_ready" and ready[1]["expires_at"] == granted["expires"],
          "fresh independent SEND permission missing")
    return ready[1]["grant"]


def _share(f, cookie):
    native = f.action("share")
    ready = decode_complete(_boot(f, cookie))
    check(ready is not None and ready[:2] == (200, {"state": "scope_ready",
           "thread_id": native["thread"], "expires_at": native["expires"]}),
          "explicit native share did not bind the same thread")
    return native["thread"]


def _send(f, cookie, grant, operation, prompt, provider):
    accepted = decode_complete(_text(f, SEND_ROUTE, {"operation_id": operation, "text": prompt, "grant": grant}, cookie))
    check(accepted is not None and accepted[:2] == (200, {"state": "pending", "operation_id": operation}),
          "normal phone submission not durably admitted")
    payload = provider.observed.get(timeout=6)
    if prompt == CURRENT_TEXT:
        verify_current_only_execution_input(payload)
    else:
        check(payload["messages"][-1] == {"role": "user", "content": prompt} and len(payload["messages"]) == 2
              and payload["messages"][0]["role"] == "system", "new input included unrelated history")


def _reply_for(f, cookie, operation):
    return _text(f, REPLY_ROUTE, {"operation_id": operation}, cookie)


def _complete(f, cookie, operation=CURRENT_MOBILE_OPERATION, expected=_ANSWER):
    until = monotonic() + 5
    while monotonic() < until:
        received = decode_complete(_reply_for(f, cookie, operation))
        if received is not None and received[1]["state"] == "complete":
            check(received[:2] == (200, {"state": "complete", "operation_id": operation, "text": expected}),
                  "wrong answer or wrong original exact turn")
            return received[:2]
        sleep(.05)
    raise AssertionError("fixed original answer never reached real phone receiver")


def _two_turns(db, thread, pending_state="running"):
    state = snapshot(db)
    ops = {row["id"]: row for row in state["assistant_turn_operations"]}
    messages = {row["id"]: row for row in state["assistant_messages"]}
    a, p = ops[CURRENT_MOBILE_OPERATION], ops[_PENDING_OP]
    check(a["thread_id"] == p["thread_id"] == thread and a["attempts"] == p["attempts"] == 1
          and a["state"] == "complete" and p["state"] == pending_state and p["assistant_message_id"] is None
          and messages[a["assistant_message_id"]]["text"] == _ANSWER
          and messages[p["user_message_id"]]["text"] == _PENDING,
          "original completed/pending operations not both durable in selected conversation")
    return state


def verify():
    check(_isolated(), "private synthetic namespace required for both real desktop worker lifetimes")
    with TemporaryDirectory(prefix="dot-enrolled-native-two-lifetimes-") as temp, _model_input_probe() as demo:
        root = Path(temp)
        for name in ("certs", "app", "session", "handset", "desktop"):
            (root / name).mkdir(mode=0o700)
        fixture_certs(root / "certs")
        app_db = root / "app" / "native.sqlite"
        with _pilot(root, root / "a.stderr", demo.port) as a:
            check(a.started["selected_phone"] is False, "native fresh app boot inherited phone selection")
            previous_cookie, previous_attempt = _pair(a)
            selected = _share(a, previous_cookie)
            ready = _allow(a, previous_cookie)
            _send(a, previous_cookie, ready, CURRENT_MOBILE_OPERATION, CURRENT_TEXT, demo)
            _complete(a, previous_cookie)
            check(a.action("withdraw") == {"done": True}, "native completed-turn approval still active")
            ready_again = _allow(a, previous_cookie)
            check(ready_again != ready, "new explicit native SEND failed to create new scope selector")
            _send(a, previous_cookie, ready_again, _PENDING_OP, _PENDING, demo)
            check(demo.parked.wait(2), "actual pending HTTP request did not reach local provider")
            before = _two_turns(app_db, selected)
            check(len(demo.count) == 2 and demo.observed.empty(), "duplicate provider request before native shutdown")
            check(a.action("close") == {"stopped": True} and a.child.wait(timeout=5) == 0,
                  "first real desktop service did not exit cleanly")
        # Confirm native pairing teardown cleared credentials/permissions
        # without removing durable registration or the distinct app database.
        retired_path = root / "session" / "lifetime-a.sqlite"
        with closing(sqlite3.connect(retired_path.as_uri() + "?mode=ro", uri=True, timeout=0)) as retired:
            for table in ("mobile_device", "mobile_enrolled_chat_scope", "mobile_enrolled_text_permission"):
                check(retired.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,),
                      "old cleanly exited native lifetime left an active session grant")
            check(retired.execute("""SELECT device_id,session_digest,pending_until,attempt_id,csrf_digest
                                     FROM mobile_enrolled_binding WHERE one=1""").fetchone() == (None,) * 5,
                  "old one-use store retained a live pairing candidate")
        registries = tuple(root / folder / basename for folder, basename in (
            ("handset", "phone-enrollment.sqlite"), ("desktop", "desktop-enrollment.sqlite")))
        registry_fingerprints = tuple(sha256(path.read_bytes()).digest() for path in registries)
        demo.release.set()  # The older provider request remains unanswered when the old desktop exits.

        with _pilot(root, root / "b.stderr", demo.port, fixed_port=a.port) as b:
            check(b.started["pid"] != a.started["pid"] and b.started["selected"] == selected
                  and b.started["private_enrollment_reopened"] is True
                  and b.started["old_pair_store_declined"] is True and b.started["selected_phone"] is False,
                  "actual new desktop process did not retain only expected workspace/registered roles")
            check(_two_turns(app_db, selected) == before, "new app changed historical/old pending receipts in SQLite")
            check(_boot(b, previous_cookie) == b"" and _reply_for(b, previous_cookie, CURRENT_MOBILE_OPERATION) == b"",
                  "new native lifetime inherited previous handset cookie and share")
            fresh_cookie, fresh_attempt = _pair(b)
            check(fresh_cookie != previous_cookie and fresh_attempt != previous_attempt and _boot(b, fresh_cookie) == b"",
                  "same real enrolled credential reused prior phone share")
            check(_share(b, fresh_cookie) == selected, "explicit post-restart share did not choose persisted original")
            latest = _allow(b, fresh_cookie)
            check(latest not in (ready, ready_again), "new native SEND approval inherited generation")
            check(_reply_for(b, fresh_cookie, CURRENT_MOBILE_OPERATION) == b""
                  and _reply_for(b, fresh_cookie, _PENDING_OP) == b"",
                  "new pair/approval restored a previous-lifetime turn to phone")
            sleep(.35)
            check(len(demo.count) == 2 and demo.observed.empty()
                  and _two_turns(app_db, selected) == before, "desktop restart auto-executed old pending turn or changed history")
            _send(b, fresh_cookie, latest, _AFTER_RESTART_OP, _AFTER_RESTART, demo)
            new_reply = _complete(b, fresh_cookie, _AFTER_RESTART_OP, _AFTER_RESTART_ANSWER)
            repeated = decode_complete(_reply_for(b, fresh_cookie, _AFTER_RESTART_OP))
            check(repeated is not None and repeated[:2] == new_reply
                  and _reply_for(b, previous_cookie, _AFTER_RESTART_OP) == b""
                  and _reply_for(b, fresh_cookie, CURRENT_MOBILE_OPERATION) == b""
                  and _reply_for(b, fresh_cookie, _PENDING_OP) == b"",
                  "reconnect response was not confined to the exact operation and new pairing")
            after = _two_turns(app_db, selected, "superseded")
            for table, added in (("assistant_turn_operations", 1), ("assistant_messages", 2)):
                prior = {row["id"]: row for row in before[table]}
                now = {row["id"]: row for row in after[table]}
                if table == "assistant_turn_operations":
                    # The explicitly admitted newer message supersedes the
                    # interrupted attempt; restarting alone did not.
                    old = now[_PENDING_OP]
                    check(old["lease_until"] is None and old["updated_at"] >= prior[_PENDING_OP]["updated_at"],
                          "superseded operation retained an active lease")
                    prior[_PENDING_OP] = {**prior[_PENDING_OP], "state": "superseded",
                                          "lease_until": None, "updated_at": old["updated_at"]}
                check(len(now) == len(prior) + added and all(now.get(key) == row for key, row in prior.items()),
                      "new authorized turn altered prior persisted rows")
            operation = next(row for row in after["assistant_turn_operations"] if row["id"] == _AFTER_RESTART_OP)
            messages = {row["id"]: row for row in after["assistant_messages"]}
            check(operation["thread_id"] == selected and operation["attempts"] == 1
                  and operation["state"] == "complete"
                  and messages[operation["user_message_id"]]["text"] == _AFTER_RESTART
                  and messages[operation["assistant_message_id"]]["text"] == _AFTER_RESTART_ANSWER,
                  "fresh turn did not persist exactly once in the original selected conversation")
            check(b.action("close") == {"stopped": True} and b.child.wait(timeout=5) == 0,
                  "second real desktop service did not exit cleanly")
        check(len(demo.count) == 3 and demo.observed.empty() and _two_turns(app_db, selected, "superseded") == after,
              "retirement changed original completed/pending rows")
        check(tuple(sha256(path.read_bytes()).digest() for path in registries) == registry_fingerprints,
              "second process changed the previously trusted synthetic enrollment instead of reopening it")
    print(json.dumps({"real_native_processes": 2, "clean_exits_observed": 2,
            "app_historical_and_completed_reply_preserved": True,
            "old_pair_scope_and_send_authority_not_restored": True,
            "same_credential_can_pair_again_with_explicit_owner_confirmation": True,
            "durable_original_enrollment_files_unchanged": True,
            "retired_first_pair_store_has_no_active_session_or_scope": True,
            "old_reply_not_mobile_readable_in_new_pair": True,
            "unanswered_turn_persisted_without_reexecution": True,
            "actual_provider_inputs_before_restart": 2, "automatic_provider_inputs_after_restart": 0,
            "new_explicit_turn_after_restart": True, "new_provider_inputs_after_explicit_repair": 1,
            "old_pending_stored_state_before_new_turn": "running_without_result",
            "old_pending_stored_state_after_new_turn": "superseded_without_result",
            "model_inference": False, "physical_phone_or_installer": False}), flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "_child":
        _child(sys.argv[2:])
    elif len(sys.argv) == 1:
        verify()
    else:
        raise SystemExit("synthetic restart harness invocation accepted only for its explicit local child role")
