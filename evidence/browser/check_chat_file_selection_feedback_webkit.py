"""Rejected multi-selection is explained next to the picker, before any bytes leave it."""
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_chat_file_drop_webkit import ChatFileDropWebKit as Drop
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness, FIELD_TEXT
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import src


class SelectionFeedback(TestCase):
    setUp = Harness.setUp
    poll = Harness.poll
    choose = Harness.choose
    pick = MixedFieldComposer.pick
    observe = Harness.observe
    drag = Drop.drag
    event = Drop.event
    assert_single_batch = Harness.assert_single_batch

    def test_middle_pdf_correction_and_oversize_cancel(self):
        a,b = [self.api.request(BASE+"/threads", {"title":"同名会话"})["id"] for _ in range(2)]
        self.poll(); self.choose(a)
        model = self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        files = [src(n, ("编号："+str(i)+"\n负责人：苔青").encode()) for i,n in enumerate(
            ("路线.txt","会面纪要.txt","出发时间.log"))]
        wrong = [files[0],src("会面草图.pdf",b"synthetic"),files[2]]
        self.b.act("$('prompt').value="+json.dumps(FIELD_TEXT)+";$('prompt').dispatchEvent(new Event('input'));"
                   "window.fileReads=0;const orig=File.prototype.arrayBuffer;"
                   "File.prototype.arrayBuffer=function(){fileReads++;return orig.call(this)}")
        with self.observe() as traffic:
            self.pick(wrong)
            self.b.expect("!chatFileDraft()&&fileReads===0&&$('prompt').value==="+json.dumps(FIELD_TEXT),
                          "initial rejection must preserve the unsent text without storing or reading any selected file")
            self.b.expect("['第 2 份','会面草图.pdf','不支持','3 份均未添加'].every(s=>$('chatFileStatus').innerText.includes(s))",
                          "the editable attachment area must identify the bad middle choice and that all three were rejected")
            self.poll()
            self.b.expect("$('chatFileStatus').innerText.includes('会面草图.pdf')&&!$('notice').textContent.includes('会面草图.pdf')",
                          "passive polling must not hide the local correction or copy rejected filenames into global notices")
            self.choose(b)
            self.b.expect("!$('chatFileStatus').textContent.includes('会面草图.pdf')","wrong-thread selection detail")
            self.choose(a)
            self.b.expect("!$('chatFileStatus').textContent.includes('会面草图.pdf')&&$('prompt').value==="+json.dumps(FIELD_TEXT),
                          "return should preserve draft but retire stale correction")
            self.pick(files[:1])
            self.b.act("window.original=chatFileDraft().files[0];const set=new DataTransfer();"
                       "set.items.add(new File(['ok'],'甲.txt'));set.items.add(new File([new Uint8Array(262145)],'补充说明.txt'));"
                       "set.items.add(new File(['ok'],'乙.txt'));filePickerThread=active;$('chatFilePicker').files=set.files;"
                       "$('chatFilePicker').dispatchEvent(new Event('change'))")
            self.b.expect("['第 2 份','补充说明.txt','超过 256 KiB','3 份均未添加'].every(s=>$('chatFileStatus').innerText.includes(s))"
                          "&&chatFileDraft().files.length===1&&chatFileDraft().files[0]===original&&fileReads===0",
                          "size reason and exact slot must preserve the previously staged original")
            self.pick([])  # dismissed picker does not dismiss the problem or submit anything
            self.b.expect("$('chatFileStatus').innerText.includes('补充说明.txt')&&fileReads===0"
                          "&&$('prompt').value==="+json.dumps(FIELD_TEXT),"cancel must preserve pending input")
            self.pick(files[1:])
            self.b.expect("!$('chatFileStatus').innerText.includes('均未添加')&&$('chatFiles').children.length===3"
                          "&&chatFileDraft().files[0]===original&&fileReads===0","corrected three originals not ready")
            self.assertEqual([m for m,_,_ in traffic if m=="POST"],[])
            self.b.act("$('send').click()")
            self.b.expect("!sending&&!!document.querySelector('#linkedTaskList .inline-task-result')","no explicit-send result")
            task, = self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            task=task["task_id"]
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],[(BASE+"/threads/"+a+"/attachment-batches",201)]
                             +[("/api/tasks/"+task+"/files",200)]*3)
            self.assert_single_batch(a,b,task,files)
        model.assert_not_called()

    def test_manifest_rejects_names_before_read_and_corrected_batch_saves_exactly(self):
        a,b = [self.api.request(BASE+"/threads", {"title":"清点"})["id"] for _ in range(2)]
        self.poll(); self.choose(a)
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        files = [src(n, ("编号："+str(i)+"\n负责人：苔青").encode()) for i,n in enumerate(
            ("第一.txt",".路线.TXT","第三.log"))]
        self.b.act("$('prompt').value="+json.dumps(FIELD_TEXT)+";$('prompt').dispatchEvent(new Event('input'));"
                   "window.localReads=0;const orig=File.prototype.arrayBuffer;"
                   "File.prototype.arrayBuffer=function(){localReads++;return orig.call(this)}")
        with self.observe() as traffic:
            self.pick(files[:1])
            self.b.act("window.firstOriginal=chatFileDraft().files[0]")
            for bad,reason in [(".TXT","只有扩展名"), ("纪要\u200b补充.txt","名称或格式不支持")]:
                self.pick([src(bad,b"wrong"),files[2]])
                self.b.expect("chatFileDraft().files.length===1&&chatFileDraft().files[0]===firstOriginal"
                              "&&!chatFileDraft().attempt&&!$('prompt').readOnly&&localReads===0"
                              "&&$('prompt').value==="+json.dumps(FIELD_TEXT)+"&&['第 1 份','2 份均未添加',"
                              "'之前的 1 份仍在',"+json.dumps(reason)+"].every(x=>$('chatFileStatus').textContent.includes(x))",
                              "bad metadata should explain its slot before locking or reading any file")
            self.b.expect("!$('chatFileStatus').textContent.includes('纪要')","do not echo invisible filename")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.pick(files[1:])
            self.b.expect("chatFileDraft().files.length===3&&chatFileDraft().files[0]===firstOriginal&&localReads===0",
                          "accept a named dotfile with a real suffix without reading or auto-sending it")
            self.b.act("$('send').click()")
            self.b.expect("!sending&&!!document.querySelector('#linkedTaskList .inline-task-result')&&localReads===3",
                          "explicit corrected batch did not complete")
            task, = self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            task = task["task_id"]
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"], [(BASE+"/threads/"+a+"/attachment-batches",201)]
                             +[("/api/tasks/"+task+"/files",200)]*3)
            self.assert_single_batch(a,b,task,files)
        model.assert_not_called()

    def test_rejected_drop_lists_each_error_without_echoing_bidi_name(self):
        thread=self.api.request(BASE+"/threads",{"title":"新行程"})["id"]
        self.poll();self.choose(thread)
        draft="先保留这份计划"
        self.b.act("$('prompt').value="+json.dumps(draft)+";$('prompt').dispatchEvent(new Event('input'));"
                   "window.localReads=0;for(const k of ['arrayBuffer','stream','text','slice']){const fn=Blob.prototype[k];"
                   "if(fn)Blob.prototype[k]=function(...args){localReads++;return fn.apply(this,args)}}")
        with self.observe() as traffic:
            self.drag([src("地铁.txt",b"ok"),src("草稿.pdf",b"no"),src("不可显示\u202e.exe",b"no")])
            self.event("drop")
            self.b.expect("window.lastDropPrevented&&!$('chatFiles').children.length"
                          "&&['第 2 份','草稿.pdf','第 3 份','3 份均未添加','UTF-8'].every(s=>$('chatFileStatus').innerText.includes(s))"
                          "&&!$('chatFileStatus').textContent.includes('不可显示')&&$('prompt').value==="+json.dumps(draft),
                          "drop must identify both invalid slots without echoing a direction-changing name")
            self.pick([])
            self.b.expect("!chatFileDraft()&&localReads===0&&$('prompt').value==="+json.dumps(draft),
                          "cancel after invalid drop must not read or enqueue a partial attachment")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))



if __name__ == "__main__":
    private_display()
    main(module=__name__, defaultTest="SelectionFeedback", verbosity=2)
