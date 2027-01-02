"""Paired phone: remove one mistaken selection without discarding its siblings or draft.

Temporary TLS/SQLite and native WebKit chooser; no handset, outside service or model.
Run: bash evidence/mobile/run_webkit_relay_draft.sh phone-correct-selected-slot
"""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_first_party_attachment_protocol import ATTACHMENT_RESULT_READ_ROUTE, ATTACHMENT_UPLOAD_ROUTE


class CorrectSlot(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    counts = fixture.PhoneUX.counts

    def test_replace_one_same_name_slot_before_transmission(self):
        task=self.work.new({"instruction":"查原文字段：编号、负责人、日期","expected":3})["batch_id"]
        self.work.link_chat_task(self.shared,{"task_id":task})
        with ExitStack() as stack:
            root=Path(stack.enter_context(TemporaryDirectory()))
            paths = []
            for index, (name, data) in enumerate((("来源清单.txt", b"first"), ("来源清单.txt", b"second"),
                                                   ("说明.log", b"third"), ("替换.txt", b"fourth"))):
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
            # Correct the first staged original before the other two exist.
            # A failed replacement must leave the old slot intact; selecting
            # a new file via "choose" would append it instead.
            b.act("d.setSelectionRange(1,5,'backward')")
            b.pick([paths[2]])
            b.expect("q('attachment-files').textContent==='说明.log'&&q('attachment-upload').hidden","partial batch")
            self.assertTrue(ui.read("!!q('attachment-correction').getClientRects().length",
                                    "correction available for first of three"),
                            "first staged original cannot be replaced without discarding it or filling other slots")
            b.activate("#attachment-correction summary")
            b.expect("q('attachment-replace-options').children.length===1&&!q('attachment-move-caption').getClientRects().length&&q('attachment-move-options').hidden",
                     "exactly one existing slot to replace; no other slot to move")
            empty = root/'空稿.txt'
            empty.write_bytes(b"")
            b.pending=[empty]; b.activate("#attachment-replace-options button")
            b.expect("q('attachment-status').textContent.includes('原文件仍保留')&&"
                     "q('attachment-files').textContent==='说明.log'&&reads===0","bad replacement is non-destructive")
            b.pending=[paths[3]]; b.activate("#attachment-replace-options button")
            b.expect("q('attachment-files').textContent==='替换.txt'&&!q('attachment-choose').hidden&&"
                     "q('attachment-upload').hidden&&!q('attachment-correction').open&&reads===0&&"
                     "d.value==='留给同一对话的草稿'&&d.selectionStart===1&&d.selectionEnd===5&&d.selectionDirection==='backward'",
                     "replacement occupies first slot while add stays available; unrelated draft is unchanged")
            self.assertEqual(self.counts(task),(0,0,1,0))
            b.activate("#attachment-correction summary")
            b.defer_picker=True
            b.activate("#attachment-replace-options button")
            self.assertTrue(b.held_chooser)
            b.act("q('attachment-cancel').click()")
            b.finish_picker([paths[0]]); b.defer_picker=False
            b.expect("!q('attachment-files').children.length&&q('attachment-upload').hidden&&reads===0",
                     "a canceled partial selection cannot be resurrected by a delayed native picker")
            self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,ATTACHMENT_RESULT_READ_ROUTE,SEND_ROUTE) for route,_ in wire))
            b.pick(paths[:3])
            b.expect("!q('attachment-upload').hidden&&q('attachment-files').children.length===3", "three originals selected")
            b.expect("q('attachment-correction')?.getClientRects().length", "a user can correct just one of three files without starting over")
            # The normal review (correction controls still closed) should
            # let the reader distinguish two different same-name originals.
            for width, height in ((320, 568), (390, 844)):
                b.size(width, height)
                caption = ui.read("""(()=>{
                    const list=q('attachment-files'), id=list.getAttribute('aria-describedby'), hint=id&&q(id);
                    return hint&&hint.getClientRects().length ? hint.innerText : '';
                })()""", "visible duplicate-file cue beside the primary list")
                self.assertIn("第 1 份：5 字节", caption,
                              "both reviewed names are identical and no size is shown before opening corrections")
                self.assertIn("第 2 份：6 字节", caption)
                self.assertNotIn("第 3 份", caption, "unrelated original must not be marked as a matching name")
                b.expect("!q('attachment-correction').open&&reads===0&&document.documentElement.scrollWidth<=innerWidth",
                         "metadata only, readable at preferred text size without opening a picker")
                # A keyboard reader wants just the staged names, not the page,
                # a conversation draft, or the adjacent duplicate metadata.
                b.act("q('attachment-files').focus()")
                b.expect("document.activeElement===q('attachment-files')", "filename list has focus")
                ctrl, key_a = ui.keysym(ui.d, 0xffe3), ui.keysym(ui.d, ord("a"))
                for code, down in ((ctrl, 1), (key_a, 1), (key_a, 0), (ctrl, 0)):
                    self.assertTrue(ui.key(ui.d, code, down, 0))
                ui.sync(ui.d, 0); b.spin(.1)
                selection = ui.read("""(() => {
                    const s = getSelection(), list = q('attachment-files');
                    if (!s.rangeCount) return [false, null];
                    const r = s.getRangeAt(0);
                    return [list.contains(r.commonAncestorContainer),
                            [...r.cloneContents().querySelectorAll('li')].map(e => e.textContent)];
                })()""", "actual native selection after Ctrl+A on the staged filenames")
                self.assertEqual(selection, [True, ["来源清单.txt", "来源清单.txt", "说明.log"]],
                                 f"{width}px: filename selection escaped the staged list")
                b.expect("d.value==='留给同一对话的草稿'&&d.selectionStart===1&&d.selectionEnd===5&&"
                         "d.selectionDirection==='backward'&&reads===0&&!q('attachment-correction').open",
                         "selecting names neither reads the originals nor changes the draft")
            b.activate("#attachment-correction summary")
            # At large type a person can reach a removal choice after its
            # group instruction has scrolled away. The focused, visible button
            # must name its own action, not just the file (which also appears
            # in the adjacent replacement and reordering groups).
            for width,height in ((320,568),(390,844)):
                b.size(width,height)
                b.act("window.lastRemove=q('attachment-remove-options').lastElementChild;"
                      "lastRemove.focus();lastRemove.scrollIntoView({block:'start'})")
                b.expect("q('attachment-remove-options').previousElementSibling.getBoundingClientRect().bottom<0&&"
                         "document.activeElement===lastRemove&&lastRemove.getBoundingClientRect().top>=-1&&"
                         "lastRemove.getBoundingClientRect().bottom<=innerHeight",
                         "focused file action visible with its group instruction off-screen")
                self.assertEqual(ui.read("lastRemove.innerText","visible action on focused attachment"),
                                 "移除第 3 份 · 说明.log（5 字节）",
                                 "a filename alone does not tell the reader this action removes it")
                self.assertEqual(self.counts(task),(0,0,1,0))
            b.size(320,568)
            choices = ui.read("[...q('attachment-remove-options').children].map(n=>n.innerText)", "visible distinct choices")
            self.assertEqual(choices,["移除第 1 份 · 来源清单.txt（5 字节）", "移除第 2 份 · 来源清单.txt（6 字节）", "移除第 3 份 · 说明.log（5 字节）"])
            b.expect("q('attachment-remove-options').scrollWidth<=q('attachment-remove-options').clientWidth&&"
                     "[...q('attachment-remove-options').children].every(n=>n.getBoundingClientRect().height>=44)",
                     "choices wrap at 320px and 200% text")
            b.act("window.previousChoice=q('attachment-remove-options').children[0]")
            b.activate("#attachment-remove-options button:nth-child(2)")
            b.expect("q('attachment-files').children.length===2&&!q('attachment-choose').hidden&&q('attachment-upload').hidden&&"
                     "document.activeElement===q('attachment-choose')&&reads===0&&d.value==='留给同一对话的草稿'", "only the selected slot removed")
            b.expect("!q('attachment-files').hasAttribute('aria-describedby')&&"
                     "q('attachment-same-name').hidden&&!q('attachment-same-name').textContent",
                     "removing one of the matching pair clears the now-obsolete size cue")
            b.size(390,568)
            b.pick(paths[3:])
            b.act("previousChoice.click()")
            b.expect("q('attachment-files').children.length===3&&reads===0","an old detached action cannot remove another selection")
            b.activate("#attachment-correction summary")
            choices = ui.read("[...q('attachment-remove-options').children].map(n=>n.innerText)", "retained original and appended correction")
            self.assertEqual(choices,["移除第 1 份 · 来源清单.txt（5 字节）", "移除第 2 份 · 说明.log（5 字节）", "移除第 3 份 · 替换.txt（6 字节）"])
            b.activate("#attachment-correction summary")
            b.expect("!q('attachment-upload').hidden&&!q('attachment-correction').open&&reads===0&&"
                     "d.value==='留给同一对话的草稿'","folding choices does not stage, send, or clear drafts")
            b.activate("#attachment-cancel")
            b.expect("q('attachment-files').hidden&&q('attachment-correction').hidden&&"
                     "!q('attachment-remove-options').children.length&&d.value==='留给同一对话的草稿'","explicit all-cancel still clears only files")
            # Equal name AND size is not identity. Selecting different bytes
            # still retains separate originals; don't claim they can be told apart.
            same = root / '4' / paths[0].name
            same.parent.mkdir()
            same.write_bytes(b'other')
            b.pick([paths[0], same])
            b.expect("q('attachment-files').children.length===2&&"
                     "q('attachment-same-name').innerText.includes('第 2 份：5 字节')&&"
                     "q('attachment-same-name').innerText.includes('仅凭这些信息无法区分')&&reads===0",
                     "equal public metadata is not deduplicated or used to read originals")
            b.activate("#attachment-cancel")
            b.expect("q('attachment-same-name').hidden&&!q('attachment-same-name').textContent",
                     "clearing selection also clears its ordinal/size information")
            self.assertFalse(any(route in (ATTACHMENT_UPLOAD_ROUTE,SEND_ROUTE) for route,_ in wire))
            self.assertEqual(self.counts(task),(0,0,1,0))
            self.assertEqual(calls(),())
            self.assertEqual(self.app.history(self.shared),[])


if __name__=="__main__":
    unittest.main()
