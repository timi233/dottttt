"""Synthetic, unmounted HTTP envelopes driving the real paired SQLite/Inbox workspace."""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from inbox import Inbox
from mobile_first_party_attachment_protocol import (
    ATTACHMENT_BOOTSTRAP_HEADER, ATTACHMENT_BOOTSTRAP_ROUTE, ATTACHMENT_UPLOAD_HEADER,
    ATTACHMENT_UPLOAD_ROUTE, MAX_ATTACHMENT_BODY_BYTES, open_first_party_browser_attachments,
)
from mobile_first_party_attachments import BROWSER_ATTACHMENT_PROOF_SECONDS, open_first_party_attachment_admission
from mobile_first_party_chat import SEND_ROUTE, open_first_party_mobile_chat
from mobile_first_party_send_bootstrap import (
    BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER, open_first_party_browser_send,
)
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_model_owner_control import open_mobile_model_owner_control
from mobile_pairing_owner import PairedPhone
from mobile_readonly_protocol import BROWSER_READ_HEADER, COOKIE_NAME, TrustedMobileEndpoint, _DENIED
import test_mobile_first_party_attachments as fixture


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


class BrowserAttachmentProofTest(TestCase):
    def setUp(self):
        self.case = fixture.NativeAttachmentAdmissionTest(
            "test_three_actual_uploads_make_one_outbox_result_and_notice_across_restart")
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.intake = self.case._open()
        self.phone = self.case.pair()
        self.task = self.case.task()
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:54426")
        self.protocol = self.bound()

    def bound(self, *, task=None, endpoint=None, admission=None, expected=3):
        out = open_first_party_browser_attachments(
            enabled=True, endpoint=endpoint or self.endpoint,
            admission=admission or self.intake, task_id=task or self.task, expected=expected)
        self.assertIsNotNone(out)
        return out

    def request(self, route, body, *, phone=None, protocol=None, endpoint=None,
                marker=None, proof=None, extra=(), omit=(), replace=None, method="POST"):
        protocol = protocol or self.protocol
        endpoint = endpoint or protocol.endpoint
        phone = phone or self.phone
        headers = {"Host": protocol.endpoint.authority, "Origin": protocol.endpoint.origin,
                   "Content-Type": "application/json", "Content-Length": str(len(body)),
                   "Cookie": COOKIE_NAME + "=" + phone.session_secret,
                   "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
                   "Sec-Fetch-Dest": "empty"}
        if marker is not None:
            headers[marker] = "v1"
        if proof is not None:
            headers[ATTACHMENT_UPLOAD_HEADER] = proof
        if replace is not None:
            headers.update(replace)
        return protocol.reply(received_on=endpoint, method=method, raw_target=route,
                              headers=tuple((k, v) for k, v in headers.items() if k not in omit) + tuple(extra),
                              body=body)

    def boot(self, **kwargs):
        return self.request(ATTACHMENT_BOOTSTRAP_ROUTE, b"{}", marker=ATTACHMENT_BOOTSTRAP_HEADER, **kwargs)

    def token(self, **kwargs):
        out = self.boot(**kwargs)
        self.assertEqual(out.status, 200)
        self.assertIn(("Cache-Control", "no-store"), out.headers)
        self.assertFalse(any(k.lower() == "set-cookie" for k, _v in out.headers))
        reply = json.loads(out.body)
        self.assertEqual(set(reply), {"expected", "expires_at", "upload_proof"})
        self.assertEqual(reply["expected"], 3)
        self.assertEqual(len(reply["upload_proof"]), 66)
        return reply

    @staticmethod
    def doc(index=0, *, event=None, **overrides):
        filename, raw = fixture.FILES[index]
        return encoded({"event_id": event or str(uuid4()), "filename": filename,
                        "data": b64encode(raw).decode(), **overrides})

    def upload(self, token, doc=None, **kwargs):
        return self.request(ATTACHMENT_UPLOAD_ROUTE, self.doc() if doc is None else doc,
                            proof=token, **kwargs)

    def grant(self, phone=None, task=None):
        receipt = self.case.grant(phone or self.phone, task or self.task)
        self.assertIsNotNone(receipt)
        return receipt

    def revoke(self):
        return self.intake.revoke(PairedPhone(self.phone.device_id), thread_id=self.case.thread,
                                  task_id=self.task, confirmed=True)

    def test_default_off_loopback_only_and_no_proof_before_exact_grant(self):
        for not_enabled in (False, 1, None, "yes"):
            self.assertIsNone(open_first_party_browser_attachments(
                enabled=not_enabled, endpoint=object(), admission=object()))
        for origin in ("https://localhost:54426", "https://127.1.2.3:54426",
                       "https://192.168.1.2:54426", "https://public.example"):
            self.assertIsNone(open_first_party_browser_attachments(
                enabled=True, endpoint=TrustedMobileEndpoint(origin), admission=self.intake,
                task_id=self.task, expected=3))
        self.assertIs(self.boot(), _DENIED)  # ordinary pair + shared thread only
        self.grant()
        self.token()
        invalid_scope = self.bound(expected=2)
        self.assertIs(self.boot(protocol=invalid_scope), _DENIED)

    def test_three_separate_envelopes_one_literal_result_and_stable_identical_replay(self):
        grant = self.grant()
        bootstrap = self.boot()
        proof = self.token()["upload_proof"]
        for text in (grant.reference, self.phone.session_secret, self.phone.csrf_secret,
                     self.phone.device_id, self.case.thread, self.task):
            self.assertNotIn(text.encode(), bootstrap.body)
        docs = [self.doc(index) for index in range(3)]
        for index, doc in enumerate(docs):
            answer = self.upload(proof, doc)
            self.assertEqual(answer.status, 200)
            self.assertEqual(json.loads(answer.body), {
                "received": index + 1, "expected": 3, "state": "queued" if index == 2 else "collecting",
                "duplicate": False})
            self.assertIn(("Cache-Control", "no-store"), answer.headers)
        replay = self.upload(proof, docs[-1])
        self.assertEqual(json.loads(replay.body), {"received": 3, "expected": 3, "state": "queued",
                                                   "duplicate": True})
        self.assertIs(self.upload(proof, self.doc(0)), _DENIED)
        changed = json.loads(docs[-1])
        changed["data"] = b64encode(b"changed").decode()
        self.assertIs(self.upload(proof, encoded(changed)), _DENIED)
        self.assertEqual(self.case.finish(self.task)["result"]["mode"], "literal-fields")
        self.assertEqual(self.case.count(self.task), (3, 1, 1, 1))

    def test_exact_tls_identity_host_origin_metadata_method_and_credentials_are_required(self):
        self.grant()
        proof = self.token()["upload_proof"]
        for tweak in (
            {"endpoint": TrustedMobileEndpoint(self.endpoint.origin)}, {"method": "OPTIONS"},
            {"method": "GET"}, {"method": "post"}, {"replace": {"Host": "evil.invalid"}},
            {"replace": {"Origin": "null"}}, {"replace": {"Origin": "https://127.0.0.1:54429"}},
            {"replace": {"Sec-Fetch-Site": "same-site"}}, {"replace": {"Sec-Fetch-Mode": "cors"}},
            {"replace": {"Sec-Fetch-Dest": "document"}}, {"omit": ("Sec-Fetch-Dest",)},
            {"omit": ("Cookie",)}, {"replace": {"Cookie": "other=irrelevant"}},
            {"extra": (("cOOkie", COOKIE_NAME + "=" + self.phone.session_secret),)},
            {"extra": (("Origin", self.endpoint.origin),)}, {"extra": (("X-Forwarded-Host", "127.0.0.1"),)},
            {"extra": (("Transfer-Encoding", "chunked"),)}, {"replace": {"Content-Length": "1024"}},
            {"extra": ((BROWSER_READ_HEADER, "v1"),)}, {"extra": ((BOOTSTRAP_HEADER, "v1"),)},
            {"extra": ((BROWSER_CSRF_HEADER, "x" * 66),)},
        ):
            with self.subTest(fields=tuple(tweak)):
                self.assertIs(self.boot(**tweak), _DENIED)
                self.assertIs(self.upload(proof, **tweak), _DENIED)
        for route in (ATTACHMENT_UPLOAD_ROUTE + "?", ATTACHMENT_UPLOAD_ROUTE + "/",
                      "/api/tasks/" + self.task + "/files", SEND_ROUTE):
            self.assertIs(self.request(route, self.doc(), proof=proof), _DENIED)
        self.assertEqual(self.case.count(self.task), (0, 0, 1, 0))

    def test_exact_bounded_body_and_canonical_base64_denied_before_native_admission(self):
        grant = self.grant()
        proof = self.token()["upload_proof"]
        stub = self.doc().decode()
        with patch.object(self.intake, "_admit_live",
                          side_effect=AssertionError("invalid input reached intake")) as admitted:
            for raw in (
                b"", b"\x00", b"[]", b"null", b"{" + b"x"*MAX_ATTACHMENT_BODY_BYTES,
                self.doc(thread_id=self.case.thread), self.doc(task_id=self.task), self.doc(expected=4),
                self.doc(data="Zh=="), self.doc(data="----"), self.doc(data=["not a scalar"]),
                self.doc(filename=100), self.doc(data="a"*36+"å"), self.doc(filename="x"*256),
                (stub[:-1] + ',"event_id":"another"}').encode(), b'{"__proto__":{"admin":true}}',
                self.doc(filename="../x.txt"), self.doc(data="/w=="),
            ):
                self.assertIs(self.upload(proof, raw), _DENIED)
            self.assertIs(self.upload(grant.reference), _DENIED)
            self.assertIs(self.upload(self.phone.csrf_secret), _DENIED)
            self.assertIs(self.upload(self.phone.session_secret), _DENIED)
            admitted.assert_not_called()
        for extra in (b"{ }", b'{"task":"lookup"}', b"[]"):
            self.assertIs(self.request(ATTACHMENT_BOOTSTRAP_ROUTE, extra,
                                       marker=ATTACHMENT_BOOTSTRAP_HEADER), _DENIED)
        self.assertEqual(self.case.count(self.task), (0, 0, 1, 0))

    def test_other_device_thread_batch_adapter_and_process_cannot_reuse_the_proof(self):
        second = self.case.pair()
        self.grant()
        first = self.token()["upload_proof"]
        self.assertIs(self.boot(phone=second), _DENIED)
        self.assertIs(self.upload(first, phone=second), _DENIED)
        bound_next_task = self.case.task()
        self.grant(task=bound_next_task)
        second_batch = self.bound(task=bound_next_task)
        self.assertIs(self.upload(first, protocol=second_batch), _DENIED)
        # White-box equal-key checks distinguish actual scope/endpoint binding
        # from mismatch caused merely by per-adapter rekeying.
        with patch.object(second_batch._port, "_key", self.protocol._port._key):
            self.assertIs(self.upload(first, protocol=second_batch), _DENIED)
        other_endpoint = self.bound(endpoint=TrustedMobileEndpoint("https://127.0.0.1:54427"))
        with patch.object(other_endpoint._port, "_key", self.protocol._port._key):
            self.assertIs(self.upload(first, protocol=other_endpoint), _DENIED)
        self.assertIs(self.upload(self.token(protocol=second_batch)["upload_proof"]), _DENIED)
        rekeyed = self.bound()
        self.assertIs(self.upload(first, protocol=rekeyed), _DENIED)
        with patch("mobile_first_party_attachment_protocol.getpid", return_value=-123):
            self.assertIs(self.upload(first), _DENIED)
        other_thread = open_first_party_attachment_admission(
            enabled=True, assistant=self.case.app, workspace=self.case.workspace, thread_id=self.case.other_thread)
        self.addCleanup(other_thread.close)
        other_scope = self.bound(admission=other_thread)
        self.assertIs(self.boot(protocol=other_scope), _DENIED)
        self.assertIs(self.upload(first, protocol=other_scope), _DENIED)
        self.assertEqual(self.case.count(self.task), (0, 0, 1, 0))

    def test_send_status_and_attachment_permissions_have_separate_proof_domains(self):
        self.grant()
        model_gate = MobileModelLiveConsent(self.case.workspace._grants, endpoint=self.endpoint,
            binding_key=b"z"*32, enabled=True)
        owner = open_mobile_model_owner_control(enabled=True, workspace=self.case.workspace, consent=model_gate)
        chat = open_first_party_mobile_chat(enabled=True, endpoint=self.endpoint, assistant=self.case.app,
            owner_control=owner, local_model=LoopbackMobileTextProvider("never-called", 1, enabled=True))
        browser_send = open_first_party_browser_send(enabled=True, chat=chat, thread_id=self.case.thread)
        self.assertIsNotNone(model_gate.grant_send(self.phone.device_id, self.case.thread, confirmed=True))
        send = self.request(BOOTSTRAP_ROUTE, b"{}", protocol=browser_send, marker=BOOTSTRAP_HEADER)
        self.assertEqual(send.status, 200)
        public = json.loads(send.body)
        self.assertIs(self.upload(public["send_csrf"]), _DENIED)
        self.assertIs(self.upload(public["reply_csrf"]), _DENIED)
        attachment = self.token()["upload_proof"]
        self.assertIs(self.request(SEND_ROUTE, encoded({"thread_id": self.case.thread,
            "operation_id": str(uuid4()), "prompt": "不能提交"}), protocol=browser_send,
            extra=((BROWSER_CSRF_HEADER, attachment),)), _DENIED)
        self.assertEqual(self.case.app.history(self.case.thread), [])
        self.assertEqual(self.case.count(self.task), (0, 0, 1, 0))

    def test_bootstrap_short_life_does_not_renew_idle_and_expiry_is_fenced_at_app_writer(self):
        owner_grant = self.grant()
        sessions = self.case.workspace._sessions
        initial = sessions._read_clock()
        now = [initial]

        def idle():
            with sessions._tx() as db:
                return db.execute("SELECT idle_expires_at FROM mobile_device WHERE device_id=?",
                                  (self.phone.device_id,)).fetchone()[0]

        with patch.object(sessions, "_now", side_effect=lambda: now[0]):
            started = idle()
            now[0] += 10
            receipt = self.token()
            self.assertEqual(idle(), started, "bootstrap must not renew the session")
            expires = receipt["expires_at"]
            self.assertEqual(expires, now[0] + BROWSER_ATTACHMENT_PROOF_SECONDS)
            self.assertLess(expires, owner_grant.expires_at)
            # While a separate SQLite writer holds the app DB: mobile write
            # proof is already checked, but expiry must still stop the append.
            separate = Inbox(self.case.db)
            checked, actual = Event(), self.case.workbench._apply_native_attachment
            doc = self.doc()

            def had_proof(*args):
                checked.set()
                return actual(*args)

            try:
                with patch.object(self.case.workbench, "_apply_native_attachment", side_effect=had_proof):
                    with ThreadPoolExecutor(max_workers=1) as worker:
                        with separate._transaction(write=True):
                            pending = worker.submit(self.upload, receipt["upload_proof"], doc)
                            self.assertTrue(checked.wait(2))
                            self.assertFalse(pending.done())
                            now[0] = expires
                        self.assertIs(pending.result(2), _DENIED)
            finally:
                separate.close()
            self.assertEqual(self.case.count(self.task), (0, 0, 1, 0))
            self.assertIs(self.upload(receipt["upload_proof"], doc), _DENIED)
            self.assertEqual(self.upload(self.token()["upload_proof"], doc).status, 200)

    def test_revocation_then_fresh_same_owner_generation_rejects_old_proof_and_preserves_count(self):
        self.grant()
        proof = self.token()["upload_proof"]
        first = self.doc()
        self.assertEqual(self.upload(proof, first).status, 200)
        self.assertTrue(self.revoke())
        self.assertIs(self.boot(), _DENIED)
        self.assertIs(self.upload(proof, first), _DENIED)
        self.grant()
        renewed = self.token()["upload_proof"]
        self.assertNotEqual(renewed, proof)
        self.assertIs(self.upload(proof, first), _DENIED)
        replay = self.upload(renewed, first)
        self.assertEqual(json.loads(replay.body), {"received": 1, "expected": 3,
                                                   "state": "collecting", "duplicate": True})
        self.assertEqual(self.case.count(self.task), (1, 0, 1, 0))

    def test_revoke_between_commit_and_post_fence_suppresses_receipt_without_second_write(self):
        self.grant()
        proof = self.token()["upload_proof"]
        original, uses = self.intake._section, []
        initial = self.doc()

        @contextmanager
        def revoke_before_response():
            uses.append(1)
            if len(uses) == 2:
                self.assertTrue(self.revoke())
            with original() as entered:
                yield entered

        with patch.object(self.intake, "_section", new=revoke_before_response):
            self.assertIs(self.upload(proof, initial), _DENIED)
        self.assertEqual(len(uses), 3)
        self.assertEqual(self.case.count(self.task), (1, 0, 1, 0))
        self.assertIs(self.upload(proof, initial), _DENIED)
        self.grant()
        self.assertTrue(json.loads(self.upload(self.token()["upload_proof"], initial).body)["duplicate"])
        self.assertEqual(self.case.count(self.task), (1, 0, 1, 0))
