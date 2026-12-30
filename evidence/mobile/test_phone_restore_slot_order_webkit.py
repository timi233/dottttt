"""Paired phone: put a replacement back into its intended source slot before upload.

Temporary TLS/SQLite and native WebKit chooser; no handset, outside service or model.
Run: bash evidence/mobile/run_webkit_relay_draft.sh phone-restore-slot-order
"""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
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
from mobile_first_party_attachment_protocol import ATTACHMENT_UPLOAD_ROUTE


class RestoreOrder(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def test_correct_and_reorder_same_name_replacement_before_one_explicit_upload(self):
        task=self.work.new({"instruction":"查原文字段：编号、负责人、日期","expected":3})["batch_id"]
        self.work.link_chat_task(self.shared,{"task_id":task})
        with ExitStack() as stack:
            root=Path(stack.enter_context(TemporaryDirectory()))
            paths = []
            for index, (name, data) in enumerate((("交接.txt", b"ID: A"), ("这份选错了.log", b"ID: !"),
                                                   ("交接.txt", b"ID: C"), ("交接.txt", b"ID: B"))):
                folder = root / str(index)
                folder.mkdir()
                source = folder / name
                source.write_bytes(data)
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
            b.size(320,568)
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
            b.expect("!q('attachment-upload').hidden&&q('attachment-files').children.length===3", "three originals selected")
            b.expect("q('attachment-correction')?.getClientRects().length", "a user can correct just one of three files without starting over")
            b.activate("#attachment-correction summary")
            b.activate("#attachment-remove-options button:nth-child(2)")
            b.expect("!q('attachment-choose').hidden&&q('attachment-files').children.length===2&&reads===0",
                     "discard only the mistaken second selection")
            b.pick(paths[3:])
            b.act("d.setSelectionRange(2,5,'backward')")
            # The replacement is initially appended: originals A, C, B have
            # identical names/sizes but distinct bytes. The composer must allow
            # a local correction of source order without another native chooser.
            b.activate("#attachment-correction summary")
            buttons=ui.read("[...q('attachment-correction').querySelectorAll('button')].map(x=>x.innerText)",
                            "actions actually offered at review")
            self.assertTrue(any("上移" in label for label in buttons), f"cannot restore the second source slot: {buttons}")
            b.expect("q('attachment-move-options').children.length===2&&"
                     "[...q('attachment-move-options').children].every(x=>x.getBoundingClientRect().height>=44)&&"
                     "q('attachment-move-options').scrollWidth<=q('attachment-move-options').clientWidth",
                     "readable adjacent moves on 320px at 200%")
            self.assertEqual(ui.read("[...q('attachment-move-options').children].map(x=>x.innerText)","unambiguous ordinal and size"),
                             ["上移第 2 份 · 交接.txt（5 字节）", "上移第 3 份 · 交接.txt（5 字节）"])
            b.act("window.oldMove=q('attachment-move-options').children[1]")
            b.activate("#attachment-move-options button:nth-child(2)")
            b.expect("q('attachment-status').textContent.includes('第 3 份已移至第 2 份')&&"
                     "document.activeElement===q('attachment-correction').querySelector('summary')&&"
                     "!q('attachment-correction').open&&q('attachment-files').children.length===3&&"
                     "!q('attachment-upload').hidden&&reads===0&&d.value==='留给同一对话的草稿'&&"
                     "d.selectionStart===2&&d.selectionEnd===5&&d.selectionDirection==='backward'",
                     "review collapses to its heading without opening, submitting or re-picking")
            b.size(390,844)
            b.act("oldMove.click()")
            self.assertEqual(self.counts(task),(0,0,1,0))
            self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,SEND_ROUTE) for route,_ in wire))
            b.activate("#attachment-upload")
            b.expect("q('attachment-status').textContent.includes('电脑已收齐 3 个附件')&&"
                     "q('attachment-correction').hidden&&!q('attachment-move-options').children.length",
                     "one explicit upload; reorder choices no longer exist")
            end=monotonic()+5
            while self.counts(task)!=(3,1,1,1) and monotonic()<end: b.spin(.05)
            self.assertEqual(self.counts(task),(3,1,1,1))
            with self.work.lock:
                actual=self.work.db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",(task,)).fetchall()
            self.assertEqual([tuple(row) for row in actual],[(paths[i].name,paths[i].read_bytes()) for i in (0,3,2)])
            self.assertEqual(sum(route==ATTACHMENT_UPLOAD_ROUTE for route,_ in wire),3)
            self.assertFalse(any(route==SEND_ROUTE for route,_ in wire))
            self.assertEqual(self.app.history(self.shared),[])
            self.assertEqual(calls(),())


if __name__=="__main__":
    unittest.main()
