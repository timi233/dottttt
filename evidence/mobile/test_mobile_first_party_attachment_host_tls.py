"""Real Chromium and real TLS for the separately opted-in local attachment mount.

Run in an isolated test environment:
CHROME=/usr/bin/chromium PYTHONPATH=. python -B evidence/mobile/test_mobile_first_party_attachment_host_tls.py

The existing phone chat page/pairing runs normally. The attachment requests
are evidence script fetches from that same secure browser context, not a new
app UI. No mock listener, injected credentials, actual phone or private LAN.
"""
from base64 import b64encode
from contextlib import contextmanager
import json
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect

from mobile_first_party_attachment_protocol import (
    ATTACHMENT_BOOTSTRAP_HEADER, ATTACHMENT_BOOTSTRAP_ROUTE, ATTACHMENT_UPLOAD_HEADER,
    ATTACHMENT_UPLOAD_ROUTE, MAX_ATTACHMENT_BODY_BYTES,
)
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER
from server import FILE_LIMIT
import test_mobile_first_party_host_tls as secured


COMMAND = "查原文字段：编号、负责人、日期"
CHAT = "附件授权独立时，这条普通对话应照常返回。"
FILES = (
    ("第一份.txt", "编号：本地-003\n".encode()),
    ("第二份.log", (lambda line: line + b"x" * (FILE_LIMIT - len(line)))("负责人：甲\n".encode())),
    ("第三份.txt", "日期：周二\n".encode()),
)


class BrowserAttachmentHostTLS(unittest.TestCase):
    setUp = secured.FirstPartyListenerTLS.setUp
    open = secured.FirstPartyListenerTLS.open
    browser = secured.FirstPartyListenerTLS.browser
    post = secured.FirstPartyListenerTLS.post
    pair = secured.FirstPartyListenerTLS.pair
    send = secured.FirstPartyListenerTLS.send
    raw = secured.FirstPartyListenerTLS.raw
    port = staticmethod(secured.FirstPartyListenerTLS.port)

    def task(self, *, thread=None, instruction=COMMAND, expected=3):
        task_id = self.work.new({"instruction": instruction, "expected": expected})["batch_id"]
        self.work.link_chat_task(thread or self.shared, {"task_id": task_id})
        return task_id

    def task_counts(self, task_id):
        with self.work.lock:
            return tuple(self.work.db.execute(f"SELECT count(*) FROM {table} WHERE {column}=?",
                         (task_id,)).fetchone()[0] for table, column in (
                             ("files", "batch_id"), ("outbox", "batch_id"),
                             ("workbench_tasks", "id"), ("assistant_task_alerts", "task_id")))

    def finished(self, task_id):
        until = monotonic() + 5
        while monotonic() < until:
            row = self.work.status(task_id)
            if row["state"] in ("complete", "failed"):
                self.assertEqual(row["state"], "complete")
                return row["result"]
            sleep(.01)
        self.fail("literal lookup did not complete before the local test deadline")

    def attach_boot(self, page):
        return self.post(page, ATTACHMENT_BOOTSTRAP_ROUTE, {}, {ATTACHMENT_BOOTSTRAP_HEADER: "v1"})

    def attachment_proof(self, page):
        status, result = self.attach_boot(page)
        self.assertEqual(status, 200)
        self.assertEqual(set(result), {"expected", "upload_proof", "expires_at"})
        self.assertEqual((result["expected"], len(result["upload_proof"])), (3, 66))
        return result["upload_proof"]

    def upload(self, page, proof, envelope):
        return self.post(page, ATTACHMENT_UPLOAD_ROUTE, envelope, {ATTACHMENT_UPLOAD_HEADER: proof})

    def assert_received(self, reply, count, *, duplicate=False):
        self.assertEqual(reply, (200, {"expected": 3, "received": count,
            "state": "queued" if count == 3 else "collecting", "duplicate": duplicate}))

    def test_mount_is_explicit_default_off_and_cannot_enable_private_network(self):
        selected = LoopbackAttachmentBatch(self.task(), 3)
        other = LoopbackAttachmentBatch(self.task(thread=self.other), 3)
        nonliteral = LoopbackAttachmentBatch(self.task(instruction="交给模型分析三份原文"), 3)
        occupied = self.task()
        self.work.upload(occupied, {"event_id": "local", "filename": "local.txt",
                                    "data": b64encode(b"preexisting").decode()})
        wrong_count = LoopbackAttachmentBatch(selected.task_id, 2)
        fixture_port = 1  # No provider is contacted by any preflight.
        with patch("mobile_first_party_host._Server", side_effect=AssertionError("unexpected TLS bind")):
            for config in (
                {"loopback_attachment_batch": selected},
                {"confirm_loopback_attachments": True},
                {"loopback_attachment_batch": selected, "confirm_loopback_attachments": 1},
                {"loopback_attachment_batch": selected, "confirm_loopback_attachments": True,
                 "private_network": object(), "confirm_private_network": True},
                {"loopback_attachment_batch": other, "confirm_loopback_attachments": True},
                {"loopback_attachment_batch": nonliteral, "confirm_loopback_attachments": True},
                {"loopback_attachment_batch": wrong_count, "confirm_loopback_attachments": True},
                {"loopback_attachment_batch": LoopbackAttachmentBatch(occupied, 3),
                 "confirm_loopback_attachments": True},
            ):
                with self.assertRaises(ValueError):
                    self.open(fixture_port, **config)

        with self.open(fixture_port) as host:
            self.assertIsNone(host.attachment_controls)
            self.assertIsNone(host._server.attachments)
            for destination in (ATTACHMENT_BOOTSTRAP_ROUTE, ATTACHMENT_UPLOAD_ROUTE):
                status, header, response = self.raw(host, "POST", destination,
                    (("Origin", host.origin), ("Content-Type", "application/json"),
                     ("Content-Length", "2")), b"{}")
                self.assertEqual(status, 403)
                self.assertEqual(json.loads(response), secured.DENIED)
                self.assertNotIn("Set-Cookie", header)
            with host._workspace._sessions._tx() as mobile:
                self.assertIsNone(mobile.execute(
                    "SELECT name FROM sqlite_master WHERE name='mobile_attachment_grant'").fetchone())

    def test_same_real_browser_session_produces_one_literal_batch_and_keeps_chat_separate(self):
        task_id = self.task()
        config = LoopbackAttachmentBatch(task_id, 3)
        docs = [{"event_id": str(uuid4()), "filename": filename, "data": b64encode(data).decode("ascii")}
                for filename, data in FILES]
        with secured._synthetic_provider(lambda _: 200) as (port, chat_calls):
            self.work.model, self.work.model_port = "blocked-workbench-fixture", port
            with patch("server.ask_model", side_effect=AssertionError("attachments must not reach a model")) as model:
                with self.open(port, loopback_attachment_batch=config, confirm_loopback_attachments=True) as host:
                    owner = host.attachment_controls
                    self.assertIsNotNone(owner)
                    self.assertIs(owner._admission._workbench, self.work)
                    self.assertIs(owner._admission._workspace, host._workspace)
                    context, page = self.browser(host, 390)
                    self.assertEqual(self.attach_boot(page), (403, secured.DENIED))
                    phone = self.pair(host, page, context)
                    self.assertEqual(self.attach_boot(page), (403, secured.DENIED))
                    self.assertFalse(owner.grant(phone))
                    self.assertEqual(self.attach_boot(page), (403, secured.DENIED))
                    self.send(page, CHAT)
                    expect(page.locator("[data-el=reply]")).to_have_text(secured._ANSWER)
                    self.assertEqual(len(chat_calls()), 1)
                    self.assertEqual(self.task_counts(task_id), (0, 0, 1, 0))
                    self.assertIs(owner.grant(phone, confirmed=True), True)

                    proof = self.attachment_proof(page)
                    status, chat = self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER: "v1"})
                    self.assertEqual(status, 200)
                    self.assertEqual(self.upload(page, chat["send_csrf"], docs[0]), (403, secured.DENIED))
                    self.assertEqual(self.post(page, SEND_ROUTE, {
                        "thread_id": self.shared, "operation_id": str(uuid4()), "prompt": "不应执行"},
                        {BROWSER_CSRF_HEADER: proof}), (403, secured.DENIED))
                    self.assertEqual(self.raw(host, "GET", "/api/tasks/" + task_id + "/result.md")[0], 403)
                    self.assertEqual(self.raw(host, "POST", ATTACHMENT_UPLOAD_ROUTE,
                        (("Origin", host.origin), ("Content-Type", "application/json"),
                         ("Content-Length", str(MAX_ATTACHMENT_BODY_BYTES + 1))), None)[0], 403)
                    self.assert_received(self.upload(page, proof, docs[0]), 1)
                    self.assertEqual(self.task_counts(task_id), (1, 0, 1, 0))
                    self.assertEqual(len(chat_calls()), 1)

                    sections = []
                    original = owner._admission._section

                    @contextmanager
                    def revoke_after_commit():
                        sections.append(1)
                        if len(sections) == 2:
                            # Revoke using the real native owner API as soon
                            # as the first completed grant transaction exits.
                            self.assertIs(owner.revoke(phone, confirmed=True), True)
                        with original() as section:
                            yield section

                    with patch.object(owner._admission, "_section", new=revoke_after_commit):
                        self.assertEqual(self.upload(page, proof, docs[1]), (403, secured.DENIED))
                    self.assertEqual(len(sections), 3)
                    self.assertEqual(self.task_counts(task_id), (2, 0, 1, 0))
                    self.assertEqual(self.attach_boot(page), (403, secured.DENIED))
                    self.assertEqual(self.upload(page, proof, docs[2]), (403, secured.DENIED))
                    self.assertEqual(self.task_counts(task_id), (2, 0, 1, 0))

                    self.assertIs(owner.grant(phone, confirmed=True), True)
                    renewed = self.attachment_proof(page)
                    self.assertNotEqual(renewed, proof)
                    self.assertEqual(self.upload(page, proof, docs[1]), (403, secured.DENIED))
                    self.assert_received(self.upload(page, renewed, docs[1]), 2, duplicate=True)
                    self.assert_received(self.upload(page, renewed, docs[2]), 3)
                    self.assert_received(self.upload(page, renewed, docs[2]), 3, duplicate=True)
                    result = self.finished(task_id)
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertTrue(all(row[0] in result["text"] for row in FILES))
                    self.assertEqual(self.task_counts(task_id), (3, 1, 1, 1))
                    self.assertTrue(page.evaluate("document.cookie === '' && !localStorage.length && !sessionStorage.length"))

                    page.get_by_role("button", name="继续提问", exact=True).tap()
                    self.send(page, CHAT + "完毕。")
                    expect(page.locator("[data-el=reply]")).to_have_text(secured._ANSWER)
                    self.assertEqual([call[1]["messages"][-1]["content"] for call in chat_calls()], [CHAT, CHAT + "完毕。"])
                    model.assert_not_called()
                    self.assertTrue(host.owner_controls.revoke(phone, self.shared, confirmed=True))
                    self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER: "v1"}),
                                     (403, secured.DENIED))
                    self.assert_received(self.upload(page, renewed, docs[2]), 3, duplicate=True)
                self.assertIs(owner._admission._closed, True)
                self.assertFalse(owner.grant(phone, confirmed=True))
                self.assertEqual(host.pairing.snapshot().phones, ())
                self.assertEqual(self.task_counts(task_id), (3, 1, 1, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
