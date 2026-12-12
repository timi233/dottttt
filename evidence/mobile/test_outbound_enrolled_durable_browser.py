"""Joint proof: native browser enrollment, pinned mTLS, and durable local turn.

Only sealed, disposable Linux loopback. The desktop worker has a separate
SQLite connection and real outbound TLS, but shares a process and native
authorization lock with the fixture. This is not a deployment, production
phone client, remote broker, or persisted enrollment/owner service.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
from hmac import compare_digest
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
from queue import Queue
import ssl
from threading import Event, Thread
import unittest

from assistant_store import AssistantStore
from evidence.mobile import test_outbound_enrollment_fixture as enrollment
from evidence.mobile.outbound_coordinator_fixture import Dispatch
from evidence.mobile.outbound_desktop_handoff_fixture import (
    FixtureApproval, _database, open_enrolled_adapter, open_enrolled_context_adapter, open_fixture_owner,
)
from evidence.mobile.outbound_enrollment_fixture import WORK, require_isolation
from mobile_model_context import MobileModelContext
from mobile_readonly_protocol import REDEEM_ROUTE


PROMPT = "合成接续验收：只处理现在选中的会话。"
ANSWER = "已在同一条合成会话保存回执。"
DENIED = (403, {"status": "denied"})


def verify_namespace():
    require_isolation()
    original = os.environ.get("DOT_TEST_PARENT_NETNS")
    if not original or original == os.readlink("/proc/self/ns/net"):
        raise RuntimeError("requires a separate disposable network namespace")
    if (Path("/proc/self/net/route").read_text().splitlines()[1:]
            or any(row.split()[-1] != "lo" for row in Path("/proc/self/net/ipv6_route").read_text().splitlines())):
        raise RuntimeError("unexpected non-loopback routes")


class PinnedWorker:
    def __init__(self, test, prompt, reply, provider=None, *, prior_user_texts=None):
        identity, desktop, store = test.identity, test.desktop, test.store
        cert, key = test.clients[0]
        leaf = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))
        pin = sha256(leaf).digest()
        self.trust = ssl.create_default_context(cafile=str(test.server_ca))
        self.trust.load_cert_chain(str(cert), str(key))
        self.port = desktop.server_port
        self.digest = sha256(prompt.encode()).digest()
        self.prompt, self.reply, self.provider = prompt, reply, provider
        self._consecutive = identity._consecutive_store is not None
        self._prior_user_texts = prior_user_texts
        self.physical = _database(store)
        self.events = Queue()
        self.poll, self.continue_provider, self.stop = Event(), Event(), Event()
        self.calls = 0
        self.worker = Thread(target=self._run, daemon=True)
        with identity._lock, identity._live() as relay:
            authority = identity._authority
            if (test.owner is not identity._owner or relay is None or authority is None
                    or relay.scope.thread != identity.thread or relay.scope.turn != identity.turn
                    or relay.scope.device != authority._device_id or not compare_digest(desktop.desktop, pin)):
                raise RuntimeError("need the real owner grant and leaf pin in the same fixture")
            self.scope = relay.scope
            self.epoch = authority._generation
            self.verified = sha256(b"durable-enrolled-evidence-v1\0" + pin + authority.origin_binding).digest()

        @contextmanager
        def hold():
            # Same enrollment's real sidecar transaction + grant. No reads
            # from a static credential, no lock survives provider or HTTPS.
            with identity._lock, identity._live(authority) as live:
                yield live is relay

        self.hold = hold

    def ask(self, operation, payload=None):
        # Actual literal-loopback TLS, verification on both ends. No old
        # synthetic identity header, browser credentials or borrowed proxy.
        packet = {} if payload is None else dict(payload)
        if self._consecutive:
            packet["operation_id"] = self.scope.turn
        body = json.dumps(packet, separators=(",", ":")).encode()
        with closing(HTTPSConnection("127.0.0.1", self.port, timeout=4, context=self.trust)) as client:
            client.request("POST", WORK + operation, body, {"Content-Type": "application/json"})
            with closing(client.getresponse()) as response:
                data = response.read(4097)
                if (len(data) > 4096 or response.getheader("Content-Type") != "application/json"
                        or response.getheader("Cache-Control") != "no-store"):
                    raise RuntimeError("invalid bounded desktop fixture response")
                return response.status, json.loads(data)

    def _provider(self, model_input):
        if self._prior_user_texts is not None:
            if type(model_input) is not MobileModelContext or not model_input.history:
                raise ValueError("enrolled evidence requires only the selected immutable model input")
            prompt = model_input.history[-1]["text"]
        else:
            prompt = model_input
        if prompt != self.prompt or self.calls:
            raise ValueError("unexpected fixture prompt or duplicate call")
        self.calls += 1
        self.events.put("provider-held")
        if not self.continue_provider.wait(12) or self.stop.is_set():
            return None
        return self.provider(model_input) if self.provider is not None else self.reply

    def _run(self):
        try:
            verify_namespace()
            with closing(AssistantStore(self.physical[0])) as store:
                if _database(store) != self.physical:
                    raise RuntimeError("worker attached to a different physical SQLite workspace")
                owner = object()
                gate = open_fixture_owner(enabled=True, store=store, scope=self.scope, owner_identity=owner,
                                          verified_fixture_owner=self.verified, prompt_sha256=self.digest)
                with self.hold() as live:
                    if not live:
                        raise RuntimeError("the exact enrollment is no longer active")
                    grant = gate.approve(owner, FixtureApproval(self.scope, self.digest, self.verified, self.epoch),
                                         confirmed=True)
                if open_enrolled_adapter(enabled=True, store=store, owner=gate, synthetic_provider=self._provider):
                    raise RuntimeError("missing native liveness fell back to the independent storage fixture")
                if self._prior_user_texts is None:
                    adapter = open_enrolled_adapter(enabled=True, store=store, owner=gate,
                                                    synthetic_provider=self._provider, hold_live=self.hold)
                else:
                    adapter = open_enrolled_context_adapter(
                        enabled=True, store=store, owner=gate, synthetic_provider=self._provider,
                        hold_live=self.hold, prior_user_texts=self._prior_user_texts)
                if adapter is None:
                    raise RuntimeError("could not attach the enrolled durable adapter")
                if self.ask("connect") != (200, {"state": "online"}):
                    raise RuntimeError("pinned TLS connect denied")
                self.events.put("desktop-connected")
                if not self.poll.wait(12) or self.stop.is_set():
                    return
                status, selected = self.ask("poll")
                if (status != 200 or set(selected) != {"state", "text"} or selected["state"] != "ready"
                        or selected["text"] != self.prompt):
                    raise RuntimeError("wrong outbound handoff")
                dispatch = Dispatch(object(), selected["text"])
                admitted = adapter.accept(grant, self.scope, dispatch)
                if admitted is None or admitted.ack.duplicate or admitted.ack.state != "saved_not_started":
                    raise RuntimeError("the worker did not obtain one durable admission")
                duplicate = adapter.accept(grant, self.scope, dispatch)
                if (duplicate is None or not duplicate.ack.duplicate
                        or duplicate.ack.state != "saved_not_started" or duplicate._fresh is not None):
                    raise RuntimeError("local replay returned more than a receipt")
                if (self.ask("saved") != (200, {"state": "saved"})
                        or self.ask("begin") != (200, {"state": "processing"})):
                    raise RuntimeError("the broker gate did not acknowledge the saved turn")
                state = adapter.run_fresh(grant, self.scope, dispatch.text, admitted._fresh)
                reply = adapter.read(grant, self.scope, dispatch.text) if state == "complete" else None
                status, body = self.ask("finish", {"text": reply})
                if (status, body) not in ((200, {"state": "finished"}), DENIED):
                    raise RuntimeError("invalid finish response")
                self.events.put(("finished", state, status, reply is not None))
                self.stop.wait(12)
                self.ask("disconnect")
        except Exception as problem:
            # Credentials, filesystem paths, peer replies and message bodies
            # must not escape into fixture errors.
            self.events.put(("worker-error", type(problem).__name__))

    def close(self):
        self.stop.set()
        self.poll.set()
        self.continue_provider.set()
        self.worker.join(9)
        if self.worker.is_alive():
            raise RuntimeError("the bounded joint fixture worker did not shut down")


class DurableHarness(enrollment.EnrollmentHarness):
    """Shared TLS/SQLite harness without inheriting a different test mode."""
    def setUp(self):
        verify_namespace()
        super().setUp()

    def enrolled(self, prompt=PROMPT):
        _, handset = self.page()
        _, spectator = self.page()
        phone = self.pair(handset)
        proof = self.grant(phone, handset)
        _, pending = self.claim(spectator)
        self.confirm(pending)
        self.assertTrue(self.post(spectator, REDEEM_ROUTE, {"claim": pending["claim"]})
                        == (200, {"state": "paired"}), "second independent session not established")
        second, = (candidate for candidate in self.identity.phones(self.owner) if candidate != phone)
        self.assertTrue(self.identity.share(self.owner, second, self.identity.thread, confirmed=True))
        self.denied(self.boot(spectator))
        self.denied(self.send(spectator, proof, body=prompt))
        self.denied(self.desk("connect", cert=1))  # Valid CA, distinct leaf.
        return handset, spectator, phone, proof

    def retained(self, store=None):
        store = self.store if store is None else store
        messages = [(row["role"], row["text"]) for row in store.history(self.identity.thread)]
        with store._tx():
            turns = [tuple(row) for row in store._db.execute(
                "SELECT id, state, attempts FROM assistant_turn_operations WHERE thread_id=?",
                (self.identity.thread,)).fetchall()]
            bindings = [tuple(row) for row in store._db.execute(
                "SELECT operation_id FROM assistant_mobile_turn_origins").fetchall()]
        return messages, turns, bindings

    def begin_once(self, enrolled, prompt=PROMPT, answer=ANSWER, provider=None):
        handset, spectator, _phone, proof = enrolled
        worker = PinnedWorker(self, prompt, answer, provider)
        worker.worker.start()
        self.addCleanup(worker.close)
        self.assertEqual(worker.events.get(timeout=8), "desktop-connected")
        self.assertEqual(self.retained(), ([], [], []))
        self.denied(self.send(spectator, proof, body=prompt))
        self.denied(self.send(handset, proof, thread=self.other, body=prompt))
        self.assertEqual(self.send(handset, proof, body=prompt), (200, {"state": "waiting", "desktop_online": True}))
        self.denied(self.desk("poll", cert=1))
        self.denied(self.desk("saved", cert=1))
        self.assertEqual(self.retained(), ([], [], []))
        self.assertEqual(worker.calls, 0)
        worker.poll.set()
        self.assertEqual(worker.events.get(timeout=8), "provider-held")
        self.assertEqual(self.retained(), ([("user", prompt)], [(self.identity.turn, "running", 1)],
                                           [(self.identity.turn,)]))
        self.assertEqual(self.send(handset, proof, body=prompt), (200, {"state": "processing", "desktop_online": True}))
        self.denied(self.read(spectator, proof, body=prompt))
        self.denied(self.read(handset, proof, body=prompt))
        return worker

    def assert_reopened(self, worker, expected):
        with closing(AssistantStore(worker.physical[0])) as reopened:
            self.assertTrue(_database(reopened) == worker.physical == _database(self.store),
                            "phone and desktop evidence did not share physical SQLite identity")
            self.assertEqual(self.retained(reopened), expected)
        self.assertEqual(self.store.history(self.other), [])
        with self.wb.lock:
            self.assertEqual(self.wb.db.execute("SELECT count(*) FROM workbench_tasks").fetchone()[0], 0)
        self.assertEqual(worker.calls, 1)

    def one_result(self, prompt, answer, *, provider=None, deadline=8):
        enrolled = self.enrolled(prompt)
        handset, spectator, phone, proof = enrolled
        worker = self.begin_once(enrolled, prompt, answer, provider)
        worker.continue_provider.set()
        self.assertEqual(worker.events.get(timeout=deadline), ("finished", "complete", 200, True))
        self.denied(self.read(spectator, proof, body=prompt))
        self.denied(self.read(handset, proof, body="有意替换的测试消息"))
        self.assertEqual(self.read(handset, proof, body=prompt), (200, {"state": "reply", "text": answer}))
        self.assertEqual(self.send(handset, proof, body=prompt), (200, {"state": "reply", "desktop_online": True}))
        self.assertTrue(self.identity.revoke(self.owner, phone, self.identity.thread, confirmed=True))
        self.denied(self.read(handset, proof, body=prompt))
        self.assert_reopened(worker, ([("user", prompt), ("assistant", answer)],
                                      [(self.identity.turn, "complete", 1)], [(self.identity.turn,)]))
        self.no_secrets_in_browser_storage(handset)
        self.no_secrets_in_browser_storage(spectator)


class AuthenticatedDurable(DurableHarness, unittest.TestCase):
    def test_approved_browser_and_pinned_worker_commit_one_durable_result(self):
        self.one_result(PROMPT, ANSWER)

    @unittest.skipUnless(os.environ.get("DOT_AUTHENTICATED_LOCAL_BUNDLE"),
                         "optional pinned local-model bundle, no downloads")
    def test_optional_one_real_model_result_over_the_same_enrolled_path(self):
        from types import MappingProxyType

        from evidence.mobile import first_party_outbound_real_replay as real
        from mobile_loopback_text_provider import LoopbackMobileTextProvider
        from mobile_model_context import MobileModelContext

        # The prior launcher checks bundle/extracted runtime hashes, starts
        # the pinned binary offline, and checks its exact loopback listener.
        # It does not reuse the prior, unauthenticated transport flow.
        real._verify_network()
        self.temp = self.root
        assets = Path(os.environ["DOT_AUTHENTICATED_LOCAL_BUNDLE"]).resolve(strict=True)
        model_port, log, _ = real.launch(assets, self)
        self.assertEqual(real.provider_log(log), (True, []))
        model = LoopbackMobileTextProvider(real.ALIAS, model_port, enabled=True, timeout_seconds=real.EXEC_LIMIT)

        def provider(text):
            return model(MobileModelContext((MappingProxyType({"role": "user", "text": text}),)))

        self.one_result(real.PROMPT, real.EXPECTED, provider=provider, deadline=real.EXEC_LIMIT + 4)
        self.assertEqual(real.provider_log(log), (True, [200]), "expected exactly one genuine inference request")

    def test_native_revocation_during_provider_blocks_durable_completion_and_browser_result(self):
        enrolled = self.enrolled()
        handset, spectator, phone, proof = enrolled
        worker = self.begin_once(enrolled)
        self.assertTrue(self.identity.revoke(self.owner, phone, self.identity.thread, confirmed=True))
        self.denied(self.read(handset, proof, body=PROMPT))
        worker.continue_provider.set()
        self.assertEqual(worker.events.get(timeout=8), ("finished", None, 403, False))
        self.denied(self.read(handset, proof, body=PROMPT))
        self.denied(self.read(spectator, proof, body=PROMPT))
        self.denied(self.send(handset, proof, body=PROMPT))
        self.assert_reopened(worker, ([("user", PROMPT)], [(self.identity.turn, "running", 1)],
                                      [(self.identity.turn,)]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
