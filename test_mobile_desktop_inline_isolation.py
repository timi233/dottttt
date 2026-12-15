"""Desktop linked batch authority is not a phone grant.

Use real temp SQLite + in-memory request parser and injected transport.
Never open a socket or contact a model/endpoint/device.
"""
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_first_party_attachments import open_first_party_attachment_admission
from mobile_first_party_host import (
    LoopbackAttachmentBatch, _ATTACHMENT_LIMITS, _LIMITS, _attachment_batch_preflight, _read_request,
)
from mobile_loopback_text_provider import LocalMobileTextUnavailable, LoopbackMobileTextProvider
from mobile_outbound_client import VerifiedDelivery, open_desktop_outbound_client
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_pairing_owner import PairedPhone
from mobile_readonly_protocol import ReadOnlyMobileProtocol, TrustedMobileEndpoint
from mobile_source_preview import LocalMobileSourcePreview
from server import Workbench


_FIXED = "查原文字段：负责人"
_PARTS = (("synthetic-owner.txt", "负责人：甲\n".encode()),
          ("synthetic-note.log", "负责人：乙\n".encode()),
          ("synthetic-unknown.md", b"synthetic: absent\n"))
_DESKTOP = "/api/assistant/threads/{thread}/attachment-batches"


class LinkedDesktopAttachmentIsolation(TestCase):
    def setUp(self):
        room = Path(self.enterContext(TemporaryDirectory()))
        app = room / "app.sqlite"
        self.work = Workbench(app)
        self.addCleanup(self.work.close)
        self.store = AssistantStore(app)
        self.addCleanup(self.store.close)
        self.thread = self.store.new_thread("仅作本机验证")["id"]
        self.workspace = open_mobile_owner_workspace(enabled=True, assistant=self.store, workbench=self.work,
            private_transport_ready=lambda: True, verify_private_directory=lambda folder: folder.parent.samefile(room))
        self.addCleanup(self.workspace.stop)
        sessions = self.workspace._sessions
        claim = sessions.claim_invite(sessions.new_invite())
        pending = sessions.pending_pair()
        self.assertTrue(sessions.approve_pair(pending.pair_id, pending.comparison_code))
        self.phone = sessions.redeem_claim(claim.claim_secret)
        self.assertTrue(self.share())
        for name in ("socket.socket", "socket.getaddrinfo", "server.ask_model"):
            spy = self.enterContext(patch(name, side_effect=AssertionError("no sockets or model calls")))
            self.addCleanup(spy.assert_not_called)

    def share(self, *tasks):
        return self.workspace.replace_status_scope(self.phone.device_id,
            thread_ids=frozenset({self.thread}), task_ids=frozenset(tasks), confirmed=True)

    def new_batch(self):
        request = uuid4().hex
        status, created = self.work.new_chat_batch(self.thread, {
            "request_id": request, "instruction": _FIXED, "expected": len(_PARTS),
            "files": [{"filename": name, "sha256": sha256(content).hexdigest()} for name, content in _PARTS],
        })
        self.assertEqual(status, 201)
        return request, created["batch_id"]

    def upload(self, request, task):
        for index, (name, body) in enumerate(_PARTS):
            self.work.upload(task, {"event_id": f"{request}:{index}", "filename": name,
                                    "data": b64encode(body).decode("ascii")})
        until = monotonic() + 4
        while monotonic() < until and self.work.status(task)["state"] not in ("failed", "complete"):
            sleep(.005)
        self.assertEqual(self.work.status(task)["state"], "complete")

    def status(self, target):
        data = self.workspace.transport.status(target, session_secret=self.phone.session_secret, origin_acceptable=True)
        return None if data is None else json.loads(data.body)

    def test_thread_link_neither_contains_task_grant_nor_original_consent(self):
        request, task = self.new_batch()
        self.upload(request, task)
        self.assertEqual(self.status("/api/assistant"), {"threads": [{"id": self.thread}], "alerts": []})
        self.assertEqual(self.status("/api/tasks"), {"tasks": []})
        self.assertIsNone(self.status(f"/api/tasks/{task}"))

        source = LocalMobileSourcePreview(self.workspace._grants, assistant=self.store, workbench=self.work)
        source_hash = sha256(_PARTS[0][1]).hexdigest()
        self.assertFalse(source.approve(self.phone.device_id, task, 0, source_hash, confirmed=True))
        self.assertTrue(self.share(task))
        self.assertEqual(self.status(f"/api/tasks/{task}"), {"batch_id": task, "state": "complete", "ready": 3, "expected": 3,
                         "files": [{"index": index, "status": "ready"} for index in range(3)]})
        self.assertIsNone(source.preview(self.phone.session_secret, task, 0, trusted_origin=True))
        self.assertTrue(source.approve(self.phone.device_id, task, 0, source_hash, confirmed=True))
        self.assertEqual(source.preview(self.phone.session_secret, task, 0, trusted_origin=True),
                         {"text": _PARTS[0][1].decode()})
        # Replacement even with the same task ID must not restore a source grant.
        self.assertTrue(self.share(task))
        self.assertIsNone(source.preview(self.phone.session_secret, task, 0, trusted_origin=True))

    def test_desktop_manifest_is_never_eligible_for_native_attachment_admission(self):
        _, inline = self.new_batch()
        native = self.work.new({"instruction": _FIXED, "expected": 3})["batch_id"]
        self.work.link_chat_task(self.thread, {"task_id": native})
        self.assertFalse(_attachment_batch_preflight(self.work, self.thread, LoopbackAttachmentBatch(inline, 3)))
        self.assertTrue(_attachment_batch_preflight(self.work, self.thread, LoopbackAttachmentBatch(native, 3)))
        admission = open_first_party_attachment_admission(enabled=True, workspace=self.workspace,
                                                          assistant=self.store, thread_id=self.thread)
        self.addCleanup(admission.close)
        phone = PairedPhone(self.phone.device_id)
        self.assertIsNone(admission.grant(phone, thread_id=self.thread, task_id=inline, expected=3, confirmed=True))
        self.assertIsNotNone(admission.grant(phone, thread_id=self.thread, task_id=native, expected=3, confirmed=True))
        with self.work.lock:
            rows = self.work.db.execute("SELECT batch_id FROM native_attachment_reservations").fetchall()
        self.assertEqual([r[0] for r in rows], [native])

    def test_phone_transport_rejects_desktop_endpoint_even_for_paired_browser(self):
        endpoint = TrustedMobileEndpoint("https://127.0.0.1:48462")
        reader = ReadOnlyMobileProtocol(endpoint, self.workspace.transport)
        target = _DESKTOP.format(thread=self.thread)
        headers = (("Host", endpoint.authority), ("Origin", endpoint.origin),
                   ("Cookie", "__Host-dot-mobile=" + self.phone.session_secret),
                   ("Content-Type", "application/json"), ("Content-Length", "2"))
        extra = {"received_on": endpoint, "method": "POST", "raw_target": target, "headers": headers, "body": b"{}"}
        self.assertEqual(reader.reply(**extra).status, 403)
        for limits in (_LIMITS, {**_LIMITS, **_ATTACHMENT_LIMITS}):
            raw = f"POST {target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers)
            conn = Mock()
            conn.recv.side_effect = BytesIO((raw + "\r\n{}").encode("ascii")).read
            self.assertIsNone(_read_request(conn, endpoint, monotonic() + 1, limits))
        for target in (f"/api/assistant/threads/{self.thread}/task-links",
                       f"/api/assistant/threads/{self.thread}/attachment-batches"):
            self.assertIsNone(self.status(target))
            conn = Mock()
            conn.recv.side_effect = BytesIO(
                f"GET {target} HTTP/1.1\r\nHost: {endpoint.authority}\r\n\r\n".encode("ascii")).read
            self.assertIsNone(_read_request(conn, endpoint, monotonic() + 1))

    def test_outbound_prepares_one_current_prompt_without_linked_desktop_attachment_data(self):
        request, task = self.new_batch()
        self.upload(request, task)
        self.store.append(self.thread, "user", "not part of the current model request")
        wire = Mock(spec=["poll_verified", "publish"])
        peer = DesktopOutboundPeer("fixture", "desktop", "phone", "session")
        model = LoopbackMobileTextProvider("fixture", enabled=True)
        client = open_desktop_outbound_client(enabled=True, workspace="fixture", assistant=self.store,
            workbench=self.work, local_model=model, peer=peer, thread_id=self.thread, transport=wire)
        self.addCleanup(client.close)
        self.assertTrue(client.confirm(client.review, confirmed=True))
        prompt = "仅当前合成请求"
        wire.poll_verified.side_effect = lambda route: VerifiedDelivery(route, str(uuid4()), prompt, monotonic() + 3)
        with patch.object(model, "_request", side_effect=LocalMobileTextUnavailable("fixture not dispatched")) as checked:
            self.assertIsNone(client.run_once())
            checked.assert_called_once()
            self.assertEqual(checked.call_args.args[0], (prompt,))
        wire.publish.assert_not_called()
