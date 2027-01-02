"""Explicit mobile picker errors preserve the existing ordered originals.

Actual isolated WebKitGTK, native chooser, temporary loopback TLS/SQLite only;
not a real phone and no model inference. Run alias: phone-attachment-selection-error.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from urllib.parse import unquote
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_first_party_attachment_protocol import ATTACHMENT_UPLOAD_ROUTE


class SelectionError(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def test_next_picker_explains_exact_rejection_without_reading_or_staging_any_of_it(self):
        task=self.work.new({"instruction":"查原文字段：编号、负责人、日期","expected":3})["batch_id"]
        self.work.link_chat_task(self.shared,{"task_id":task})
        with ExitStack() as stack:
            root=Path(stack.enter_context(TemporaryDirectory()))
            saved,good,last,empty,large,bad=(root/n for n in ("已选.txt",".下一份.TXT","第三份.LOG","现场记录 <五月>.txt","会议纪要 第二版.txt","格式错误.csv"))
            for f,data in ((saved,b"one"),(good,b"two"),(last,b"three"),(empty,b""),(large,b"x"*(256*1024+1)),(bad,b"not txt")):
                f.write_bytes(data)
            spaced = root / "会议纪要  第二版.txt"
            spaced.write_bytes(b"")
            suffix_only = [root / ".txt", root / ".LoG"]
            for f in suffix_only:
                f.write_bytes(b"would be rejected by the desktop")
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
            self.assertTrue(host.attachment_controls.grant(phone,confirmed=True))
            b.activate("#connection-action")
            b.expect("document.querySelector('#attachment-choose:not(:disabled)')?.getClientRects().length","actual chooser")
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            b.expect("getComputedStyle(document.documentElement).fontSize==='32px'","actual 200% font")
            ui=Input(stack,b)
            # The four-character title and the desktop receipt badge should not
            # force each other into columns when both cannot fit on one row.
            for width,size in ((320,16),(320,32),(390,32)):
                b.size(width,568)
                bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,size)
                b.expect(f"innerWidth==={width}&&getComputedStyle(document.documentElement).fontSize==='{size}px'",
                         "actual narrow viewport and preferred text size")
                geom=ui.read("""(()=>{
                  const title=document.querySelector('#attachment-title'),badge=document.querySelector('#attachment-count');
                  const range=document.createRange();range.selectNodeContents(title);
                  const text=[...range.getClientRects()],b=badge.getBoundingClientRect();
                  return {lines:text.length,badge:badge.textContent,below:b.top>=text.at(-1).bottom,
                    fits:b.left>=0&&b.right<=innerWidth&&text.every(r=>r.left>=0&&r.right<=innerWidth)&&
                      document.documentElement.scrollWidth<=innerWidth};
                })()""","actual heading and desktop receipt")
                print(f"{width}px/{size}px: {geom}",flush=True)
                self.assertEqual(geom['lines'],1,"the four-character heading fits across the card; do not break it beside the receipt")
                self.assertEqual(geom['badge'],'0 / 3 已收到')
                self.assertTrue(geom['fits'])
                if size==16:self.assertFalse(geom['below'])
            b.size(320,568)
            b.act("window.q=id=>document.getElementById(id);window.reads=0;const read=File.prototype.arrayBuffer;"
                  "File.prototype.arrayBuffer=function(...args){++reads;return read.apply(this,args)}")
            # A rejected *first* chooser has no staged rows. Wait for the real
            # same-batch poll: it doesn't mean the operator fixed the file.
            b.pending=[empty]
            b.activate("#attachment-choose")
            b.expect("q('attachment-status').textContent.includes('空文件')","first chooser returned the empty file")
            self.assertIsNone(b.pending,"the native chooser returned exactly once")
            reason=ui.read("q('attachment-status').innerText","first empty original rejection")
            self.assertIn("第 1 个文件是空文件（0 字节）",reason)
            boot="/api/mobile/attachments/bootstrap"
            previous=sum(route==boot for route,_ in wire)
            b.act("window.report=q('attachment-status');const range=document.createRange();"
                  "range.selectNodeContents(report);getSelection().removeAllRanges();getSelection().addRange(range);"
                  "window.selected=getSelection().toString()")
            b.spin(9.5)
            self.assertGreater(sum(route==boot for route,_ in wire),previous)
            self.assertEqual(ui.read("q('attachment-status').innerText","feedback after same-scope poll"),
                             reason,"same-batch metadata cannot erase why nothing was staged")
            b.expect("selected.includes('现场记录 <五月>.txt')&&getSelection().toString()===selected",
                     "same-scope poll preserves the exact in-page selection")
            b.act("getSelection().removeAllRanges()")
            b.expect("q('attachment-files').hidden&&q('attachment-upload').hidden&&"
                     "!q('attachment-choose').hidden&&reads===0","no local or remote file was accepted")
            b.pick([saved])
            b.expect("!q('attachment-status').textContent.includes('空文件')","a genuine correction clears the reason")
            b.expect("q('attachment-files').children.length===1","first local original")
            b.act("window.original=q('attachment-files').firstElementChild")
            # The picker may order a multi-selection differently from the user.
            # Nothing from a rejected group is staged: the status is the only
            # place to identify which otherwise valid original needs correcting.
            # A rejected size leaves only the in-page notice. Its filename
            # must read like the original, independently of the Chinese prose.
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,16)
            for filename,rtl in (("رف 28-.txt",True),("Box 28-.txt",False)):
                f=root/filename; f.write_bytes(b"")
                b.size(390,568); b.pick([f])
                b.expect("q('attachment-status').textContent.includes("+json.dumps(filename)+")","exact size-error basename")
                b.act("q('attachment-status').scrollIntoView({block:'center'})")
                geom=ui.read("""(()=>{
                    const el=q('attachment-status'),start=el.textContent.indexOf('28-'),end=el.textContent.indexOf('.txt',start)+3;
                    const glyph=i=>{const walk=document.createTreeWalker(el,NodeFilter.SHOW_TEXT);
                      for(let n=walk.nextNode();n;n=walk.nextNode()){
                        if(i>=n.length){i-=n.length;continue}
                        const r=document.createRange();r.setStart(n,i);r.setEnd(n,i+1);
                        const b=r.getBoundingClientRect();return [b.x+b.width/2,b.y]}}
                    return [glyph(start),glyph(end)]
                })()""","rendered digit and suffix inside the rejection")
                (digit,dy),(suffix,sy)=geom
                self.assertTrue(0 <= dy < 568 and 0 <= sy < 568, "name is inside the visible viewport")
                self.assertLessEqual(abs(dy-sy),1,"short name fits one line in this sample")
                self.assertTrue(suffix<digit if rtl else suffix>digit,
                                f"{filename}: suffix displayed on the wrong side of the digits: {geom}")
                b.expect("q('attachment-files').firstElementChild===original&&reads===0",
                         "reject locally without replacing the previously staged original")
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            unsafe = root / "不可回显\u202e误导.txt"
            unsafe.write_bytes(b"fixture")
            for width,choices,reason in (
                    (320,[good,empty],"第 2 个文件是空文件（0 字节）"),
                    (390,[large],"第 1 个文件超过 256 KiB"),
                    (320,[spaced],"第 1 个文件是空文件（0 字节）"),
                    (320,[bad],"第 1 个文件的名称或扩展名不符合要求"),
                    (390,[good,last,empty],"本次选了 3 个，还能添加 2 个"),
                    (320,[good,suffix_only[0]],"第 2 个文件只有扩展名"),
                    (390,[suffix_only[1]],"第 1 个文件只有扩展名"),
                    (390,[unsafe],"第 1 个文件的名称或扩展名不符合要求")):
                b.size(width,568);b.pick(choices)
                status=unquote(ui.read("encodeURIComponent(q('attachment-status').innerText)","actual correction notice"))
                self.assertIn(reason,status)
                named = empty if choices == [good,empty] else large if choices == [large] else spaced if choices == [spaced] else None
                if named:
                    self.assertIn(named.name, status,
                                  "ordinal alone gives no way to locate the rejected original after the picker closes")
                    if named == spaced:
                        self.assertNotIn(large.name, status, "two different picker basenames must not render as one")
                        copied = ui.read("""(()=>{const range=document.createRange(), selection=getSelection();
                            range.selectNodeContents(q('attachment-status'));selection.removeAllRanges();
                            selection.addRange(range);const value=selection.toString();selection.removeAllRanges();
                            return encodeURIComponent(value)})()""", "actual selectable correction caption")
                        self.assertIn(spaced.name, unquote(copied))
                    self.assertNotIn(good.name, status)
                    self.assertNotIn(str(root), status)
                    self.assertEqual(ui.read("Array.from(q('attachment-status').querySelectorAll('*'),"
                        "e=>[e.localName,e.textContent==="+json.dumps(named.name)+"])",
                        "only the exact literal basename, never markup"), [["bdi",True]])
                else:
                    self.assertNotIn("文件名：",status,"do not echo unvalidated metadata or guess after a count rejection")
                    self.assertNotIn("不可回显",status)
                self.assertIn("本次均未加入",status)
                self.assertIn("已保留之前选择的 1 个",status)
                b.expect("q('attachment-files').children.length===1&&q('attachment-files').firstElementChild===original&&"
                         "original.innerText==='已选.txt'&&!q('attachment-choose').hidden&&q('attachment-upload').hidden&&"
                         "q('attachment-status').scrollWidth<=q('attachment-status').clientWidth&&reads===0",
                         "unchanged old choice, no partial new choice or original read")
            b.pick([good,last])
            b.expect("q('attachment-files').children.length===3&&"
                     "[...q('attachment-files').children].map(e=>e.innerText).join('|')==='已选.txt|.下一份.TXT|第三份.LOG'&&"
                     "!q('attachment-upload').hidden&&document.activeElement===q('attachment-upload')&&"
                     "!q('attachment-status').innerText.includes('均未加入')&&!q('attachment-status').innerText.includes('现场记录')&&reads===0","explicit correction, not submission")
            self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,SEND_ROUTE) for route,_ in wire))
            self.assertEqual(self.counts(task),(0,0,1,0))
            self.assertEqual(calls(),())
            self.assertEqual(self.app.history(self.shared),[])
            # A dot-prefixed *real* stem and uppercase suffix are both valid.
            # The exact three reviewed originals arrive only on explicit upload.
            b.activate("#attachment-upload")
            b.expect("q('attachment-status').textContent.includes('电脑已收齐 3 个附件')",
                     "corrected batch accepted by the desktop")
            end=monotonic()+5
            while self.counts(task)!=(3,1,1,1) and monotonic()<end:
                b.spin(.05)
            self.assertEqual(self.counts(task),(3,1,1,1))
            with self.work.lock:
                rows=self.work.db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",(task,)).fetchall()
            self.assertEqual([tuple(row) for row in rows],[(p.name,p.read_bytes()) for p in (saved,good,last)])
            self.assertEqual(sum(route==ATTACHMENT_UPLOAD_ROUTE for route,_ in wire),3)
            self.assertFalse(any(route==SEND_ROUTE for route,_ in wire))
            self.assertEqual(calls(),())


if __name__=="__main__":
    unittest.main()
