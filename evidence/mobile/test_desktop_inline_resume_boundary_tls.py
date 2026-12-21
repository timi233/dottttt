"""Production desktop resume GET and actually paired phone fixture, disjoint.

Requires a fresh Linux network namespace with literal IPv4 loopback only
and DOT_TEST_PARENT_NETNS pointing to its parent. No browser, account,
real device, external endpoint or model is used by the test.
"""
from base64 import b64encode
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from queue import Queue
import unittest
from unittest.mock import patch
from uuid import uuid4

from mobile_first_party_attachment_protocol import (
    ATTACHMENT_BOOTSTRAP_HEADER, ATTACHMENT_BOOTSTRAP_ROUTE,
    ATTACHMENT_UPLOAD_HEADER, ATTACHMENT_UPLOAD_ROUTE,
)
from mobile_first_party_host import LoopbackAttachmentBatch
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE
from mobile_readonly_protocol import (
    BROWSER_READ_HEADER, BROWSER_READ_VALUE, CLAIM_ROUTE, COOKIE_NAME, REDEEM_ROUTE,
    BrowserStatusReadPolicy, ReadOnlyMobileProtocol,
)
from evidence.mobile.outbound_tls_roundtrip_fixture import require_isolation
from evidence.mobile import test_server_first_party_mobile_tls as desktop_fixture


BASE = desktop_fixture.BASE
poll = desktop_fixture.poll


def desktop(port, target, body=None):
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as request:
        headers = {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request.request("GET" if body is None else "POST", target,
                        None if body is None else json.dumps(body, ensure_ascii=True), headers)
        response = request.getresponse()
        return response.status, json.loads(response.read())


_INSTRUCTION = "查原文字段：仅电脑可见的试验字段"
_PRIVATE_FILES = (
    ("computer-only-manifest-first.txt", "仅电脑可见的试验字段：合成标记一\n".encode()),
    ("computer-only-manifest-second.log", "仅电脑可见的试验字段：合成标记二\n".encode()),
    ("computer-only-manifest-third.md", "仅电脑可见的试验字段：合成标记三\n".encode()),
)
_LEGACY_INSTRUCTION = "查原文字段：编号"
_DENIED = {"status": "denied"}
_PARENT_NAMESPACE = os.environ.get("DOT_TEST_PARENT_NETNS", "")


class DesktopInlineResumePrivacyTLS(unittest.TestCase):
    ordinary_setup = desktop_fixture.DesktopFirstPartyMobileTLS.setUp
    _cleanup_workspace = desktop_fixture.DesktopFirstPartyMobileTLS._cleanup_workspace
    running = desktop_fixture.DesktopFirstPartyMobileTLS.running
    config = desktop_fixture.DesktopFirstPartyMobileTLS.config
    raw = desktop_fixture.DesktopFirstPartyMobileTLS.raw
    port = staticmethod(desktop_fixture.DesktopFirstPartyMobileTLS.port)

    def setUp(self):
        if (not _PARENT_NAMESPACE or not Path("/proc/self/ns/net").exists()
                or os.readlink("/proc/self/ns/net") == _PARENT_NAMESPACE):
            self.skipTest("dedicated isolated loopback namespace required")
        require_isolation()
        self.ordinary_setup()

    def phone_post(self, host, route, payload, *, cookie=None, headers=()):
        data = json.dumps(payload, ensure_ascii=True).encode("ascii")
        setup = (("Origin", host.origin), ("Content-Type", "application/json"),
                 ("Content-Length", str(len(data))), ("Sec-Fetch-Site", "same-origin"),
                 ("Sec-Fetch-Mode", "same-origin"), ("Sec-Fetch-Dest", "empty"))
        if cookie:
            setup += (("Cookie", cookie),)
        status, reply_headers, raw = self.raw(host, "POST", route, setup + tuple(headers), data)
        self.assertEqual(reply_headers.get("Cache-Control"), "no-store")
        return status, reply_headers, json.loads(raw)

    def pair_for_read(self, host):
        invitation = host.pairing.new_invitation(confirmed=True)
        status, _, claimed = self.phone_post(host, CLAIM_ROUTE, {"invite": invitation.secret})
        self.assertEqual(status, 200)
        denied, before, _ = self.phone_post(host, REDEEM_ROUTE, {"claim": claimed["claim"]})
        self.assertEqual(denied, 403)
        self.assertNotIn("Set-Cookie", before)
        self.assertTrue(host.pairing.approve(host.pairing.snapshot().comparison, claimed["code"]))
        status, headers, paired = self.phone_post(host, REDEEM_ROUTE, {"claim": claimed["claim"]})
        self.assertEqual((status, paired), (200, {"state": "paired"}))
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertTrue(cookie.startswith(COOKIE_NAME + "="))
        phone, = host.pairing.snapshot().phones
        self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
        return phone, cookie


    def _phone_first_scope_wire(self, same_thread):
        from concurrent.futures import ThreadPoolExecutor
        from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
        from mobile_first_party_send_bootstrap import BROWSER_CSRF_HEADER
        from same_title_turn_fixture import exercise, PHONE, PHONE_REPLY

        def interact(host, speak_from_desktop, is_same):
            phone, cookie = self.pair_for_read(host)
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            code, _, boot = self.phone_post(host, BOOTSTRAP_ROUTE, {}, cookie=cookie,
                                           headers=((BOOTSTRAP_HEADER, "v1"),))
            self.assertEqual((code, boot["thread_id"]), (200, self.shared))
            packet = {"thread_id": self.shared, "operation_id": str(uuid4()), "prompt": PHONE}

            def post(route, key):
                status, _, data = self.phone_post(host, route, packet, cookie=cookie,
                                                  headers=((BROWSER_CSRF_HEADER, boot[key]),))
                return status, data

            with ThreadPoolExecutor(max_workers=1) as pool:
                receipt = pool.submit(post, SEND_ROUTE, "send_csrf")  # only one SEND
                speak_from_desktop()
                self.assertEqual(receipt.result(timeout=5), (403, _DENIED) if is_same else (200, {"state": "complete"}))
            self.assertEqual(post(REPLY_ROUTE, "reply_csrf"), (403, _DENIED) if is_same else (200, {"text": PHONE_REPLY}))
            return packet["operation_id"]

        exercise(self, desktop_fixture.desktop, BASE, same_thread=same_thread, interact=interact)

    def test_phone_first_original_desktop_post_fences_late_tls_reply(self):
        self._phone_first_scope_wire(True)

    def test_phone_first_same_title_other_desktop_post_preserves_late_tls_reply(self):
        self._phone_first_scope_wire(False)

    def test_local_partial_manifest_is_not_visible_to_shared_phone_or_status_projection(self):
        target = BASE + "/" + self.shared + "/attachment-batches"
        other_target = BASE + "/" + self.other + "/attachment-batches"
        request_id = uuid4().hex
        manifest = [{"filename": name, "sha256": sha256(body).hexdigest()} for name, body in _PRIVATE_FILES]
        known_private = (_INSTRUCTION, request_id, *[name for name, _ in _PRIVATE_FILES],
                         *[item["sha256"] for item in manifest],
                         *[body.decode().strip() for _, body in _PRIVATE_FILES])

        def does_not_disclose(payload):
            expanded = json.dumps(payload, ensure_ascii=False)
            for value in known_private:
                self.assertNotIn(value, expanded)

        # The only persisted inputs are the isolated user's literal fixture
        # files; stop the first desktop lifetime before the same DB is mounted
        # again with a separately nominated first-party native batch.
        with self.running() as httpd:
            port = httpd.server_port
            code, made = desktop(port, target, {"request_id": request_id, "instruction": _INSTRUCTION,
                                               "expected": 3, "files": manifest})
            self.assertEqual(code, 201)
            inline = made["batch_id"]
            self.assertEqual(desktop(port, f"/api/tasks/{inline}/files", {
                "event_id": f"{request_id}:0", "filename": _PRIVATE_FILES[0][0],
                "data": b64encode(_PRIVATE_FILES[0][1]).decode("ascii")})[0], 200)
            code, legacy = desktop(port, "/api/tasks", {"instruction": _LEGACY_INSTRUCTION, "expected": 3})
            self.assertEqual(code, 201)
            native = legacy["batch_id"]
            self.assertEqual(desktop(port, BASE + "/" + self.shared + "/task-links", {"task_id": native})[0], 200)

        ready = Queue(1)
        options = replace(self.config(ready), loopback_attachment_batch=LoopbackAttachmentBatch(native, 3),
                          confirm_loopback_attachments=True)
        with patch("server.ask_model") as desktop_model, \
             patch("mobile_loopback_text_provider.LoopbackMobileTextProvider._request") as phone_model, \
             self.running(model_port=1, config=options) as httpd:
            port = httpd.server_port
            host = ready.get(timeout=5)
            self.assertTrue(host.origin.startswith("https://127.0.0.1:"))
            code, local = desktop(port, target)
            self.assertEqual((code, local), (200, {"batches": [{
                "request_id": request_id, "task_id": inline, "instruction": _INSTRUCTION,
                "files": manifest, "received": 1}]}))
            self.assertEqual(desktop(port, other_target), (200, {"batches": []}))

            phone, cookie = self.pair_for_read(host)
            status_read = ReadOnlyMobileProtocol(host._server.endpoint, host._workspace.transport,
                                                 BrowserStatusReadPolicy(host._server.endpoint))
            read_headers = (("Host", host._server.endpoint.authority), ("Origin", host.origin), ("Cookie", cookie),
                            (BROWSER_READ_HEADER, BROWSER_READ_VALUE), ("Sec-Fetch-Site", "same-origin"),
                            ("Sec-Fetch-Mode", "same-origin"), ("Sec-Fetch-Dest", "empty"))

            def status(target):
                out = status_read.reply(received_on=host._server.endpoint, method="GET", raw_target=target,
                                        headers=read_headers)
                return out.status, json.loads(out.body)

            self.assertEqual(status("/api/assistant"), (200, {"threads": [{"id": self.shared}], "alerts": []}))
            self.assertEqual(status("/api/tasks"), (200, {"tasks": []}))
            self.assertEqual(status(f"/api/tasks/{inline}"), (403, _DENIED))
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            boot, _, view = self.phone_post(host, BOOTSTRAP_ROUTE, {}, cookie=cookie,
                                            headers=((BOOTSTRAP_HEADER, "v1"),))
            self.assertEqual(boot, 200)
            does_not_disclose(view)

            for scoped in (False, True):
                if scoped:
                    self.assertTrue(host._workspace.replace_status_scope(phone.device_id,
                        thread_ids=frozenset({self.shared}), task_ids=frozenset({inline}), confirmed=True))
                for route in (target, other_target, BASE + "/" + self.shared + "/task-links",
                              "/api/assistant", "/api/tasks", f"/api/tasks/{inline}",
                              f"/api/tasks/{inline}/source/0", f"/api/tasks/{inline}/result.md"):
                    response, headers, raw = self.raw(host, "GET", route, (("Cookie", cookie), ("Origin", host.origin)))
                    self.assertEqual((response, json.loads(raw)), (403, _DENIED))
                    self.assertNotIn("Set-Cookie", headers)
                    if route not in ("/api/assistant", "/api/tasks", f"/api/tasks/{inline}"):
                        self.assertEqual(status(route), (403, _DENIED))
            expected = {"batch_id": inline, "state": "collecting", "ready": 1, "expected": 3,
                        "files": [{"index": 0, "status": "ready"}]}
            self.assertEqual(status(f"/api/tasks/{inline}"), (200, expected))
            code, summary = status("/api/tasks")
            self.assertEqual((code, summary), (200, {"tasks": [{
                "batch_id": inline, "state": "collecting", "ready": 1, "expected": 3}]}))
            self.assertEqual(status("/api/assistant"), (200, {"threads": [{"id": self.shared}], "alerts": []}))

            # Native upload remains a separate owner decision selecting only
            # the pre-authorized legacy task, never the desktop manifest task.
            attach_headers = ((ATTACHMENT_BOOTSTRAP_HEADER, "v1"),)
            self.assertEqual(self.phone_post(host, ATTACHMENT_BOOTSTRAP_ROUTE, {},
                                             cookie=cookie, headers=attach_headers)[0], 403)
            self.assertTrue(host.attachment_controls.grant(phone, confirmed=True))
            code, _, permit = self.phone_post(host, ATTACHMENT_BOOTSTRAP_ROUTE, {},
                                              cookie=cookie, headers=attach_headers)
            self.assertEqual(code, 200)
            self.assertEqual(permit["expected"], 3)
            for index in range(3):
                code, _, received = self.phone_post(host, ATTACHMENT_UPLOAD_ROUTE,
                    {"event_id": str(uuid4()), "filename": f"native-{index}.txt",
                     "data": b64encode(f"编号：原生{index}\n".encode()).decode("ascii")},
                    cookie=cookie, headers=((ATTACHMENT_UPLOAD_HEADER, permit["upload_proof"]),))
                self.assertEqual(code, 200)
                self.assertEqual(received["received"], index + 1)
            native_result = poll(lambda: desktop(port, f"/api/tasks/{native}")[1],
                                 lambda x: x["state"] == "complete")
            self.assertEqual(native_result["ready"], 3)
            self.assertEqual(status(f"/api/tasks/{inline}"), (200, expected))
            self.assertEqual(desktop(port, target), (200, local))
            desktop_model.assert_not_called()
            phone_model.assert_not_called()
