"""Real paired page, isolated TLS and SQLite. Inject only response loss/delay.

Run: bash evidence/mobile/run_webkit_relay_draft.sh attachment-read-retry
Not a real handset, provider, LAN or desktop file-sharing test.
"""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from mobile_first_party_attachment_protocol import (
    ATTACHMENT_BOOTSTRAP_ROUTE as BATCH, ATTACHMENT_RESULT_BOOTSTRAP_ROUTE as GRANT,
    ATTACHMENT_RESULT_READ_ROUTE as READ, ATTACHMENT_UPLOAD_ROUTE as UPLOAD,
)
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class RetryTests(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def test_retry_lost_result_without_upload_or_message_and_require_same_grant(self):
        task = self.work.new({"instruction": "查原文字段：编号", "expected": 1})["batch_id"]
        self.work.link_chat_task(self.shared, {"task_id": task})
        with ExitStack() as stack:
            temp = Path(stack.enter_context(TemporaryDirectory()))
            p = temp/"交接.txt"
            p.write_text("编号：本地-003\n", encoding="utf-8")
            port, model = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12),
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task, 1), confirm_loopback_attachments=True))
            real_emit = host._server._emit
            seen, lock = [], Lock()
            drop, hold = set(), set()
            held, release = Event(), Event()
            stack.callback(release.set)

            def emit(conn, target, reply, body):
                with lock:
                    seen.append(target)
                    truncate, wait = target in drop, target in hold
                if reply.status == 200 and truncate:
                    # Genuine result already computed; socket closes before the promised body.
                    conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                    return
                if wait:
                    held.set()
                    if not release.wait(10):
                        return
                return real_emit(conn, target, reply, body)

            stack.enter_context(patch.object(host._server, "_emit", new=emit))
            b = fixture.TouchWindow(stack, self.cert)
            b.size(320, 568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value="+json.dumps(invite.secret)+";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length", "owner compare")
            comp = host.pairing.snapshot().comparison
            b.expect("document.querySelector('#comparison-code').textContent==="+json.dumps(comp.code), "pair code")
            self.assertTrue(host.pairing.approve(comp, comp.code))
            b.act("document.querySelector('#redeem-action').click()")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "paired")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            owner = host.attachment_controls
            self.assertTrue(owner.grant(phone, confirmed=True))
            b.activate("#connection-action")
            b.expect("document.querySelector('#attachment-choose').getClientRects().length", "upload consent")
            b.pick([p])
            b.activate("#attachment-upload")
            end = monotonic()+6
            while self.counts(task) != (1, 1, 1, 1) and monotonic() < end:
                b.spin(.05)
            self.assertEqual(self.counts(task), (1, 1, 1, 1))
            # No result grant yet: a confirmed upload remains complete through
            # a dropped status check, without exposing a result or upload button.
            batch_status = "document.getElementById('attachment-status')"
            b.expect(batch_status+".textContent.includes('电脑已收齐')", "upload receipt")
            with lock:
                drop.add(BATCH)
            b.activate("#connection-action")
            b.expect(batch_status+".textContent.includes('此前已确认收齐')"
                     +" && document.getElementById('attachment-result').hidden"
                     +" && document.getElementById('attachment-retry').hidden", "ungranted receipt lost")
            with lock:
                self.assertEqual((seen.count(READ), seen.count(UPLOAD), seen.count(SEND_ROUTE)), (0, 1, 0))
                drop.clear()
            self.assertTrue(owner.grant_result(phone, confirmed=True))
            b.activate("#connection-action")
            button = "document.getElementById('attachment-open-result')"
            fields = "document.getElementById('attachment-result-fields')"
            status = "document.getElementById('attachment-result-status')"
            ordinary = button+".getClientRects().length && "+button+".textContent==='查看结果'"
            retry = button+".getClientRects().length && "+button+".textContent==='重新查看结果' && "+status+".textContent.includes('不会重传附件') && !"+fields+".children.length"
            b.expect(ordinary, "read ready")

            def count(path):
                with lock:
                    return seen.count(path)

            def set_drop(*paths):
                with lock:
                    drop.clear()
                    drop.update(paths)

            self.assertEqual(count(READ), 0)
            # Even before the first tap, transient loss of either bootstrap
            # must not erase a known receipt or turn it into an upload retry.
            for lost in (BATCH, GRANT):
                set_drop(lost)
                polls = count(lost)
                b.activate("#connection-action")
                end = monotonic()+3
                while count(lost) == polls and monotonic() < end:
                    b.spin(.05)
                self.assertGreater(count(lost), polls)
                b.expect(retry+" && !document.getElementById('attachment-retry').getClientRects().length", "pre-open poll lost result card")
                self.assertEqual((count(READ), count(UPLOAD), count(SEND_ROUTE)), (0, 1, 0))
                # Refreshing reachability alone is not a read; a new page only
                # bootstraps, so the next iteration starts at the ordinary card.
                set_drop()
                b.navigate(host.origin+"/mobile/chat/")
                b.expect(ordinary+" && !"+fields+".children.length", "known unopened receipt")
                self.assertEqual(count(READ), 0)
            set_drop(READ)
            b.activate("#attachment-open-result")
            b.expect(retry, "lost result should show read-only retry without fields")
            self.assertEqual(count(READ), 1)
            # Offline status check cannot turn this into a failed upload.
            set_drop(BATCH)
            polls = count(BATCH)
            b.activate("#connection-action")
            end = monotonic()+3
            while count(BATCH) == polls and monotonic() < end:
                b.spin(.05)
            self.assertGreater(count(BATCH), polls)
            b.spin(.2)
            b.expect(retry+" && !document.getElementById('attachment-retry').getClientRects().length", "upload retry shown")
            # Lost bootstrap performs no READ or send. A second explicit click
            # must freshly bootstrap before reading the exact same grant.
            set_drop(GRANT)
            grants = count(GRANT)
            b.activate("#attachment-open-result")
            b.expect(retry, "lost consent refresh should keep retry")
            self.assertGreater(count(GRANT), grants)
            self.assertEqual(count(READ), 1)
            set_drop()
            b.activate("#attachment-open-result")
            b.expect(fields+".textContent.includes('本地-003') && document.activeElement.id==='attachment-result-title'", "confirmed read")
            self.assertEqual(count(READ), 2)

            # A person selecting an exact value to copy must not lose the
            # selection during an ordinary background refresh of this grant.
            # No polling invocation or DOM rendering is mocked.
            b.act("const p=document.querySelector('#attachment-result-fields p');"
                  "const s=getSelection(),r=document.createRange();r.selectNodeContents(p);"
                  "s.removeAllRanges();s.addRange(r)")
            selected="getSelection().toString()==='本地-003'"
            b.expect(selected, "selected displayed literal")
            grants = count(GRANT)
            end = monotonic()+13
            while count(GRANT) == grants and monotonic() < end:
                b.spin(.05)
            self.assertGreater(count(GRANT), grants, "normal result-grant poll did not run")
            b.expect(selected+" && "+fields+".contains(getSelection().anchorNode)",
                     "background poll cleared the visible literal selection")
            self.assertEqual((count(READ), count(UPLOAD), count(SEND_ROUTE)), (2, 1, 0))

            # A replacement grant on the exact same batch cannot inherit old
            # fields, a selection, or consent to read the new generation.
            self.assertTrue(owner.revoke_result(phone, confirmed=True))
            self.assertTrue(owner.grant_result(phone, confirmed=True))
            b.act("window.dispatchEvent(new Event('focus'))")
            b.expect(ordinary+" && !"+fields+".children.length && !getSelection().toString()",
                     "new grant cleared selected field and requires another click")
            self.assertEqual(count(READ), 2)

            # A reload discards fields/retry. Its bootstrap must never auto-read them.
            b.act("document.documentElement.dataset.beforeResultReload='1'")
            b.expect("document.documentElement.dataset.beforeResultReload==='1'", "old document marked")
            b.navigate(host.origin+"/mobile/chat/")
            b.expect("!document.documentElement.dataset.beforeResultReload && "+ordinary
                     +" && !"+fields+".children.length", "fresh page")
            self.assertEqual(count(READ), 2)
            set_drop(READ)
            b.activate("#attachment-open-result")
            b.expect(retry, "second lost read")
            self.assertTrue(owner.revoke_result(phone, confirmed=True))
            self.assertTrue(owner.grant_result(phone, confirmed=True))
            set_drop()
            b.activate("#attachment-open-result")
            b.expect(ordinary+" && !"+fields+".children.length", "new generation requires own click")
            self.assertEqual(count(READ), 3)
            # A delayed valid response from the OLD page must not populate the new
            # page after its owner has revoked access. No raw fields are retained.
            with lock:
                hold.add(READ)
            b.activate("#attachment-open-result")
            self.assertTrue(held.wait(2))
            self.assertTrue(owner.revoke_result(phone, confirmed=True))
            b.navigate(host.origin+"/mobile/chat/")
            b.expect("document.getElementById('attachment-status')?.textContent.includes('电脑已收齐') && document.getElementById('attachment-result').hidden", "revoked after refresh")
            release.set()
            b.spin(.3)
            b.expect("document.getElementById('attachment-result').hidden && !"+fields+".textContent && !localStorage.length && !sessionStorage.length", "late read disclosed fields")
            self.assertEqual((count(READ), count(UPLOAD), count(SEND_ROUTE)), (4, 1, 0))
            self.assertEqual(self.counts(task), (1, 1, 1, 1))
            self.assertEqual(self.app.history(self.shared), [])
            self.assertEqual(model(), ())


if __name__ == "__main__":
    unittest.main()
