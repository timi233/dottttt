"""Real WebKit composer file-drop event handling; local synthetic originals only.

The browser receives actual DOM DragEvents and DataTransfer/File objects.
This is not a claim about a specific user's physical OS drag gesture.
"""
from base64 import b64encode
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from server import Handler
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import txt, book_xml, cols, src

Q="逐份比较这2份附件中「架号」为「Dock-37」的「位置」原文字面及原始类型"
DRAFT="待发送原稿"
VALUE="Tide-09"


def material():
    return (txt("架号\t位置\nDock-37\tTide-09\n",name="当班.txt"),
            book_xml(cols(1,"架号","位置")+cols(9,"Dock-37",VALUE)))


class ChatFileDropWebKit(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    pick=MixedFieldComposer.pick
    assert_single_batch=Harness.assert_single_batch

    def setup(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名清点"})["id"] for _ in range(2)]
        self.poll();self.choose(a)
        self.b.act("$('prompt').value="+json.dumps(DRAFT)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        return a,b,model

    def drag(self,items,target="prompt",*,name="dropFiles"):
        encoded=[[n,b64encode(raw).decode(),"text/plain" if n.endswith(".txt") else
                  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"] for n,raw,_ in items]
        self.b.act("window["+json.dumps(name)+"]=new DataTransfer();for(const [n,s,t] of "+json.dumps(encoded)+
                   "){window["+json.dumps(name)+"].items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n,{type:t}))}")
        self.event("dragenter",target,name)
        self.event("dragover",target,name)

    def event(self,kind,target="prompt",name="dropFiles"):
        self.b.act("(()=>{const e=new DragEvent("+json.dumps(kind)+",{bubbles:true,cancelable:true,dataTransfer:window["+json.dumps(name)+"]});"+
                   "$("+json.dumps(target)+").dispatchEvent(e);window.lastDropPrevented=e.defaultPrevented})()")

    def test_actual_file_drop_stages_only_then_separate_submit_uses_existing_batch(self):
        a,b,model=self.setup();items=material()
        with self.observe() as traffic:
            self.b.act("window.localReads=0;for(const k of ['arrayBuffer','text','stream','slice']){const fn=Blob.prototype[k];if(fn)Blob.prototype[k]=function(...args){window.localReads++;return fn.apply(this,args)}}")
            self.drag(items);self.event("drop")
            self.b.expect("window.lastDropPrevented&&$('chatFiles').children.length===2&&$('prompt').value==="+json.dumps(DRAFT)+"&&window.localReads===0",
                          "actual browser drop did not stage exact originals without navigation/read")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
            self.b.act("$('prompt').value="+json.dumps(Q)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('send').click()")
            self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes("+json.dumps(VALUE)+")",
                          "separate explicit send did not use the existing relation task route")
            task,=[r["task_id"] for r in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
            path="/api/tasks/"+task
            self.assertEqual([(url,status) for m,url,status in traffic if m=="POST"],
                             [(BASE+"/threads/"+a+"/attachment-batches",201),(path+"/files",200),(path+"/files",200)])
        self.assert_single_batch(a,b,task,items);model.assert_not_called()

    def test_drop_only_exact_current_area_and_never_links_directories_or_stale_scope(self):
        a,b,model=self.setup();items=material()
        with self.observe() as traffic:
            self.drag(items)
            self.choose(b);self.choose(a)
            self.event("dragover");self.event("drop")
            self.b.expect("window.lastDropPrevented&&!$('chatFiles').children.length&&$('prompt').value==="+json.dumps(DRAFT),
                          "pre-switch drag was revived in exact A-B-A conversation")
            self.drag(items,"threads");self.event("drop","threads")
            self.b.expect("window.lastDropPrevented&&!$('chatFiles').children.length",
                          "outside drop navigated or collected unrelated originals")
            self.b.act("window.dropFiles=new DataTransfer();dropFiles.setData('text/uri-list','https://example.invalid/no-fetch')")
            self.event("dragenter");self.event("dragover");self.event("drop")
            self.b.expect("!window.lastDropPrevented&&!$('chatFiles').children.length",
                          "ordinary text/link drop was captured as an attachment")
            self.drag(items);self.b.act("window.dropFiles.setData('text/plain','not an attachment')")
            self.event("drop")
            self.b.expect("window.lastDropPrevented&&!$('chatFiles').children.length",
                          "mixed link/text-and-file drop admitted a file")
            # Simulate a directory entry's browser metadata using a genuine
            # DataTransfer item. No real filesystem directory is visited.
            self.drag(items)
            self.b.act("window.dropFiles.items[0].webkitGetAsEntry=()=>({isFile:false,isDirectory:true})")
            self.event("drop")
            self.b.expect("window.lastDropPrevented&&!$('chatFiles').children.length&&$('notice').textContent.includes('目录')",
                          "directory metadata was accepted or traversed")
            self.b.act("window.dropFiles=new DataTransfer();dropFiles.items.add(new File([], '目录.txt', {type:''}));dropFiles.items[0].webkitGetAsEntry=()=>null")
            self.event("dragenter");self.event("dragover");self.event("drop")
            self.b.expect("!$('chatFiles').children.length","ambiguous non-file placeholder was accepted")
            self.drag((items[0],src("other.exe",b"synthetic")))
            self.event("drop")
            self.b.expect("!$('chatFiles').children.length","drop changed original allowlist or accepted only a subset")
            self.drag(items,"chatFileComposer");self.event("drop","chatFileComposer")
            self.b.expect("window.lastDropPrevented&&$('chatFiles').children.length===2&&$('prompt').value==="+json.dumps(DRAFT),
                          "fresh explicit attachment-area drag did not recover or preserve draft")
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
            self.assertEqual(self.api.request(BASE+"/threads/"+b+"/task-links")["tasks"],[])
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
        model.assert_not_called()

    def test_lost_registration_receipt_frozen_batch_and_unbound_thread_never_accept_drop(self):
        a,b,model=self.setup();items=material();self.pick(items)
        self.b.act("$('prompt').value="+json.dumps(Q)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        traffic=[];original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                traffic.append((h.path,status))
                if h.path==BASE+"/threads/"+a+"/attachment-batches" and status==201:
                    return original(h,503,{"error":"synthetic lost registration receipt"},html)
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.b.act("$('send').click()")
            self.b.expect("!sending&&chatFileDraft()?.attempt&&$('chatFileStatus').textContent.includes('未确认收齐')",
                          "fixture did not retain real frozen batch after lost registration receipt")
            self.b.act("window.savedAttempt=chatFileDraft().attempt;window.savedFiles=chatFileDraft().files.slice()")
            self.drag((src("另一个.txt",b"unsubmitted"),));self.event("drop")
            self.b.expect("window.lastDropPrevented&&chatFileDraft().attempt===window.savedAttempt&&"+
                          "chatFileDraft().files.every((f,i)=>f===window.savedFiles[i])&&$('chatFiles').children.length===2&&$('prompt').value==="+json.dumps(Q),
                          "drop modified frozen batch, request ID, or exact original question")
            self.b.act("$('newDraft').click()")
            self.b.expect("active===null","fixture did not enter new unbound conversation")
            self.drag((src("不应进入.txt",b"unbound"),));self.event("drop")
            self.b.expect("window.lastDropPrevented&&active===null&&!$('chatFiles').children.length",
                          "drop implicitly created a conversation or attached to previous batch")
            self.choose(a)
            self.b.expect("chatFileDraft().attempt===window.savedAttempt&&$('chatFiles').children.length===2&&$('prompt').value==="+json.dumps(Q),
                          "old frozen task changed after unbound drag")
            self.assertEqual(traffic,[(BASE+"/threads/"+a+"/attachment-batches",201)])
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="ChatFileDropWebKit",verbosity=2)
