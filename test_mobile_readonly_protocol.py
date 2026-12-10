"""Offline tests: actual local state, bounded wire decisions, and no listeners."""
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from assistant_store import AssistantStore
from mobile_gateway_core import MobileStatus
from mobile_owner_workspace import (
    ReadOnlyMobileTransport, open_mobile_owner_workspace,
)
from mobile_readonly_protocol import (
    CLAIM_ROUTE, COOKIE_NAME, REDEEM_ROUTE, ReadOnlyMobileProtocol, TrustedMobileEndpoint,
)
from server import Workbench


ORIGIN = "https://paired-fixture.test:18443"
TOKEN = "a" * 43
SECRET_TEXT = "合成会话正文与文件指示"
DENIED = b'{"status":"denied"}'


def _body(fields):
    return json.dumps(fields, separators=(",", ":")).encode("ascii")


class Requests:
    def bind_protocol(self, transport):
        self.endpoint = TrustedMobileEndpoint(ORIGIN)
        return ReadOnlyMobileProtocol(self.endpoint, transport)

    def request(self, target, *, method="GET", body=b"", cookie=None, headers=None, **options):
        if headers is None:
            headers = (("Host", self.endpoint.authority), ("Origin", self.endpoint.origin))
            if method == "POST":
                headers += (("Content-Type", "application/json"), ("Content-Length", str(len(body))))
            if cookie is not None:
                headers += (("Cookie", cookie),)
        arguments = dict(received_on=self.endpoint, method=method, raw_target=target,
                         headers=headers, body=body)
        return self.protocol.reply(**(arguments | options))

    def assert_denied(self, reply):
        self.assertEqual(reply.status, 403)
        self.assertEqual(reply.body, DENIED)
        self.assertNotIn("Set-Cookie", dict(reply.headers))
        self.assertEqual(dict(reply.headers)["Cache-Control"], "no-store")


class ProtocolValidationTest(Requests, TestCase):
    def setUp(self):
        self.claim, self.redeem, self.status = Mock(), Mock(), Mock()
        self.protocol = self.bind_protocol(ReadOnlyMobileTransport(self.claim, self.redeem, self.status))
        self.core = (("Host", self.endpoint.authority), ("Origin", self.endpoint.origin))

    def assert_idle(self):
        for fn in (self.claim, self.redeem, self.status):
            fn.assert_not_called()

    def test_config_accepts_only_canonical_https_origin_and_cannot_mutate(self):
        for invalid in ("http://host.test", "https://Host.test", "https://host.test/",
                        "https://host.test:443", "https://host.test:00080", "https://host.test:65536",
                        "https://host.test?query", "https://person@host.test",
                        "https://a..test", "https://127.1", "https://127.000.0.1",
                        "https://127.0.0.0x1", "https://[0:0:0:0:0:0:0:1]",
                        "https://[::1%25ens0]", "https://host.test\n"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                TrustedMobileEndpoint(invalid)
        for valid in ("https://127.0.0.1:8443", "https://[::1]:8443", "https://paired.test"):
            self.assertEqual(TrustedMobileEndpoint(valid).origin, valid)
        with self.assertRaises(FrozenInstanceError):
            self.endpoint.origin = "https://different.test"

    def test_receiving_endpoint_is_trusted_identity_not_headers_or_a_clone(self):
        for wrong in (None, True, ORIGIN, TrustedMobileEndpoint(ORIGIN),
                      TrustedMobileEndpoint("https://other.test")):
            self.assert_denied(self.request(CLAIM_ROUTE, method="POST", body=_body({"invite": TOKEN}),
                                            received_on=wrong))
        self.assert_idle()

    def test_host_origin_need_single_exact_values_and_cannot_be_forwarded(self):
        valid = self.core + (("Content-Type", "application/json"), ("Content-Length", "56"))
        variations = (
            valid + (("host", self.endpoint.authority),),
            valid + (("oRiGiN", ORIGIN),),
            valid + (("Forwarded", 'proto=https'),),
            valid + (("X-Forwarded-Host", self.endpoint.authority),),
            valid + (("Origin", "null"),),
            valid + (("Host", "client.test"),),
            (("Host", self.endpoint.authority.upper()),) + valid[1:],
            (valid[0], ("Origin", ORIGIN + "/")) + valid[2:],
            (valid[0], ("Origin", ORIGIN + ", https://other.test")) + valid[2:],
            valid[:1] + valid[2:],  # Origin absent.
            valid + (("X-Test-Fold", "first\r\nsecond"),),
            list(valid),
            dict(valid),
        )
        body = _body({"invite": TOKEN})
        self.assertEqual(len(body), 56)
        for headers in variations:
            self.assert_denied(self.request(CLAIM_ROUTE, method="POST", headers=headers, body=body))
        self.assert_idle()

    def test_exact_route_and_method_deny_generic_targets_and_status_writes(self):
        cookie = f"{COOKIE_NAME}={TOKEN}"
        for target in ("/", "//api/tasks", "/api/tasks/", "/api/tasks?q=1", "/api/tasks#x",
                       "/api/assist%61nt", "/api/config", "https://paired-fixture.test/api/tasks",
                       "/api/tasks/" + "A"*32, "/api/tasks/" + "a"*32 + "/result.md",
                       "/api/assistant/threads/" + "a"*32 + "/turns", CLAIM_ROUTE):
            self.assert_denied(self.request(target, cookie=cookie))
        self.assert_denied(self.request("/api/tasks", method="POST", body=b"{}"))
        self.assert_denied(self.request(CLAIM_ROUTE, method="post", body=_body({"invite": TOKEN})))
        self.assert_denied(self.request("/api/tasks", method="HEAD", cookie=cookie))
        self.assert_idle()

    def test_pair_bodies_framing_and_cookie_scopes_are_strict(self):
        body = _body({"invite": TOKEN})
        for raw in (b"", b"[]", b"null", b'{"invite":5}', b'{"invite":"\xff"}',
                    _body({"key": TOKEN}), _body({"invite": TOKEN, "extra": True}),
                    body[:-1] + b', "invite":"' + TOKEN.encode() + b'"}',
                    body + b"\n" * 128):
            self.assert_denied(self.request(CLAIM_ROUTE, method="POST", body=raw))
        valid = self.core + (("Content-Length", str(len(body))), ("Content-Type", "application/json"))
        for headers in (valid[:-1], valid + (("Content-Length", str(len(body))),),
                        valid + (("Expect", "100-continue"),),
                        valid + (("Transfer-Encoding", "chunked"),),
                        valid + (("Content-Encoding", "gzip"),),
                        valid[:-2] + (("Content-Length", "00"), valid[-1]),
                        valid[:-2] + (("Content-Length", "55"), valid[-1])):
            self.assert_denied(self.request(CLAIM_ROUTE, method="POST", headers=headers, body=body))
        self.assert_denied(self.request(CLAIM_ROUTE, method="POST", body=body, cookie=f"{COOKIE_NAME}={TOKEN}"))
        for cookie in ("", f"{COOKIE_NAME}={TOKEN}; {COOKIE_NAME}={TOKEN}", f"other=x; {COOKIE_NAME}={TOKEN}",
                       f"{COOKIE_NAME}={TOKEN} ", f"{COOKIE_NAME}={TOKEN[:-1]}"):
            self.assert_denied(self.request("/api/tasks", cookie=cookie))
        self.assert_denied(self.request("/api/tasks", cookie=f"{COOKIE_NAME}={TOKEN}", body=b"{}"))
        self.assert_idle()

    def test_wrong_status_kind_and_failed_handlers_remain_generic(self):
        cookie = f"{COOKIE_NAME}={TOKEN}"
        self.status.return_value = MobileStatus("dashboard_projected", b'{"threads":[]}')
        self.assert_denied(self.request("/api/tasks", cookie=cookie))
        self.status.assert_called_once_with("/api/tasks", session_secret=TOKEN, origin_acceptable=True)
        self.status.return_value = MobileStatus("tasks_projected", b"x" * 65537)
        self.assert_denied(self.request("/api/tasks", cookie=cookie))
        self.status.side_effect = RuntimeError("internal message must not leave protocol")
        self.assert_denied(self.request("/api/tasks", cookie=cookie))
        self.claim.assert_not_called()
        self.redeem.assert_not_called()


class ActualWorkspaceProtocolTest(Requests, TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.owners()
        self.workspace = open_mobile_owner_workspace(
            enabled=True, assistant=self.assistant, workbench=self.workbench,
            private_transport_ready=lambda: True,
            # A synthetic folder only. Does not assert native Windows ACL behavior.
            verify_private_directory=lambda _: True,
        )
        self.addCleanup(self.workspace.stop)
        self.protocol = self.bind_protocol(self.workspace.transport)

    def owners(self):
        db = self.directory / "owner.sqlite"
        self.assistant = AssistantStore(db)
        self.addCleanup(self.assistant.close)
        self.workbench = Workbench(db)
        self.addCleanup(self.workbench.close)

    def exact(self, reply):
        self.assertEqual(reply.status, 200)
        headers = dict(reply.headers)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Content-Length"], str(len(reply.body)))
        self.assertEqual(headers["Cache-Control"], "no-store")
        return headers

    def claim(self):
        issued = self.workspace.pairing.new_invitation(confirmed=True)
        invite = _body({"invite": issued.secret})
        reply = self.request(CLAIM_ROUTE, method="POST", body=invite)
        headers = self.exact(reply)
        self.assertNotIn("Set-Cookie", headers)
        self.assertNotIn(issued.secret.encode(), reply.body)
        self.assertNotIn('code', repr(reply))
        self.assert_denied(self.request(CLAIM_ROUTE, method="POST", body=invite))
        data = json.loads(reply.body)
        self.assertEqual(set(data), {"claim", "code"})
        return data

    def pair(self):
        before = set(x.device_id for x in self.workspace.pairing.snapshot().phones)
        data = self.claim()
        redeem = _body({"claim": data["claim"]})
        self.assert_denied(self.request(REDEEM_ROUTE, method="POST", body=redeem))
        owner_request = self.workspace.pairing.snapshot().comparison
        self.assertTrue(self.workspace.pairing.approve(owner_request, data["code"]))
        reply = self.request(REDEEM_ROUTE, method="POST", body=redeem)
        headers = self.exact(reply)
        self.assertEqual(json.loads(reply.body), {"state": "paired"})
        cookie, *attributes = headers["Set-Cookie"].split("; ")
        self.assertEqual(attributes, ["Path=/", "Secure", "HttpOnly", "SameSite=Strict"])
        self.assertTrue(cookie.startswith(COOKIE_NAME + "="))
        self.assertNotIn(cookie, repr(reply))
        self.assert_denied(self.request(REDEEM_ROUTE, method="POST", body=redeem))
        device, = [x for x in self.workspace.pairing.snapshot().phones if x.device_id not in before]
        self.assertNotIn(device.device_id.encode(), reply.body)
        return cookie, device

    def test_pair_two_cookie_contexts_only_show_exact_state_and_revocation(self):
        first = self.assistant.new_thread(SECRET_TEXT)["id"]
        second = self.assistant.new_thread(SECRET_TEXT + "二")["id"]
        task = self.workbench.new({"instruction": SECRET_TEXT, "expected": 1})["batch_id"]
        a, da = self.pair()
        b, db = self.pair()
        initial = self.request("/api/assistant", cookie=a)
        self.exact(initial)
        self.assertEqual(json.loads(initial.body), {"threads": [], "alerts": []})
        self.assertTrue(self.workspace.replace_status_scope(
            da.device_id, thread_ids=frozenset({first}), task_ids=frozenset({task}), confirmed=True))
        self.assertTrue(self.workspace.replace_status_scope(
            db.device_id, thread_ids=frozenset({second}), confirmed=True))
        for cookie, allowed in ((a, first), (b, second)):
            reply = self.request("/api/assistant", cookie=cookie)
            self.exact(reply)
            self.assertEqual(json.loads(reply.body), {"threads": [{"id": allowed}], "alerts": []})
            self.assertNotIn(SECRET_TEXT, json.dumps(json.loads(reply.body), ensure_ascii=False))
        task_reply = self.request("/api/tasks/" + task, cookie=a)
        self.exact(task_reply)
        self.assertEqual(json.loads(task_reply.body)["batch_id"], task)
        self.assert_denied(self.request("/api/tasks/" + task, cookie=b))
        self.assertTrue(self.workspace.pairing.revoke(da, confirmed=True))
        self.assert_denied(self.request("/api/assistant", cookie=a))
        self.exact(self.request("/api/assistant", cookie=b))

    def test_bad_http_envelopes_do_not_consume_pairing_tokens(self):
        invite = self.workspace.pairing.new_invitation(confirmed=True).secret
        body = _body({"invite": invite})
        duplicate = (("Host", self.endpoint.authority), ("Origin", self.endpoint.origin),
                     ("Origin", "null"), ("Content-Type", "application/json"),
                     ("Content-Length", str(len(body))))
        self.assert_denied(self.request(CLAIM_ROUTE, method="POST", headers=duplicate, body=body))
        self.assertIsNone(self.workspace.pairing.snapshot().comparison)
        self.exact(self.request(CLAIM_ROUTE, method="POST", body=body))
