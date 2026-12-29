"""Real WebKit reading ordinary, explicitly released synthetic attachment fields."""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from mobile_first_party_attachment_protocol import ATTACHMENT_RESULT_READ_ROUTE, ATTACHMENT_UPLOAD_ROUTE
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider


class ExactReader(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def test_read_and_select_distinct_literals_on_narrow_phone(self):
        fields = ("Part ID", "Part  ID")
        values = ("Box 7 " + "R" * 65, "Box  7 " + "R" * 65)
        names = ("Parts A.txt", "Parts  A.txt")
        task = self.work.new({"instruction": "查原文字段：" + "、".join(fields), "expected": 2})["batch_id"]
        self.work.link_chat_task(self.shared, {"task_id": task})
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            paths = [folder / name for name in names]
            for i, path in enumerate(paths):
                path.write_text("合成记录\n" + fields[i] + "：" + values[i] + "\n", encoding="utf-8")
            port, model = stack.enter_context(fixture._synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True),
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task, 2), confirm_loopback_attachments=True))
            seen, lock = [], Lock()
            emit = host._server._emit
            def observe(conn, route, reply, body):
                with lock:
                    seen.append(route)
                return emit(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", new=observe))
            b = fixture.TouchWindow(stack, self.cert)
            b.size(320, 568)
            b.navigate(host.origin + "/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value=" + json.dumps(invite.secret) +
                  ";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden", "pair code")
            comp = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp, comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "paired")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertTrue(host.attachment_controls.grant(phone, confirmed=True))
            b.activate("#connection-action")
            b.expect("document.querySelector('#attachment-choose').getClientRects().length", "upload available")
            b.pick(paths)
            b.act("window.all=s=>Array.from(document.querySelectorAll(s));"
                  "window.eq=(a,b)=>JSON.stringify(a)===JSON.stringify(b);"
                  "window.namesSeen=all('#attachment-files li').map(e=>e.innerText)")
            b.activate("#attachment-upload")
            end = monotonic() + 6
            while self.counts(task) != (2, 1, 1, 1) and monotonic() < end:
                b.spin(.05)
            self.assertEqual(self.counts(task), (2, 1, 1, 1))
            self.assertTrue(host.attachment_controls.grant_result(phone, confirmed=True))
            b.activate("#connection-action")
            b.expect("document.querySelector('#attachment-open-result').getClientRects().length", "separate consent")
            b.activate("#attachment-open-result")
            b.expect("all('#attachment-result-fields li').length===2", "returned both fields")
            b.act("window.rows=all('#attachment-result-fields li');"
                  "window.parts=s=>rows.map(e=>e.querySelector(s));"
                  "window.read=(s,k)=>parts(s).map(e=>e[k]);"
                  "window.selectText=e=>{let r=document.createRange();r.selectNodeContents(e);"
                  "getSelection().removeAllRanges();getSelection().addRange(r);return getSelection().toString()}")
            b.expect("eq(read('strong','textContent')," + json.dumps(fields) + ")&&"
                     "eq(read('p','textContent')," + json.dumps(values) + ")&&"
                     "eq(read('small','innerText'),['附件 1 · 第 2 行','附件 2 · 第 2 行'])",
                     "original labels, values and exact ordered source slots reached the reader")
            b.expect("rows.every(e=>e.scrollWidth<=e.clientWidth)&&document.documentElement.scrollWidth<=innerWidth",
                     "long original identifiers wrap on narrow screen")
            # innerText and real Range selection examine WebKit's rendered
            # text (not only textContent, which is already correct on the red base).
            b.expect("eq(namesSeen," + json.dumps(names) + ")&&eq(read('strong','innerText')," +
                     json.dumps(fields) + ")&&eq(read('p','innerText')," + json.dumps(values) + ")&&"
                     "eq(parts('p').map(selectText)," + json.dumps(values) + ")",
                     "visible original filenames, field labels, and selectable values must not collapse distinct IDs")
            with lock:
                self.assertEqual(tuple(seen.count(r) for r in (ATTACHMENT_UPLOAD_ROUTE, ATTACHMENT_RESULT_READ_ROUTE,
                                                                  SEND_ROUTE)), (2, 1, 0))
            self.assertEqual(model(), ())
            self.assertEqual(self.app.history(self.shared), [])


if __name__ == "__main__":
    unittest.main()
