"""Synthetic narrow WebKit phone: collection is not field verification."""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_attachment_protocol import (
    ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, ATTACHMENT_RESULT_READ_ROUTE, ATTACHMENT_UPLOAD_ROUTE)
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider


class OutcomeReader(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def check_outcome(self, labels, summaries, displays, *, large_reader=False, copy_receipt=False):
        task = self.work.new({"instruction": "查原文字段：" + "、".join(labels), "expected": 2})["batch_id"]
        self.work.link_chat_task(self.shared, {"task_id": task})
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory()))
            paths = []
            for slot, contents in enumerate(("编号：A007\n多选：甲\n空值： \n", "负责人：乙\n多选：丙\n")):
                path = root / str(slot) / ("monthly-register-" * 8 + ".txt")
                path.parent.mkdir()
                path.write_text(contents, encoding="utf8")
                paths.append(path)
            port, model = stack.enter_context(fixture._synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True),
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task, 2), confirm_loopback_attachments=True))
            b = fixture.TouchWindow(stack, self.cert)
            b.size(320, 568)
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            settings = bind(wk, "webkit_web_view_get_settings", c_void_p, c_void_p)(b.view)
            bind(wk, "webkit_settings_set_default_font_size", None, c_void_p, c_uint)(settings, 24)
            b.navigate(host.origin + "/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pairing ready")
            invitation = host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value=" + json.dumps(invitation.secret)
                  + ";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden", "comparison ready")
            pair = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(pair, pair.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "phone paired")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertTrue(host.attachment_controls.grant(phone, confirmed=True))
            b.activate("#connection-action")
            b.expect("document.querySelector('#attachment-choose:not(:disabled)')?.getClientRects().length", "picker ready")
            b.act("window.el=id=>document.getElementById(id);window.count=path=>performance."
                  "getEntriesByType('resource').filter(r=>new URL(r.name).pathname===path).length")
            b.act("el('attachment-choose').scrollIntoView({block:'center'});el('attachment-choose').focus()")
            b.expect("document.hasFocus()&&document.activeElement===el('attachment-choose')&&"
                     "!el('attachment-choose').disabled", "native chooser action ready for keyboard")
            b.pick(paths)
            b.expect("el('attachment-files').children.length===2&&"
                     "[...el('attachment-files').children].every(e=>e.textContent===" + json.dumps(paths[0].name)
                     + ")", "both same-name originals are selected")
            b.activate("#attachment-upload")
            b.expect("el('attachment-status').textContent.includes('电脑已收齐 2 个附件')", "collection receipt")
            self.assertEqual(self.counts(task), (2, 1, 1, 1))
            self.assertTrue(host.attachment_controls.grant_result(phone, confirmed=True))
            b.activate("#connection-action")
            b.expect("el('attachment-open-result').getClientRects().length&&"
                     "!el('attachment-result-status').textContent.includes('原值可核对')&&"
                     "count(" + json.dumps(ATTACHMENT_RESULT_READ_ROUTE) + ")===0", "no result before opening")
            b.expect("!el('attachment-result-guide').getClientRects().length", "desktop handoff is not shown before opening")
            if large_reader:
                ui = Input(stack, b)
                set_size = bind(wk, "webkit_settings_set_default_font_size", None, c_void_p, c_uint)
                b.act("el('attachment-open-result').focus()")
                for width, size in ((320, 32), (390, 32), (320, 16)):
                    b.size(width, 568)
                    set_size(settings, size)
                    b.expect(f"innerWidth==={width} && getComputedStyle(document.documentElement).fontSize==='{size}px'",
                             "preferred reader size applied before disclosure")
                    geometry = ui.read("""(()=>{
                        const title=el('attachment-result-title'),action=el('attachment-open-result'),
                              row=title.closest('.fp-result-heading'),range=document.createRange();
                        range.selectNodeContents(title); const r=row.getBoundingClientRect(),
                              rects=[...range.getClientRects()],a=action.getBoundingClientRect();
                        return [new Set(rects.map(b=>Math.round(b.top))).size,
                            rects.every(b=>b.left>=r.left-1 && b.right<=r.right+1),
                            a.left>=r.left-1 && a.right<=r.right+1 && a.width>=44 && a.height>=44,
                            document.activeElement.id, count(""" + json.dumps(ATTACHMENT_RESULT_READ_ROUTE) + """)];
                    })()""", "attachment heading and explicit read button at preferred text size")
                    self.assertEqual(geometry,[1,True,True,'attachment-open-result',0],
                        f"{width}px/{size}px: title fits across its card; the read action must not squeeze it into fragments")
                set_size(settings, 24)
            b.activate("#attachment-open-result")
            b.expect("JSON.stringify([...el('attachment-result-fields').children].map(e=>e.querySelector('p').innerText))==="
                     + json.dumps(json.dumps(displays, ensure_ascii=False, separators=(",", ":"))),
                     "real browser renders the distinct individual outcomes")
            b.expect("el('attachment-result-status').innerText.startsWith(" + json.dumps(summaries) + ")",
                     "visible summary distinguishes verified field count from complete receipt")
            b.expect("document.activeElement===el('attachment-result-title')&&"
                     "el('attachment-result-status').scrollWidth<=el('attachment-result-status').clientWidth&&"
                     "document.documentElement.scrollWidth<=innerWidth",
                     "readable top-line result must distinguish proven fields from collection, preserving focus and width")
            if large_reader:
                bind(wk, "webkit_settings_set_default_font_size", None, c_void_p, c_uint)(settings, 32)
                for width, height in ((320, 568), (390, 844)):
                    with self.subTest(width=width):
                        b.size(width, height)
                        b.expect(f"getComputedStyle(document.documentElement).fontSize==='32px'&&innerWidth==={width}",
                                 "actual 200 percent type at phone width")
                        b.act("el('attachment-result-title').scrollIntoView({block:'start'})")
                        read = ui.read("""(()=>{
                            const first=el('attachment-result-fields').querySelector('li'),
                                  value=first.querySelector('p'),source=first.querySelector('small'),
                                  header=el('attachment-result-title');
                            const guide=el('attachment-result-guide'), list=el('attachment-result-fields');
                            return [header.getBoundingClientRect().top, value.getBoundingClientRect().top,
                                source.getBoundingClientRect().bottom, value.innerText, source.innerText,
                                document.activeElement.id, guide.getBoundingClientRect().top>=list.getBoundingClientRect().bottom,
                                guide.innerText.includes('下载结果与来源（Markdown）')];
                        })()""", "readable first field beneath the title")
                        self.assertLess(abs(read[0]), 2)
                        self.assertGreaterEqual(read[1], 0)
                        self.assertLessEqual(read[2], height,
                            "first verified value and its citation must fit below the title without a second scroll")
                        self.assertEqual(read[3:], ["A007", "附件 1 · 第 1 行", "attachment-result-title", True, True],
                            "desktop instructions remain available after fields, not before them")
            if copy_receipt:
                # A person copies a receipt while the separately authorized fields are on
                # screen. A routine metadata poll must not replace its selected text node
                # or announce a transient "unknown" in the polite live region.
                reader = Input(stack, b)
                b.act("""window.receipt=el('attachment-status');window.original=receipt.firstChild;
                    window.reading='已收齐 2 个附件';
                    const at=original.data.indexOf(reading);const r=document.createRange();
                    r.setStart(original,at);r.setEnd(original,at+reading.length);
                    const sel=getSelection();sel.removeAllRanges();sel.addRange(r);
                    window.receiptChanges=0;
                    new MutationObserver(records=>{receiptChanges+=records.length}).observe(
                        receipt,{childList:true,characterData:true,subtree:true});""")
                b.expect("getSelection().toString()===reading&&receipt.innerText.includes('已授权查看')&&"
                         "receipt.getAttribute('aria-live')==='polite'","selected part of the actual collection receipt")
                poll_count = "count(" + json.dumps(ATTACHMENT_RESULT_BOOTSTRAP_ROUTE) + ")"
                baseline = reader.read(poll_count, "completed metadata requests before reading")
                end = monotonic() + 13
                while reader.read(poll_count, "ordinary result metadata poll") == baseline and monotonic() < end:
                    b.spin(.15)
                self.assertGreater(reader.read(poll_count, "new completed metadata request"), baseline)
                self.assertEqual(reader.read("[receiptChanges,receipt.firstChild===original,getSelection().toString()]",
                                             "unchanged receipt after passive poll"),
                                 [0, True, "已收齐 2 个附件"])
                # A genuine change must still replace the stale authorization message
                # and retire the displayed fields without another result read.
                self.assertTrue(host.attachment_controls.revoke_result(phone, confirmed=True))
                b.activate("#connection-action")
                b.expect("receipt.innerText.includes('收齐不代表处理完成')&&"
                         "!el('attachment-result-fields').children.length&&el('attachment-result').hidden&&"
                         "receiptChanges>0","revoke clears the previous caption and disclosure")
            for route, times in ((ATTACHMENT_UPLOAD_ROUTE, 2), (ATTACHMENT_RESULT_READ_ROUTE, 1), (SEND_ROUTE, 0)):
                b.expect("count(" + json.dumps(route) + ")===" + str(times), "no implicit operation")
            self.assertEqual(model(), ())
            self.assertEqual(self.app.history(self.shared), [])

    def test_all_fields(self):
        self.check_outcome(["编号", "负责人"], "原值可核对：2/2 个字段。", ["A007", "乙"], copy_receipt=True)

    def test_partial(self):
        self.check_outcome(["编号", "遗漏", "多选", "空值"], "原值可核对：1/4 个字段；未找到 1 个，多处匹配 1 个，手机端不显示 1 个。",
                           ["A007", "未找到精确匹配", "找到多处，无法唯一确定", "此字段没有可在手机显示的值"], large_reader=True)

    def test_no_field_verified(self):
        self.check_outcome(["遗漏", "空值"], "原值可核对：0/2 个字段；未找到 1 个，手机端不显示 1 个。",
                           ["未找到精确匹配", "此字段没有可在手机显示的值"])


if __name__ == "__main__":
    unittest.main()
