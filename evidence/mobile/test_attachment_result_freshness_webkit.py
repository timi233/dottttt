"""Private WebKit + actual TLS/SQLite, exact separately reviewed result.

A valid old reply may already be on its way; a second metadata check must
never render it after a new native decision. No actual phone/model/file access.
"""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, local
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
import mobile_first_party_host as transport
from mobile_first_party_attachment_protocol import (
    ATTACHMENT_RESULT_BOOTSTRAP_ROUTE as GRANT,
    ATTACHMENT_RESULT_READ_ROUTE as READ,
    ATTACHMENT_UPLOAD_ROUTE as UPLOAD,
)
from mobile_first_party_chat import SEND_ROUTE
from mobile_loopback_text_provider import LoopbackMobileTextProvider


OPEN = "#attachment-open-result"
FIELDS = "document.querySelector('#attachment-result-fields')"
BUTTON = "document.querySelector('#attachment-open-result')"
VISIBLE = BUTTON + ".getClientRects().length && !" + FIELDS + ".children.length"
VALUE = "本地-003"


class FreshnessTests(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def test_held_authorized_packet_is_not_displayed_after_native_replacement(self):
        task = self.work.new({"instruction": "查原文字段：编号", "expected": 1})["batch_id"]
        self.work.link_chat_task(self.shared, {"task_id": task})
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            original = folder / "交接.txt"
            original.write_text("编号：" + VALUE + "\n非共享原文：隔离哨兵甲\n", encoding="utf-8")
            host = stack.enter_context(transport.open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                local_model=LoopbackMobileTextProvider("unused", 1, enabled=True),
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                loopback_attachment_batch=transport.LoopbackAttachmentBatch(task, 1),
                confirm_loopback_attachments=True))
            held, release = Event(), Event()
            stack.callback(release.set)
            lock = Lock()
            events, sent = [], []
            context = local()
            gate = {"phase": None, "drop_boot": False}
            actual_emit, actual_send = host._server._emit, transport._send

            def emit(conn, target, reply, body):
                context.target = target
                with lock:
                    events.append((target, reply.status))
                    pause = target == READ and reply.status == 200 and gate["phase"] == "before"
                    drop = target == GRANT and reply.status == 200 and gate["drop_boot"]
                if pause:
                    held.set()
                    if not release.wait(4):
                        return
                if drop:
                    # Genuine metadata was produced but delivery failed.
                    return
                return actual_emit(conn, target, reply, body)

            def send(conn, reply):
                # Executed AFTER the ordinary transport's final authority
                # check. The browser receives the already-produced packet.
                with lock:
                    pause = (reply.status == 200 and b'"result_scope"' in reply.body
                             and b'"fields"' in reply.body and gate["phase"] == "after")
                if pause:
                    held.set()
                    if not release.wait(4):
                        return
                actual_send(conn, reply)
                with lock:
                    sent.append((getattr(context, "target", None), reply.status))

            stack.enter_context(patch.object(host._server, "_emit", new=emit))
            stack.enter_context(patch.object(transport, "_send", new=send))
            b = fixture.TouchWindow(stack, self.cert)
            b.size(320, 568)
            b.navigate(host.origin + "/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value="+json.dumps(invite.secret)
                  +";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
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
            b.pick([original])
            b.activate("#attachment-upload")
            until = monotonic() + 6
            while self.counts(task) != (1, 1, 1, 1) and monotonic() < until:
                b.spin(.05)
            self.assertEqual(self.counts(task), (1, 1, 1, 1))
            self.assertTrue(owner.grant_result(phone, confirmed=True))
            b.activate("#connection-action")
            b.expect(VISIBLE, "separately granted result, not read")
            def watch():
                b.act("window.disclosedOld=false;new MutationObserver(()=>{"
                      "if("+FIELDS+".textContent.includes("+json.dumps(VALUE)+")) window.disclosedOld=true;"
                      "}).observe("+FIELDS+",{childList:true,subtree:true,characterData:true})")

            def fresh_page():
                b.navigate(host.origin + "/mobile/chat/")
                b.expect(VISIBLE, "fresh result action without disclosure")
                watch()

            def reset_gate(phase):
                held.clear()
                release.clear()
                with lock:
                    gate.update(phase=phase, drop_boot=False)

            def assert_sent(*statuses):
                with lock:
                    got = [status for target, status in sent if target == READ]
                self.assertEqual(got, list(statuses))

            watch()

            def count(route):
                with lock:
                    return sum(path == route for path, _ in events)

            # Genuine old 200 reaching the browser after revoke/regrant of the
            # very same batch. The packet may arrive; not one DOM disclosure.
            with lock: gate["phase"] = "after"
            b.activate(OPEN)
            self.assertTrue(held.wait(2), "real authorized packet not held")
            self.assertTrue(owner.revoke_result(phone, confirmed=True))
            self.assertTrue(owner.grant_result(phone, confirmed=True))
            with lock: gate["phase"] = None
            release.set()
            b.expect(VISIBLE + " && !window.disclosedOld && " + BUTTON
                     +".getAttribute('aria-disabled')!=='true'", "retired old result appeared on same document")
            self.assertEqual((count(READ), count(UPLOAD), count(SEND_ROUTE)), (1, 1, 0))

            # Replacement must require a new click and show only exact field.
            b.activate(OPEN)
            b.expect(FIELDS + ".textContent.includes("+json.dumps(VALUE)+")"
                     +" && !document.body.textContent.includes('隔离哨兵甲')",
                     "explicit newly shared field only")
            self.assertEqual((count(READ), count(UPLOAD), count(SEND_ROUTE)), (2, 1, 0))
            # Ordinary source routes must never become accessible through the
            # phone TLS host despite the original task and result permission.
            paths = ["/api/tasks/"+task+"/sources/0"+suffix
                     for suffix in ("", "/download", "/cell", "/cells", "/table")]
            b.act("window.sourceAudit=null;Promise.all("+json.dumps(paths)+".flatMap(p=>"
                  "['GET','POST'].map(m=>fetch(p,{method:m,mode:'same-origin',credentials:'same-origin',"
                  "cache:'no-store',referrerPolicy:'strict-origin',"
                  "...(m==='POST'?{headers:{'Content-Type':'application/json'},body:'{}'}:{})})"
                  ".then(async r=>r.status===403&&(await r.json()).status==='denied'))))"
                  ".then(x=>window.sourceAudit=x.every(Boolean)).catch(()=>window.sourceAudit=false)")
            b.expect("window.sourceAudit===true", "ordinary source routes denied over real phone TLS")
            self.assertEqual((count(READ), count(UPLOAD), count(SEND_ROUTE)), (2, 1, 0))
            assert_sent(200, 200)
            # If revoke happens BEFORE the final transport check, even the
            # response bytes must be denied, not just the rendered content.
            fresh_page()
            reset_gate("before")
            b.activate(OPEN)
            self.assertTrue(held.wait(2), "read not held before egress")
            self.assertTrue(owner.revoke_result(phone, confirmed=True))
            self.assertTrue(owner.grant_result(phone, confirmed=True))
            with lock: gate["phase"] = None
            release.set()
            b.expect("document.querySelector('#attachment-result').hidden && !window.disclosedOld"
                     +" && !"+FIELDS+".children.length", "revoked before egress")
            assert_sent(200, 200, 403)
            b.activate("#connection-action")
            b.expect(VISIBLE, "new native grant needs new click")

            # Current scoped manifest metadata must also survive the final
            # egress check. Mutation is confined to this disposable database.
            reset_gate("before")
            b.activate(OPEN)
            self.assertTrue(held.wait(2), "manifest case not held before egress")
            with self.work.lock:
                self.work.db.execute("UPDATE files SET filename=? WHERE batch_id=?",
                                     ("替换名.txt", task))
            try:
                with lock: gate["phase"] = None
                release.set()
                b.expect("document.querySelector('#attachment-result').hidden && !window.disclosedOld",
                         "changed authenticated manifest denied before wire delivery")
                assert_sent(200, 200, 403, 403)
            finally:
                with self.work.lock:
                    self.work.db.execute("UPDATE files SET filename=? WHERE batch_id=?",
                                         ("交接.txt", task))

            # Lost metadata AFTER a positive result can only expose a retry
            # affordance. No second result READ until a new explicit click.
            b.activate("#connection-action")
            b.expect(VISIBLE, "restored exact metadata")
            reset_gate("after")
            b.activate(OPEN)
            self.assertTrue(held.wait(2), "result not held after egress")
            with lock: gate.update(phase=None, drop_boot=True)
            release.set()
            b.expect(VISIBLE + " && !window.disclosedOld && " + BUTTON
                     +".textContent==='重新查看结果'", "lost final metadata offers read-only retry")
            assert_sent(200, 200, 403, 403, 200)
            self.assertEqual((count(READ), count(UPLOAD), count(SEND_ROUTE)), (5, 1, 0))
            with lock: gate["drop_boot"] = False
            b.activate(OPEN)
            b.expect(FIELDS+".textContent.includes("+json.dumps(VALUE)+")", "new explicit read after lost freshness")
            assert_sent(200, 200, 403, 403, 200, 200)
            self.assertEqual((count(READ), count(UPLOAD), count(SEND_ROUTE)), (6, 1, 0))
            self.assertEqual(self.counts(task), (1, 1, 1, 1))
            self.assertEqual(self.app.history(self.shared), [])
            b.expect("!localStorage.length&&!sessionStorage.length", "no private result storage")


if __name__ == "__main__":
    unittest.main()
