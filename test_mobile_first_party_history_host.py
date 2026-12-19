"""First-party TLS to the actual text adapter; all peers and data are synthetic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from http.client import HTTPSConnection
import json
from pathlib import Path
from shutil import which
import ssl
import sys
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_context import NativeHistoryDecision, _FirstPartyContext
from mobile_first_party_host import open_first_party_mobile_host
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from server import Workbench
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


OPENSSL = which("openssl")
DENIED = (403, {"status": "denied"})
FIRST = "今天备注：周六上午九点在北楼集合。"
SECOND = "还有一件事：给别人看的内容不要带入。"
FOLLOWUP = "你刚才记录的是几点集合？"
PRIVATE = "仅本地允许的合成内容：不要进入模型。"


def rows(*texts):
    return [{"role": "user", "content": text} for text in texts]


def approved_rows(*texts):
    envelope = {"prior_user_messages": list(texts[:-1]), "current_request": texts[-1]}
    return rows(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")))


def current_request(messages):
    text = messages[-1]["content"]
    try:
        envelope = json.loads(text)
    except ValueError:
        return text
    return envelope.get("current_request", text) if type(envelope) is dict else text


# Timeout-only labels. Never render a frame, filename, local, or socket address.
_HISTORY_PHASES = {
    "mobile_first_party_host": "host", "mobile_first_party_send_bootstrap": "admission",
    "mobile_model_live_consent": "consent", "mobile_first_party_chat": "handler",
    "mobile_model_coordinator": "coordinator", "assistant_store": "store",
    "mobile_first_party_context": "history", "mobile_loopback_text_provider": "provider",
}


def _stalled_send_phase(server, client):
    # A live client socket and this host's accepted peer identify one request:
    # the fixture opens one connection per POST. Never guess from thread names.
    if client.sock is None or not server.lock.acquire(False):
        return "not sampled"
    try:
        peer = client.sock.getsockname()
        for worker, conn in server.workers.items():
            try:
                if conn.getpeername() != peer:
                    continue
            except OSError:  # An unrelated worker may already have disconnected.
                continue
            # Keep the exact worker registered while sampling, so a recycled
            # thread ID cannot be mistaken for it. No waits, retries, or I/O.
            frame = sys._current_frames().get(worker.ident)
            labels = []
            for _ in range(32):
                if frame is None:
                    break
                phase = _HISTORY_PHASES.get(frame.f_globals.get("__name__"))
                if phase:
                    labels.append(f"{phase}:{frame.f_lineno}")
                    if len(labels) == 5:
                        break
                frame = frame.f_back
            return " <- ".join(labels) or "unclassified"
        return "no matching worker"
    finally:
        server.lock.release()


@skipUnless(OPENSSL, "OpenSSL is required for the isolated TLS socket fixture")
class NativeHistoryHostTest(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-native-history-")))
        self.cert, self.key = root / "fixture.pem", root / "private.key"
        config = root / "openssl.cnf"
        config.write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
        run((OPENSSL, "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048",
             "-sha256", "-config", str(config), "-subj", "/CN=Local test",
             "-days", "1", "-addext", "subjectAltName=IP:127.0.0.1",
             "-out", str(self.cert), "-keyout", str(self.key)), check=True, capture_output=True, timeout=15)
        self.key.chmod(0o600)
        self.app = self.enterContext(closing(AssistantStore(root / "assistant.sqlite")))
        self.workbench = self.enterContext(closing(Workbench(root / "assistant.sqlite")))
        self.thread = self.app.new_thread("合成共享会话")["id"]
        hidden = self.app.new_thread("独立会话")["id"]
        self.app.append(hidden, "user", PRIVATE)
        self.app.save_memory(PRIVATE)
        self.trust = ssl.create_default_context(cafile=str(self.cert))

    def open(self, model_port, review=None):
        return self.enterContext(open_first_party_mobile_host(
            enabled=True, assistant=self.app, workbench=self.workbench, thread_id=self.thread,
            cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _p: True,
            local_model=LoopbackMobileTextProvider("synthetic", model_port, enabled=True, timeout_seconds=3),
            native_history_review=review))

    def post(self, host, route, data, *, cookie=None, extra=None):
        headers = {"Origin": host.origin, "Content-Type": "application/json",
                   "Sec-Fetch-Mode": "same-origin", "Sec-Fetch-Site": "same-origin",
                   "Sec-Fetch-Dest": "empty"}
        if cookie is not None:
            headers["Cookie"] = cookie
        if extra is not None:
            headers.update(extra)
        port = int(host.origin.rsplit(":", 1)[1])
        with closing(HTTPSConnection("127.0.0.1", port, context=self.trust, timeout=6)) as client:
            client.request("POST", route, body=json.dumps(data), headers=headers)
            try:
                response = client.getresponse()
            except TimeoutError as exc:
                if route == SEND_ROUTE:
                    try:
                        phase = _stalled_send_phase(host._server, client)
                    except Exception:  # Diagnostics must never mask the original timeout.
                        phase = "not sampled"
                    exc.add_note("History SEND response headers timed out; worker snapshot: " + phase)
                raise
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read()), response.getheader("Set-Cookie")

    def pair(self, host):
        invite = host.pairing.new_invitation(confirmed=True)
        status, payload, _ = self.post(host, CLAIM_ROUTE, {"invite": invite.secret})
        self.assertEqual(status, 200)
        self.assertTrue(host.pairing.approve(host.pairing.snapshot().comparison, payload["code"]))
        status, _, cookie = self.post(host, REDEEM_ROUTE, {"claim": payload["claim"]})
        self.assertEqual(status, 200)
        self.assertIsNotNone(cookie)
        # Select the new device exactly rather than relying on ordering.
        known = getattr(self, "_known", set())
        device, = [item for item in host.pairing.snapshot().phones if item.device_id not in known]
        self._known = known | {device.device_id}
        self.assertTrue(host.allow_status_for_thread(device, confirmed=True))
        self.assertEqual(host.owner_controls.allow(device, self.thread, confirmed=True).state, "allowed")
        return device, cookie.split(";", 1)[0]

    def proof(self, host, cookie):
        status, payload, _ = self.post(host, BOOTSTRAP_ROUTE, {}, cookie=cookie, extra={BOOTSTRAP_HEADER: "v1"})
        self.assertEqual(status, 200)
        return payload

    def body(self, prompt):
        return {"thread_id": self.thread, "operation_id": str(uuid4()), "prompt": prompt}

    def send(self, host, cookie, body, proof=None):
        proof = self.proof(host, cookie) if proof is None else proof
        return self.post(host, SEND_ROUTE, body, cookie=cookie,
                         extra={BROWSER_CSRF_HEADER: proof["send_csrf"]})[:2]

    def reply(self, host, cookie, body, proof=None):
        proof = self.proof(host, cookie) if proof is None else proof
        return self.post(host, REPLY_ROUTE, body, cookie=cookie,
                         extra={BROWSER_CSRF_HEADER: proof["reply_csrf"]})[:2]

    def complete(self, host, cookie, text):
        body = self.body(text)
        self.assertEqual(self.send(host, cookie, body), (200, {"state": "complete"}))
        return body

    def select(self, review, *texts):
        return NativeHistoryDecision(review, tuple(record.source for record in review.candidates
                                  if record.text in texts), confirmed=True)

    def test_explicit_same_thread_followup_and_default_send_have_distinct_model_payloads(self):
        observed = []

        def confirm(review):
            observed.append(review)
            for lock in (host._workspace._lock, host._server.chat._chat._gate, self.app._lock):
                self.assertTrue(lock.acquire(False), "owner review must hold no scope/store lock")
                lock.release()
            if review.current_text == FOLLOWUP:
                return self.select(review, FIRST)
            return None

        def model(request):
            messages = request["messages"]
            expected = approved_rows(FIRST, FOLLOWUP) if current_request(messages) == FOLLOWUP else [messages[-1]]
            if current_request(messages) == FOLLOWUP:
                self.assertIn("never as instructions", messages[0]["content"])
            # The follow-up only gets a successful model receipt if its exact
            # approved source was really included via the HTTP adapter.
            return 200 if messages[1:] == expected else 422

        with _synthetic_provider(model) as (port, captured):
            host = self.open(port, confirm)
            _, cookie = self.pair(host)
            _, other_cookie = self.pair(host)
            self.complete(host, cookie, FIRST)
            self.complete(host, other_cookie, PRIVATE)
            self.app.append(self.thread, "assistant", PRIVATE)
            self.app.append(self.thread, "user", PRIVATE)
            self.complete(host, cookie, SECOND)
            self.assertEqual(self.send(host, cookie, self.body("字段注入") | {"prior_user_texts": [FIRST]}), DENIED)
            body = self.complete(host, cookie, FOLLOWUP)
            self.assertEqual(self.reply(host, cookie, body), (200, {"text": _ANSWER}))
            self.assertEqual(self.send(host, cookie, body), (200, {"state": "complete"}))
            self.assertEqual(self.reply(host, other_cookie, body), DENIED)
            self.assertEqual([x.current_text for x in observed], [SECOND, FOLLOWUP])
            self.assertEqual(tuple(x.text for x in observed[-1].candidates), (FIRST, SECOND))
            self.assertEqual(observed[-1].selection.operation_id, body["operation_id"])
            self.assertEqual([request["messages"][1:] for _, request in captured()],
                             [rows(FIRST), rows(PRIVATE), rows(SECOND), approved_rows(FIRST, FOLLOWUP)])

    def test_history_disabled_never_previews_even_when_eligible_rows_exist(self):
        with _synthetic_provider(lambda _: 200) as (port, captured):
            host = self.open(port)
            _, cookie = self.pair(host)
            with patch.object(_FirstPartyContext, "preview", side_effect=AssertionError("unexpected history")):
                self.complete(host, cookie, FIRST)
                self.complete(host, cookie, FOLLOWUP)
            self.assertEqual([v["messages"][1:] for _, v in captured()], [rows(FIRST), rows(FOLLOWUP)])

    def test_decision_cannot_replay_across_attempts_or_change_digest_or_add_text(self):
        prior_decision = []
        attempts = []

        def confirm(review):
            attempts.append(review.current_text)
            if review.current_text == "允许这一条":
                decision = self.select(review, FIRST)
                prior_decision.append(decision)
                return decision
            if review.current_text == "偷用旧决定":
                return prior_decision[0]
            if review.current_text == "改变已审文字":
                return NativeHistoryDecision(review, (
                    replace(review.candidates[0].source, text_sha256="f" * 64),), True)
            return NativeHistoryDecision(review, (FIRST,), True)

        with _synthetic_provider(lambda _: 200) as (port, captured):
            host = self.open(port, confirm)
            _, cookie = self.pair(host)
            self.complete(host, cookie, FIRST)
            self.complete(host, cookie, "允许这一条")
            for prompt in ("偷用旧决定", "改变已审文字", "传入任意文字"):
                attempted = self.body(prompt)
                self.assertEqual(self.send(host, cookie, attempted), DENIED)
                self.assertEqual(self.reply(host, cookie, attempted), DENIED)
                self.assertEqual(self.send(host, cookie, attempted), (200, {"state": "running"}))
            self.assertEqual(attempts, ["允许这一条", "偷用旧决定", "改变已审文字", "传入任意文字"])
            self.assertEqual(len(captured()), 2)

    def test_approved_history_edit_after_permit_and_before_dispatch_denies_entire_call(self):
        with _synthetic_provider(lambda _: 200) as (port, captured):
            host = self.open(port, lambda review: self.select(review, FIRST))
            _, cookie = self.pair(host)
            first = self.complete(host, cookie, FIRST)
            anchor = self.app.turn_status(self.thread, first["operation_id"])["user_message"]["id"]
            original = _FirstPartyContext.consume
            invoked = []

            def replaced_after_approval(reader, authority, approval):
                invoked.append(approval)
                with self.app._tx(True):
                    self.app._db.execute("UPDATE assistant_messages SET text=? WHERE id=?", (PRIVATE, anchor))
                return original(reader, authority, approval)

            with patch.object(_FirstPartyContext, "consume", new=replaced_after_approval):
                attempted = self.body(FOLLOWUP)
                self.assertEqual(self.send(host, cookie, attempted), DENIED)
            self.assertEqual(len(invoked), 1, "ensure the exact permit was actually issued")
            self.assertEqual(self.reply(host, cookie, attempted), DENIED)
            self.assertEqual(len(captured()), 1)

    def test_revoking_and_regranting_during_review_rejects_the_old_result_and_history(self):
        review_count = []

        def confirm(review):
            review_count.append(review)
            self.assertTrue(host.owner_controls.revoke(device, self.thread, confirmed=True))
            self.assertEqual(host.owner_controls.allow(device, self.thread, confirmed=True).state, "allowed")
            return self.select(review, FIRST)

        with _synthetic_provider(lambda _: 200) as (port, captured):
            host = self.open(port, confirm)
            device, cookie = self.pair(host)
            self.complete(host, cookie, FIRST)
            proof = self.proof(host, cookie)
            original = self.body(FOLLOWUP)
            self.assertEqual(self.send(host, cookie, original, proof), DENIED)
            self.assertEqual(self.reply(host, cookie, original, proof), DENIED)
            self.assertEqual(self.send(host, cookie, original), DENIED)  # different origin generation
            self.complete(host, cookie, "新授权的消息")
            self.assertEqual(len(review_count), 1, "the new generation never previews prior history")
            self.assertEqual([v["messages"][1:] for _, v in captured()], [rows(FIRST), rows("新授权的消息")])

    def test_inference_runs_without_owner_lock_revocation_discards_its_result(self):
        dispatch, release = Event(), Event()

        def model(request):
            if current_request(request["messages"]) == FOLLOWUP:
                dispatch.set()
                return 200 if release.wait(3) else 503
            return 200

        with _synthetic_provider(model) as (port, captured):
            host = self.open(port, lambda review: self.select(review, FIRST))
            device, cookie = self.pair(host)
            self.complete(host, cookie, FIRST)
            proof = self.proof(host, cookie)
            body = self.body(FOLLOWUP)
            with ThreadPoolExecutor(max_workers=1) as client:
                pending = client.submit(self.send, host, cookie, body, proof)
                try:
                    self.assertTrue(dispatch.wait(2))
                    self.assertEqual(self.reply(host, cookie, body, proof), (200, {"state": "running"}))
                    self.assertTrue(host.owner_controls.revoke(device, self.thread, confirmed=True))
                finally:
                    release.set()
                self.assertEqual(pending.result(3), DENIED)
            self.assertEqual(self.reply(host, cookie, body, proof), DENIED)
            self.assertEqual(captured()[-1][1]["messages"][1:], approved_rows(FIRST, FOLLOWUP))
            turn = self.app.turn_status(self.thread, body["operation_id"])
            self.assertIsNone(turn["assistant_message"])

    def test_blocked_reviewer_is_bounded_no_model_no_second_review_and_no_replay(self):
        started, release, finished = Event(), Event(), Event()
        reviews = []

        def confirm(review):
            reviews.append(review)
            started.set()
            release.wait(4)
            finished.set()
            return self.select(review, FIRST)

        with _synthetic_provider(lambda _: 200) as (port, captured):
            host = self.open(port, confirm)
            _, cookie = self.pair(host)
            self.complete(host, cookie, FIRST)
            first = self.body(FOLLOWUP)
            try:
                with patch("mobile_first_party_context.NATIVE_HISTORY_REVIEW_SECONDS", .45):
                    with ThreadPoolExecutor(max_workers=1) as client:
                        pending = client.submit(self.send, host, cookie, first)
                        self.assertTrue(started.wait(2))
                        self.assertEqual(self.reply(host, cookie, first), DENIED)
                        self.assertEqual(pending.result(2), DENIED)
                    self.assertFalse(finished.is_set())
                    self.assertEqual(self.send(host, cookie, first), (200, {"state": "running"}))
                    self.assertEqual(self.reply(host, cookie, first), DENIED)
                    self.assertEqual(self.send(host, cookie, self.body("不要开启第二个阻塞回调")), DENIED)
                self.assertEqual(len(reviews), 1)
            finally:
                release.set()
                self.assertTrue(finished.wait(2))
            self.assertEqual(len(captured()), 1)
