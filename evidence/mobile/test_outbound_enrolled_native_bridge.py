"""A paired Chromium page and a spawned product Backend, joined only for this test.

Run from the repo root on Linux with OpenSSL, certutil, Python >=3.11, Playwright
and CHROME pointing at the disposable Chromium executable:
    export PYTHONPATH="$PWD" DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)"
    unshare -Urn sh -ec '
      python3 -B -S evidence/local-model/qwen_pinned_compare.py --prepare-loopback
      exec python3 -B -m unittest -v evidence.mobile.test_outbound_enrolled_native_bridge'

The browser uses the one-turn evidence UI, not an installed phone app. The
enrollment fixture's directory only mirrors the two synthetic thread headers;
it never owns the application database. No desktop object, Python lock or
message is sent down the control pipe. The spawned Backend owns the product
outbound runtime, mTLS client and turn writes. The local certificate provisioner, exact synthetic turn permission,
desktop approval clicks and model remain fixtures. Neither TLS leg leaves the
isolated namespace. This does not authenticate production devices, imply E2EE,
publish a service, run an installer, or prove real Safari/phone connectivity.
"""
from contextlib import closing, contextmanager
from dataclasses import replace
from hashlib import sha256
import multiprocessing
import os
from threading import Event, Thread, current_thread
from time import monotonic
import unittest
from uuid import uuid4

from playwright.sync_api import expect

from assistant_store import AssistantStore
from evidence.mobile import test_outbound_enrolled_durable_browser as joint
from evidence.mobile import test_outbound_enrolled_human_flow as human
from evidence.mobile import test_outbound_transport_acceptance as transport
from evidence.mobile.outbound_desktop_handoff_fixture import _database
from evidence.mobile.outbound_enrollment_fixture import WORK, isolated_enrollment
from evidence.mobile.outbound_enrollment_presentation import TITLE
from evidence.mobile.test_outbound_owner_process_ipc import _read, _write
from evidence.mobile.test_outbound_tls_roundtrip_browser import listeners_for
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import DesktopOutboundLaunch, select_local_outbound_workspace
from test_mobile_local_provider_composed import _ANSWER, _PRIVATE, _synthetic_provider
from test_mobile_outbound_runtime import request
from windows_launcher import Backend


class _EnrolledRelay(transport._Coordinator):
    """Translate the app's three mTLS calls to one enrolled fixture slot.

    Only the pinned client can supply a desktop generation. Pin it once;
    recheck the exact native browser grant at every poll and final acceptance.
    No model callback, database write or network wait under the enrollment lock.
    """
    def __init__(self, keys, identity, phone):
        joint.verify_namespace()
        with identity._lock, identity._live() as relay:
            if relay is None or relay.scope.device != phone.device_id:
                raise AssertionError("missing selected phone")
            self.slot = relay
            self.authority = identity._authority
        self.identity = identity
        self.peer = DesktopOutboundPeer("deployment-test", "desktop-test", phone.device_id, uuid4().hex)
        self.generation = None
        self.alter = False
        self.received, self.accepted = Event(), Event()
        super().__init__(keys)

    def exchange(self, path, message):
        self.requests.append(path)
        if path == transport._PUBLISH:
            # Bytes have left the desktop, not necessarily reached the phone.
            self.received.set()
            if not self.release.wait(5):
                raise AssertionError("publication barrier timed out")
        with self.identity._lock, self.identity._live(self.authority) as live:
            if live is not self.slot:
                return None
            scope = message["scope"]
            slot = live.scope
            expected = dict(deployment=self.peer.deployment, desktop=self.peer.desktop,
                            device=slot.device, session=self.peer.session, workspace=slot.workspace,
                            thread_id=slot.thread, generation=self.generation or scope["generation"])
            if scope != expected:
                raise AssertionError("desktop polled a different route")
            if path == transport._POLL and message == {"scope": expected}:
                if self.generation is None:
                    if live.apply(WORK + "connect", {})[0] != 200:
                        return None
                    self.generation = scope["generation"]
                status, poll = live.apply(WORK + "poll", {})
                if status != 200:
                    return None
                if poll["state"] == "empty":
                    return dict(scope=scope, state="idle")
                prompt = poll["text"] + ("!" if self.alter else "")
                return dict(scope=scope, state="delivery", operation_id=slot.turn, prompt=prompt,
                            send_allowed=True, original_reply_allowed=True)
            base = dict(scope=expected, operation_id=slot.turn)
            if path == transport._READY and message == base:
                # The product wire has no separate saved/begin messages.
                # Keep the UI unconfirmed until the desktop reports readiness
                # to publish a completed reply; never infer a save on poll.
                for phase in ("saved", "begin"):
                    if live.apply(WORK + phase, {})[0] != 200:
                        return None
                return dict(base, state="ready", original_reply_allowed=True)
            if path == transport._PUBLISH and message == dict(base, reply=_ANSWER):
                if live.apply(WORK + "finish", {"text": message["reply"]})[0] == 200:
                    self.accepted.set()
                    return dict(base, state="accepted")
                return None
            raise AssertionError("unexpected desktop envelope")


def _host(control, keys, physical, peer, slot, prompt_digest, tls_port, provider):
    joint.verify_namespace()
    path, dev, ino = physical
    info = path.stat()
    if (info.st_dev, info.st_ino) != (dev, ino) or peer.device != slot.device:
        raise AssertionError("wrong workspace or phone")
    der = transport._der(keys / "primary.pem")
    pin = OutboundIdentityPin(peer, slot.workspace, transport._ORIGIN, sha256(der).hexdigest(), port=tls_port)
    channel = AuthenticatedChannel(replace(peer), slot.workspace, transport._ORIGIN, monotonic() + 90., der, port=tls_port)
    bound = bind_outbound_identity(enabled=True, expected=pin, channel=channel)

    workers = set()

    def verify(route, operation, text):
        workers.add(current_thread())
        # Exact out-of-band test permission, not a production identity issuer.
        return (route.peer is bound.peer and route.workspace == slot.workspace and route.thread_id == slot.thread
                and operation == slot.turn and sha256(text.encode()).digest() == prompt_digest)

    wire = open_loopback_desktop_https(enabled=True, identity=bound, channel=channel, port=tls_port,
        ca_pem=(keys / "server.pem").read_text("ascii"), certfile=str(keys / "desktop.pem"),
        keyfile=str(keys / "desktop.key"), verify_delivery=verify)
    launch = select_local_outbound_workspace(
        enabled=True, launch=DesktopOutboundLaunch(slot.workspace, bound.peer, wire.endpoint, wire, "synthetic", provider),
        db=path, thread_id=slot.thread, confirmed_thread_id=slot.thread)
    with control, closing(Backend(path, 0, desktop_outbound=launch)) as backend:
        port = backend.start()
        owner = backend.desktop_outbound_owner
        review = owner.prepare_review(slot.thread)
        if (owner.state(review) != "pending" or review.thread_label != TITLE
                or review.peer.device != slot.device or review.workspace != slot.workspace
                or review.coordinator != f"{transport._HOST}:{tls_port}"):
            raise AssertionError("desktop review mismatch")
        _write(control, [os.getpid(), port])
        if _read(control) != "approve" or not owner.approve(review, confirmed=True):
            raise AssertionError("desktop owner did not approve")
        while True:
            cmd = _read(control, timeout=20)
            if cmd == "close":
                return
            if cmd == "retire-identity":
                # No status read or owner.revoke(): either could mask a
                # missing independent identity check at the SQLite boundary.
                bound.revoke()
                _write(control, "retired")
                continue
            if cmd == "drain":
                worker, = workers
                worker.join(5)
                if worker.is_alive():
                    raise AssertionError("desktop worker did not drain")
            elif cmd == "ended":
                transport._ended(owner, review)
            elif cmd == "revoke":
                owner.revoke(review)
            else:
                raise AssertionError("unknown fixture control")
            _write(control, owner.state(review))


class EnrolledNativeBridge(joint.DurableHarness, unittest.TestCase):
    # Reuse real invitation, short-code, expiry, status and route checks,
    # but not the old PinnedWorker or its independent write implementation.
    ui = human.HumanFlow.ui
    condition = human.HumanFlow.condition
    state = human.HumanFlow.state
    pairing_controls = human.HumanFlow.pairing_controls
    absent_conversation = human.HumanFlow.absent_conversation

    def mount(self):
        self.keys = self.root / "native"
        self.keys.mkdir()
        transport._certificates(self.keys)
        room = self.root / "pairing"
        room.mkdir()
        return self.enterContext(isolated_enrollment(
            enabled=True, room=room, certificate=self.cert, key=self.server_key,
            client_ca=self.keys / "client.pem", desktop_certificate=self.keys / "desktop.pem",
            presentation=True))

    def setUp(self):
        super().setUp()
        self.context, self.page_a, self.traffic, dropped = self.ui(390)
        self.addCleanup(self.assertEqual, dropped, [])
        self.phone_a, = self.pairing_controls(self.page_a)
        _, self.page_b, _, other = self.ui(320)
        self.addCleanup(self.assertEqual, other, [])
        second, = (p for p in self.pairing_controls(self.page_b) if p != self.phone_a)
        for phone in (second, self.phone_a):
            self.assertTrue(self.identity.share(self.owner, phone, self.identity.thread, confirmed=True))
        self.assertTrue(self.identity.grant(self.owner, self.phone_a, self.identity.thread, confirmed=True))
        self.state(self.page_a, "正在等待电脑连接，未排队发送。")
        # The real Backend must exclusively own its workspace lock. Do not
        # transfer the broker's DB or sidecar, alter locks or start a second
        # Workbench on that path. Only exact synthetic id/title pairs match.
        with closing(AssistantStore(self.root / "app.sqlite")) as app:
            with app._tx(True):
                for row in self.store.threads():
                    app._insert("threads", **row)
            app.save_memory(_PRIVATE[0])
            app.append(self.other, "user", _PRIVATE[3])
            self.physical = _database(app)
            self.assertNotEqual(self.physical[1:], _database(self.store)[1:])
        (self.root / "app.sqlite").chmod(0o600)
        self.turn = self.identity.turn
        self.message = "合成行程：" + uuid4().hex
        self.relay = self.enterContext(_EnrolledRelay(self.keys, self.identity, self.phone_a))
        runner = Thread(target=self.relay.serve_forever, args=(.02,), daemon=True)
        runner.start()
        self.addCleanup(self.assertEqual, self.relay.errors, [])
        self.addCleanup(runner.join, 5)
        self.addCleanup(self.relay.shutdown)
        self.entered, self.resume = Event(), Event()

        def respond(_request):
            self.entered.set()
            return 200 if self.resume.wait(6) else 503

        self.provider, self.calls = self.enterContext(_synthetic_provider(respond))

    @contextmanager
    def desktop_process(self):
        context = multiprocessing.get_context("spawn")
        local, remote = context.Pipe()
        args = (remote, self.keys, self.physical, self.relay.peer, self.relay.slot.scope,
                sha256(self.message.encode()).digest(), self.relay.server_port, self.provider)
        with local, remote, closing(context.Process(target=_host, args=args)) as child:
            child.start()
            remote.close()
            try:
                pid, self.port = _read(local)
                self.assertEqual(pid, child.pid)
                self.assertNotEqual(pid, os.getpid())
                self.assertEqual(listeners_for(pid), [f"0100007F:{self.port:04X}"])
                self.assertEqual(self.relay.connections, [])
                _write(local, "approve")
                self.state(self.page_a, "电脑已连接，可以发送。")
                self.page_a.get_by_role("textbox", name="发给电脑").fill(self.message)
                with self.page_a.expect_response(self.phone.origin + SEND_ROUTE, timeout=5000) as sent:
                    self.page_a.get_by_role("button", name="发送到这条会话").tap()
                self.assertEqual(sent.value.status, 200)
                yield local
                self.absent_conversation(self.page_b)
                self.assertEqual(self.retained(), ([], [], []), "enrollment fixture wrote application data")
                self.assertEqual(self.traffic.count(("POST", SEND_ROUTE)), 1)
            finally:
                self.resume.set()
                self.relay.release.set()
                if child.is_alive():
                    try:
                        _write(local, "close")
                    except BrokenPipeError:
                        pass
                child.join(5)
                if child.is_alive():
                    child.terminate()
                    child.join(3)
            self.assertEqual(child.exitcode, 0)

    def history(self, port, *, has_reply=True):
        expected = [self.message, _ANSWER] if has_reply else []
        for thread, texts in [(self.identity.thread, expected), (self.other, [_PRIVATE[3]])]:
            status, row = request(port, "/api/assistant/threads/" + thread)
            self.assertEqual(status, 200)
            self.assertEqual([m["text"] for m in row["messages"]], texts)
        self.assertEqual([data["messages"][1:] for _, data in self.calls()],
                         [[{"role": "user", "content": self.message}]] if has_reply else [])

    def test_offline_phone_recovers_without_resending_and_reopen_keeps_exact_turn(self):
        with self.desktop_process() as local:
            self.assertTrue(self.entered.wait(5))
            self.context.set_offline(True)
            self.state(self.page_a, "没能确认电脑的状态，未自动发送。可稍后检查。")
            self.resume.set()
            self.assertTrue(self.relay.accepted.wait(5))
            self.history(self.port)
            expect(self.page_a.locator("#reply")).to_have_text("")
            self.context.set_offline(False)
            self.state(self.page_a, "已收到电脑回执。")
            expect(self.page_a.locator("#reply")).to_have_text(_ANSWER)
            self.assertEqual(self.traffic.count(("POST", REPLY_ROUTE)), 1)
            self.assertEqual(self.relay.requests.count(transport._PUBLISH), 1)
            _write(local, "revoke")
            self.assertEqual(_read(local), "ended")
        with closing(Backend(self.physical[0], 0)) as restarted:
            self.history(restarted.start())
            self.assertIsNone(restarted.desktop_outbound_owner)
        with closing(AssistantStore(self.physical[0])) as reopened:
            self.assertEqual(_database(reopened), self.physical)
            self.assertEqual(self.retained(reopened), (
                [("user", self.message), ("assistant", _ANSWER)], [(self.turn, "complete", 1)], [(self.turn,)]))

    def test_unpair_after_handoff_prevents_coordinator_acceptance_and_phone_read(self):
        self.relay.release.clear()
        self.resume.set()
        with self.desktop_process() as local:
            self.assertTrue(self.relay.received.wait(5))
            self.history(self.port)
            self.assertTrue(self.identity.revoke(self.owner, self.phone_a, self.identity.thread,
                                                 confirmed=True, unpair=True))
            self.relay.release.set()
            _write(local, "ended")
            self.assertEqual(_read(local), "ended")
            self.state(self.page_a, "续聊权限已取消或过期。此页的草稿与回复已清除。")
            self.absent_conversation(self.page_a)
            self.assertFalse(self.relay.accepted.is_set())
            self.assertNotIn(("POST", REPLY_ROUTE), self.traffic)
            self.assertEqual(self.relay.requests.count(transport._PUBLISH), 1)

    def test_identity_retired_during_inference_fences_the_late_local_reply(self):
        with self.desktop_process() as local:
            self.assertTrue(self.entered.wait(5))
            _write(local, "retire-identity")
            self.assertEqual(_read(local), "retired")
            self.resume.set()
            _write(local, "drain")
            self.assertEqual(_read(local), "ended")
            status, state = request(self.port, "/api/assistant/threads/" + self.identity.thread)
            self.assertEqual(status, 200)
            self.assertEqual([m["text"] for m in state["messages"]], [self.message])
            self.assertNotIn(transport._READY, self.relay.requests)
            self.assertNotIn(transport._PUBLISH, self.relay.requests)
            self.assertTrue(self.identity.revoke(self.owner, self.phone_a, self.identity.thread,
                                                 confirmed=True, unpair=True))
            self.state(self.page_a, "续聊权限已取消或过期。此页的草稿与回复已清除。")
            self.absent_conversation(self.page_a)
        with closing(AssistantStore(self.physical[0])) as reopened:
            messages, turns, bindings = self.retained(reopened)
            self.assertEqual(messages, [("user", self.message)])
            self.assertEqual(len(turns), 1)
            self.assertEqual((turns[0][0], turns[0][2]), (self.turn, 1))
            self.assertNotEqual(turns[0][1], "complete")
            self.assertEqual(bindings, [(self.turn,)])
            self.assertEqual(len(self.calls()), 1)

    def test_prompt_substitution_after_real_send_is_rejected_before_inference(self):
        self.relay.alter = True
        self.resume.set()
        with self.desktop_process() as local:
            _write(local, "ended")
            self.assertEqual(_read(local), "ended")
            self.history(self.port, has_reply=False)
            with closing(AssistantStore(self.physical[0])) as app:
                self.assertEqual(self.retained(app), ([], [], []))
            self.assertNotIn(transport._READY, self.relay.requests)
            self.assertNotIn(transport._PUBLISH, self.relay.requests)
            expect(self.page_a.locator("#reply")).to_have_text("")
