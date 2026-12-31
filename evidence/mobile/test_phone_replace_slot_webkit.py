"""Paired phone: replace one staged original without removal or reordering.

Temporary TLS/SQLite and native WebKit chooser; no handset, outside service or model.
Run: bash evidence/mobile/run_webkit_relay_draft.sh phone-replace-slot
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


class ReplaceSlot(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def test_single_bad_original_is_replaced_without_discarding_it_first(self):
        task=self.work.new({"instruction":"查原文字段：编号、负责人、日期","expected":1})["batch_id"]
        self.work.link_chat_task(self.shared,{"task_id":task})
        with ExitStack() as stack:
            root=Path(stack.enter_context(TemporaryDirectory()))
            original = root/"旧稿.txt"
            replacement = root/"新稿.txt"
            empty = root/"空稿.txt"
            original.write_bytes(b"ID: \xff")
            replacement.write_bytes(b"ID: B")
            empty.write_bytes(b"")
            port,calls=stack.enter_context(fixture._synthetic_provider(lambda _:200))
            host=stack.enter_context(open_first_party_mobile_host(enabled=True,assistant=self.app,workbench=self.work,
                thread_id=self.shared,local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True),
                cert_file=self.cert,key_file=self.key,verify_private_directory=lambda _:True,
                loopback_attachment_batch=LoopbackAttachmentBatch(task,1),confirm_loopback_attachments=True))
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
            b.pick([original])
            b.act("d.setSelectionRange(2,5,'backward')")
            b.activate("#attachment-upload")
            b.expect("q('attachment-status').textContent.includes('UTF-8')&&reads===1", "one invalid original, not uploaded")
            self.assertEqual(ui.read("document.activeElement.id", "next action after failed validation"), "attachment-choose",
                             "the next Return should open a chooser, not discard the original")
            for width in (320,390):
                b.size(width,568)
                b.expect("q('attachment-choose').innerText==='更换这份附件'&&"
                         "q('attachment-choose').getBoundingClientRect().height>=44&&"
                         "getComputedStyle(document.documentElement).fontSize==='32px'", "direct replacement at 200%")
                b.defer_picker=True
                b.activate("#attachment-choose")
                self.assertTrue(b.held_chooser)
                b.finish_picker()
                b.defer_picker=False
                b.spin(.1)
                b.expect("q('attachment-files').textContent==='旧稿.txt'&&!q('attachment-upload').hidden&&reads===1",
                         "cancelling replacement does not discard the only file")
            b.pending=[empty]; b.activate("#attachment-choose")
            b.expect("q('attachment-status').textContent.includes('原文件仍保留')&&"
                     "q('attachment-files').textContent==='旧稿.txt'&&reads===1", "rejected selection preserves original")
            # A chooser opened for the old selection must not attach to a later selection.
            b.defer_picker=True; b.activate("#attachment-choose")
            self.assertTrue(b.held_chooser)
            b.act("q('attachment-cancel').click()")
            b.finish_picker([replacement]); b.defer_picker=False; b.spin(.1)
            b.expect("!q('attachment-files').children.length&&q('attachment-upload').hidden&&"
                     "q('attachment-choose').innerText==='选择附件'&&reads===1", "stale replacement cannot revive a discarded slot")
            b.pick([original])
            b.pending=[replacement]; b.activate("#attachment-choose")
            b.expect("q('attachment-files').textContent==='新稿.txt'&&document.activeElement===q('attachment-upload')&&"
                     "reads===1&&d.value==='留给同一对话的草稿'&&d.selectionStart===2&&d.selectionEnd===5&&"
                     "d.selectionDirection==='backward'", "replacement staged, original draft unchanged")
            self.assertEqual(self.counts(task),(0,0,1,0))
            self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,SEND_ROUTE) for route,_ in wire))
            b.activate("#attachment-upload")
            b.expect("q('attachment-status').textContent.includes('电脑已收齐 1 个附件')&&reads===2","only explicit upload reads replacement")
            end=monotonic()+5
            while self.counts(task)!=(1,1,1,1) and monotonic()<end: b.spin(.05)
            self.assertEqual(self.counts(task),(1,1,1,1))
            with self.work.lock:
                rows=self.work.db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",(task,)).fetchall()
            self.assertEqual([tuple(row) for row in rows],[(replacement.name,replacement.read_bytes())])
            self.assertEqual(sum(route==ATTACHMENT_UPLOAD_ROUTE for route,_ in wire),1)
            self.assertFalse(any(route==SEND_ROUTE for route,_ in wire))
            self.assertEqual(calls(),())

    def test_replace_same_name_middle_in_place_only_after_valid_chooser(self):
        task=self.work.new({"instruction":"查原文字段：编号、负责人、日期","expected":3})["batch_id"]
        self.work.link_chat_task(self.shared,{"task_id":task})
        with ExitStack() as stack:
            root=Path(stack.enter_context(TemporaryDirectory()))
            paths = []
            for index, (name, data) in enumerate((("交接.txt", b"ID: A"), ("交接.txt", b"ID: !"),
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
            # A native picker may deliver after focus has returned to the editor.
            # Finishing a partial or full batch must not redirect the next key.
            for width, start, end in ((320,0,1),(390,1,3)):
                b.size(width,568)
                b.defer_picker=True
                b.activate("#attachment-choose")
                self.assertTrue(b.held_chooser)
                b.act("d.focus();d.setSelectionRange(2,5,'backward')")
                b.finish_picker(paths[start:end])
                b.defer_picker=False
                b.expect(f"q('attachment-files').children.length==={end}", "chooser returned to this batch")
                self.assertEqual(ui.read("[document.activeElement===d,d.value,d.selectionStart,d.selectionEnd,"
                                         "d.selectionDirection,reads,q('attachment-upload').hidden]", "editing stays put"),
                                 [True,"留给同一对话的草稿",2,5,"backward",0,end<3])
            self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,SEND_ROUTE) for route,_ in wire))
            b.expect("!q('attachment-upload').hidden&&q('attachment-files').children.length===3", "three originals selected")
            b.expect("q('attachment-correction')?.getClientRects().length", "a user can correct just one of three files without starting over")
            b.act("d.setSelectionRange(2,5,'backward')")
            b.activate("#attachment-correction summary")
            self.assertEqual(ui.read("[...document.querySelectorAll('#attachment-replace-options button')].map(x=>x.innerText)",
                                     "a single nondestructive choice of slot"),
                             ["替换第 "+str(i)+" 份 · 交接.txt（5 字节）" for i in (1,2,3)],
                             "no direct way to replace a same-name middle file at its current ordinal")
            target="#attachment-replace-options button:nth-child(2)"
            b.expect("q('attachment-replace-options').scrollWidth<=q('attachment-replace-options').clientWidth&&"
                     "[...q('attachment-replace-options').children].every(x=>x.offsetHeight>=44)","large type controls fit")
            # A cancelled or invalid choice must leave all three local originals in place.
            b.defer_picker=True
            b.activate(target)
            self.assertTrue(b.held_chooser)
            b.finish_picker()
            b.defer_picker=False
            b.spin(.1)
            b.expect("q('attachment-correction').open&&!q('attachment-upload').hidden&&"
                     "q('attachment-files').children.length===3&&reads===0","cancel kept the original batch")
            # A delayed chooser for slot one must not complete after its
            # disclosure closed. The final SQLite assertion also proves A survived.
            b.defer_picker=True
            b.activate("#attachment-replace-options button:nth-child(1)")
            self.assertTrue(b.held_chooser)
            b.act("q('attachment-correction').open=false")
            b.expect("q('attachment-replace-options').childElementCount===0","retired correction choices")
            b.finish_picker([paths[3]])
            b.defer_picker=False
            b.spin(.1)
            b.expect("!q('attachment-status').textContent.includes('已替换')&&q('attachment-files').children.length===3&&reads===0",
                     "retired chooser cannot alter the first original")
            b.activate("#attachment-correction summary")
            bad=root/"empty.txt"; bad.write_bytes(b"")
            b.pending=[bad]; b.activate(target)
            b.expect("q('attachment-status').textContent.includes('第 2 份')&&"
                     "q('attachment-status').textContent.includes('空文件')&&"
                     "q('attachment-status').textContent.includes('仍保留')&&reads===0&&"
                     "q('attachment-correction').open","invalid chooser leaves old selection and recovery action")
            b.size(390,844)
            b.act("window.stale=document.querySelector('#attachment-replace-options button:nth-child(2)')")
            b.pending=[paths[3]]; b.activate(target)
            b.expect("q('attachment-status').textContent.includes('已替换第 2 份')&&"
                     "document.activeElement===q('attachment-correction').querySelector('summary')&&"
                     "!q('attachment-correction').open&&q('attachment-files').children.length===3&&"
                     "!q('attachment-upload').hidden&&reads===0&&d.value==='留给同一对话的草稿'&&"
                     "d.selectionStart===2&&d.selectionEnd===5&&d.selectionDirection==='backward'",
                     "same-name replacement preserves ordinal, count, draft and review focus")
            b.act("stale.click()")
            self.assertEqual(self.counts(task),(0,0,1,0))
            self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,SEND_ROUTE) for route,_ in wire))
            b.activate("#attachment-upload")
            b.expect("q('attachment-status').textContent.includes('电脑已收齐 3 个附件')&&"
                     "q('attachment-correction').hidden&&!q('attachment-move-options').children.length",
                     "one explicit upload; original sibling order retained")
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
