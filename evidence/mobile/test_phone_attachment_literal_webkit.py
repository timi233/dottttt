"""Real WebKit reading ordinary, explicitly released synthetic attachment fields."""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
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
        self.read_literals(fields, values, names)

    def test_numeric_suffix_and_dash_read_in_the_original_field_direction(self):
        self.read_literals(("منفذ 17-", "Gate 29-"), ("رصيف 28-", "Stand 36-"),
                           ("رصيف 28-.txt", "Stand 36-.txt"), direction=True)

    def read_literals(self, fields, values, names, *, direction=False):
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
            if direction:
                self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            self.assertTrue(host.attachment_controls.grant(phone, confirmed=True))
            b.activate("#connection-action")
            b.expect("document.querySelector('#attachment-choose').getClientRects().length", "upload available")
            if direction:
                b.expect("document.querySelector('[data-el=draft]:not(:disabled)')", "editable chat")
                b.act("window.d=document.querySelector('[data-el=draft]');d.value='对照表格，不要发送';"
                      "d.dispatchEvent(new Event('input',{bubbles:true}));d.setSelectionRange(1,4,'backward')")
            b.pick(paths)
            b.act("window.all=s=>Array.from(document.querySelectorAll(s));"
                  "window.eq=(a,b)=>JSON.stringify(a)===JSON.stringify(b);"
                  "window.namesSeen=all('#attachment-files li').map(e=>e.innerText)")
            if direction:
                # The review list contains literal basenames, unlike the Chinese
                # action captions. In an Arabic name, the final Latin extension
                # belongs to the left of the numeric stem; Latin stays LTR.
                ui = Input(stack, b)
                for width in (320, 390):
                    b.size(width, 568)
                    coordinates = ui.read("""all('#attachment-files li').map(el=>{
                        const n=el.firstChild, rect=i=>{const r=document.createRange();
                            r.setStart(n,i);r.setEnd(n,i+1);const b=r.getBoundingClientRect();
                            return [b.x+b.width/2,b.y]};
                        return [rect(n.data.search(/[0-9]/)),rect(n.length-1)]
                    })""", "digit and extension of each ordered selected filename")
                    for i, ((digit, yd), (suffix, ys)) in enumerate(coordinates):
                        self.assertLessEqual(abs(yd - ys), 1)
                        if i == 0:
                            self.assertLess(suffix, digit, f"{width}px: Arabic basename extension on wrong side: {coordinates}")
                        else:
                            self.assertGreater(suffix, digit, f"{width}px: Latin basename extension on wrong side")
                    self.assertEqual(ui.read("all('#attachment-files li').map(e=>e.innerText)", "unmodified names"),
                                     list(names))
                # The same literal appears inside Chinese replace/remove buttons.
                # Index the rendered text, not a specific markup shape.
                b.activate("#attachment-correction summary")
                b.expect("document.querySelectorAll('#attachment-replace-options button').length===2", "current file choices")
                for width in (320, 390):
                    b.size(width, 568)
                    for group in ("replace", "remove", "move"):
                        buttons = ui.read("""all('#attachment-""" + group + """-options button').map(el=>{
                            const text=el.textContent, start=text.indexOf(' · ')+3;
                            const end=text.indexOf('（',start);
                            const glyph=at=>{
                                const walk=document.createTreeWalker(el,NodeFilter.SHOW_TEXT);
                                let n;
                                while(n=walk.nextNode()){
                                    if(at>=n.length){at-=n.length;continue}
                                    const r=document.createRange();r.setStart(n,at);r.setEnd(n,at+1);
                                    const b=r.getBoundingClientRect();return [b.x+b.width/2,b.y];
                                }
                            };
                            return [text.slice(start,end),glyph(start+text.slice(start,end).search(/[0-9]/)),glyph(end-1)];
                        })""", "rendered extension relative to digits within each action")
                        self.assertEqual([row[0] for row in buttons], list(names[1:] if group=="move" else names))
                        for name, (digit, dy), (suffix, sy) in buttons:
                            self.assertLessEqual(abs(dy-sy), 1, f"one line in this sample: {buttons}")
                            if name==names[0]:
                                self.assertLess(suffix, digit, f"{width}px: {group} reverses the Arabic filename's extension")
                            else:
                                self.assertGreater(suffix, digit, f"{width}px: {group} reverses the Latin filename's extension")
                b.activate("#attachment-correction summary")
                b.expect("d.value==='对照表格，不要发送'&&d.selectionStart===1&&d.selectionEnd===4&&d.selectionDirection==='backward'",
                         "reviewing action names leaves the chat draft intact")
                self.assertEqual(self.counts(task), (0, 0, 1, 0))
            b.activate("#attachment-upload")
            end = monotonic() + 6
            while self.counts(task) != (2, 1, 1, 1) and monotonic() < end:
                b.spin(.05)
            self.assertEqual(self.counts(task), (2, 1, 1, 1))
            b.expect("document.querySelector('#attachment-status').textContent.includes('电脑已收齐 2 个附件')", 'complete upload receipt')
            self.assertTrue(host.attachment_controls.grant_result(phone, confirmed=True))
            if direction:
                b.act("dispatchEvent(new Event('focus'))")
            else:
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
            if direction:
                ui = Input(stack, b)
                wk = CDLL("libwebkit2gtk-4.1.so.0")
                settings = bind(wk, "webkit_web_view_get_settings", c_void_p, c_void_p)(b.view)
                set_size = bind(wk, "webkit_settings_set_default_font_size", None, c_void_p, c_uint)
                for width, size in ((320, 16), (320, 32), (390, 32)):
                    b.size(width, 568)
                    set_size(settings, size)
                    b.expect(f"innerWidth==={width} && getComputedStyle(document.documentElement).fontSize==='{size}px'",
                             "actual requested viewport and type size")
                    # The final dash follows two still-LTR digits on the LEFT
                    # for the Arabic field and on the RIGHT for the English field.
                    for tag in ("strong", "p"):
                        geometry = ui.read("parts(" + json.dumps(tag) + """).map(el=>{
                          const n=el.firstChild, x=off=>{const r=document.createRange();
                            r.setStart(n,n.length-off);r.setEnd(n,n.length-off+1);
                            const b=r.getBoundingClientRect();return [b.x+b.width/2,b.y]};
                          return [x(3),x(2),x(1)]})""", "displayed digit and punctuation positions")
                        for i, ((first, y1), (second, y2), (dash, y3)) in enumerate(geometry):
                            # Font fallback can shift glyph tops by a fractional
                            # pixel on one typographic line, never a whole row.
                            self.assertLessEqual(max(y1, y2, y3) - min(y1, y2, y3), 1)
                            self.assertLess(first, second)
                            if i == 0:
                                self.assertLess(dash, first, f"Arabic {tag} read as LTR: {geometry}")
                            else:
                                self.assertGreater(dash, second, f"Latin {tag} read as RTL: {geometry}")
                    b.expect("eq(parts('strong').map(selectText)," + json.dumps(fields) + ")&&"
                             "eq(parts('p').map(selectText)," + json.dumps(values) + ")&&"
                             "d.value==='对照表格，不要发送'&&d.selectionStart===1&&d.selectionEnd===4&&"
                             "d.selectionDirection==='backward'&&document.documentElement.scrollWidth<=innerWidth",
                             "literal text, exact draft selection and page width are unchanged")
            with lock:
                self.assertEqual(tuple(seen.count(r) for r in (ATTACHMENT_UPLOAD_ROUTE, ATTACHMENT_RESULT_READ_ROUTE,
                                                                  SEND_ROUTE)), (2, 1, 0))
            self.assertEqual(model(), ())
            self.assertEqual(self.app.history(self.shared), [])


if __name__ == "__main__":
    unittest.main()
