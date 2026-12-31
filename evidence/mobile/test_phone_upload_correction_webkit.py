"""Before the first upload, identify the exact bad original(s) without discarding the rest.

Synthetic paired WebKit only; private TLS, native chooser, SQLite and no inference.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_first_party_attachment_protocol import ATTACHMENT_BOOTSTRAP_ROUTE, ATTACHMENT_UPLOAD_ROUTE


class UploadCorrection(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def exercise(self, *, duplicate):
        task=self.work.new({"instruction":"查原文字段：编号、负责人、日期","expected":3})["batch_id"]
        self.work.link_chat_task(self.shared,{"task_id":task})
        with ExitStack() as stack:
            root=Path(stack.enter_context(TemporaryDirectory()))
            paths = []
            for index, data in enumerate((b"ID: A", b"ID: C" if duplicate else b"ID: \xff", b"ID: C", b"ID: B")):
                folder = root / str(index)
                folder.mkdir()
                source = folder / "同名.txt"
                source.write_bytes(data)
                # Same name, byte count and timestamp; only explicit upload may read originals.
                os.utime(source, (1700000000,1700000000))
                paths.append(source)
            port,calls=stack.enter_context(fixture._synthetic_provider(lambda _:200))
            host=stack.enter_context(open_first_party_mobile_host(enabled=True,assistant=self.app,workbench=self.work,
                thread_id=self.shared,local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True),
                cert_file=self.cert,key_file=self.key,verify_private_directory=lambda _:True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task,3),confirm_loopback_attachments=True))
            orig,wire=host._server._emit,[]
            def emit(conn,route,reply,body):
                wire.append((route,reply.status))
                return orig(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,"_emit",emit))
            b=fixture.TouchWindow(stack,self.cert)
            b.size(390 if duplicate else 320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')","pair entry")
            invite=host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","compare")
            comp=host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'","no implicit send")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            self.assertTrue(host.attachment_controls.grant(phone,confirmed=True))
            b.activate("#connection-action")
            b.expect("document.querySelector('#attachment-choose:not(:disabled)')?.getClientRects().length","actual chooser")
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            b.expect("getComputedStyle(document.documentElement).fontSize==='32px'","actual 200% font")
            ui=Input(stack,b)
            b.act("window.q=id=>document.getElementById(id);window.reads=0;const read=File.prototype.arrayBuffer;"
                  "File.prototype.arrayBuffer=function(...args){++reads;return read.apply(this,args)}")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')","paired chat editor available")
            b.act("window.d=document.querySelector('[data-el=draft]');d.value='留给同一对话的草稿';"
                  "d.dispatchEvent(new Event('input',{bubbles:true}))")
            b.pick(paths[:3])
            b.expect("!q('attachment-upload').hidden&&reads===0","review alone reads no originals")
            b.act("d.setSelectionRange(2,5,'backward')")
            b.activate("#attachment-upload")
            b.expect("q('attachment-status').textContent.includes('上传')&&reads>0&&"
                     "!q('attachment-correction').hidden&&!q('attachment-upload').hidden&&"
                     "(q('attachment-status').textContent.includes('UTF-8')||q('attachment-status').textContent.includes('同名'))",
                     "local validation rejected a file before any upload")
            read_count = 3 if duplicate else 2
            notice = ui.read("q('attachment-status').innerText","why the upload was rejected")
            for fragment in (("第 2 份","第 3 份","同名") if duplicate else ("第 2 份","UTF-8")):
                self.assertIn(fragment,notice, f"which of three equal-metadata selections should the user change? {notice}")
            self.assertIn("移除",notice)
            b.expect("reads==="+str(read_count)+"&&q('attachment-correction').querySelector('summary').getBoundingClientRect().height>=44&&"
                     "q('attachment-status').scrollWidth<=q('attachment-status').clientWidth",
                     "non-destructive correction remains available and the reason wraps at 320px")
            # Follow the currently focused response using only the keyboard.
            # Enter must open the promised one-file correction, not clear all three.
            b.enter()
            self.assertEqual(ui.read("[q('attachment-correction').open,"
                                     "q('attachment-files').children.length,reads,d.value,"
                                     "d.selectionStart,d.selectionEnd,d.selectionDirection]",
                                     "what the next Return actually did"),
                             [True,3,read_count,'留给同一对话的草稿',2,5,'backward'])
            self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,SEND_ROUTE) for route,_ in wire))
            # Nothing on the device has changed. Reading the three nearly
            # identical choices takes time; let the normal nine-second
            # metadata poll finish rather than injecting a focus/refresh event.
            b.act("window.option=q('attachment-remove-options').children[1];option.focus();"
                  "window.reason=q('attachment-status').firstChild;window.repainted=0;new MutationObserver(()=>++repainted).observe("
                  "q('attachment-progress'),{attributes:true,attributeFilter:['value']})")
            before=sum(route==ATTACHMENT_BOOTSTRAP_ROUTE for route,_ in wire)
            end=monotonic()+12
            while sum(route==ATTACHMENT_BOOTSTRAP_ROUTE for route,_ in wire)==before and monotonic()<end:
                b.spin(.08)
            self.assertGreater(sum(route==ATTACHMENT_BOOTSTRAP_ROUTE for route,_ in wire),before)
            b.expect("repainted>0", "normal status refresh painted without another upload")
            self.assertEqual(ui.read("q('attachment-status').innerText", "correction after refresh"),notice)
            b.expect("document.activeElement===option&&q('attachment-correction').open&&q('attachment-status').firstChild===reason&&reads==="
                     +str(read_count)+"&&d.value==='留给同一对话的草稿'",
                     "same selection, no extra read, loss of focus or cleared draft")
            if not duplicate:
                # These originals all decode as UTF-8. Re-encoding cannot fix
                # them. Show an exact, actionable reason using no file text;
                # keep the same three slots, the chat selection and 0 writes.
                for width, name, payload, cause in (
                        (320, "空白.txt", b" \t\r\n", "没有正文"),
                        (390, "旧换行.txt", b"A\rB", "LF 或 CRLF"),
                        (320, "格式.txt", "甲\u200e乙".encode(), "控制或格式字符")):
                    b.size(width,568)
                    bad = root/name
                    bad.write_bytes(payload)
                    target = "#attachment-replace-options button:nth-child(2)"
                    b.pending=[bad]; b.activate(target)
                    b.expect("q('attachment-status').innerText.includes('已替换第 2 份')&&"
                             "!q('attachment-correction').open&&!q('attachment-upload').hidden",
                             "new selection retired the previous error, without removing siblings")
                    self.assertEqual(ui.read("reads","local replacement unopened"),read_count)
                    b.activate("#attachment-upload")
                    read_count += 2
                    b.expect("reads==="+str(read_count)+"&&!q('attachment-upload').hidden&&"
                             "document.activeElement===q('attachment-correction').querySelector('summary')",
                             "local review returned to the single-file correction")
                    notice=ui.read("q('attachment-status').innerText","valid UTF-8 rejection reason")
                    self.assertIn(cause,notice,"This is valid UTF-8. Give a correction that can actually fix it.")
                    self.assertIn("第 2 份",notice)
                    self.assertIn("尚未上传",notice)
                    self.assertNotIn("无法按 UTF-8",notice)
                    self.assertNotIn("甲\u200e乙",notice)
                    b.enter()
                    b.expect("q('attachment-correction').open&&q('attachment-files').children.length===3&&"
                             "q('attachment-status').scrollWidth<=q('attachment-status').clientWidth&&"
                             "d.value==='留给同一对话的草稿'&&d.selectionStart===2&&d.selectionEnd===5&&"
                             "d.selectionDirection==='backward'","wrap and preserve the independent selected draft")
                    self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,SEND_ROUTE) for route,_ in wire))
                    self.assertEqual(self.counts(task),(0,0,1,0))
            b.activate("#attachment-remove-options button:nth-child(2)")
            b.expect("!q('attachment-status').innerText.includes('UTF-8')&&"
                     "!q('attachment-status').innerText.includes('修改时间')", "old slot warning ends with that selection")
            b.size(390,844)
            b.pick(paths[3:])
            b.expect("reads==="+str(read_count)+"&&d.value==='留给同一对话的草稿'&&"
                     "q('attachment-files').children.length===3&&!q('attachment-upload').hidden",
                     "correction preserved the unaffected originals and draft, without rereading")
            self.assertEqual(self.counts(task),(0,0,1,0))
            self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,SEND_ROUTE) for route,_ in wire))
            b.activate("#attachment-upload")
            b.expect("q('attachment-status').textContent.includes('电脑已收齐 3 个附件')","explicit corrected upload")
            end=monotonic()+5
            while self.counts(task)!=(3,1,1,1) and monotonic()<end: b.spin(.05)
            self.assertEqual(self.counts(task),(3,1,1,1))
            with self.work.lock:
                rows=self.work.db.execute("SELECT content FROM files WHERE batch_id=? ORDER BY seq",(task,)).fetchall()
            self.assertEqual([row[0] for row in rows],[paths[i].read_bytes() for i in (0,2,3)])
            self.assertEqual(sum(route==ATTACHMENT_UPLOAD_ROUTE for route,_ in wire),3)
            self.assertFalse(any(route==SEND_ROUTE for route,_ in wire))
            self.assertEqual(self.app.history(self.shared),[])
            self.assertEqual(calls(),())

    def test_invalid_utf8_reports_exact_slot(self):
        self.exercise(duplicate=False)

    def test_duplicate_contents_report_both_slots(self):
        self.exercise(duplicate=True)


if __name__=="__main__":
    unittest.main()
