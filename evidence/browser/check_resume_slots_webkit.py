"""Actual ordinary Web resume: explicit any-order exact original matching."""
from base64 import b64encode, b64decode
from hashlib import sha256
from contextlib import closing
import json
import sqlite3
from unittest import TestCase, main
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import src
from server import Handler, Workbench


Q="这四份附件的「负责人」是什么？"
DRAFT="未发送的另一条草稿"
ITEMS=tuple(src(n,f"负责人：苔青\n原始槽：{i}".encode()) for i,n in enumerate(
    ("先收.txt","同名.txt","另一个.txt","同名.txt"),1))
PANE="$('chatResumeFiles')"
LIST="document.querySelectorAll('#chatResumeMissing li')"


class ResumeSlotsWebKit(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe

    def setup(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"相同会话"})["id"] for _ in range(2)]
        rid=uuid4().hex
        manifest={"request_id":rid,"instruction":Q,"expected":len(ITEMS),
                  "files":[{"filename":n,"sha256":h} for n,_,h in ITEMS]}
        task=self.api.request(BASE+"/threads/"+a+"/attachment-batches",manifest,source_preview=True)["batch_id"]
        path="/api/tasks/"+task
        n,raw,h=ITEMS[0]
        self.api.request(path+"/files",{"event_id":rid+":0","filename":n,"data":b64encode(raw).decode()})
        self.poll();self.choose(a)
        self.b.act("document.querySelector("+json.dumps('[data-continue-batch="'+task+'"]')+").click();$('prompt').value="+json.dumps(DRAFT)+";$('prompt').setSelectionRange(2,2)")
        self.b.expect("!"+PANE+".hidden&&"+LIST+".length===3&&$('chatResumeSubmit').disabled","fresh partial receipt not visible")
        return a,b,task,path,rid,model

    def pick(self,items):
        data=[[n,b64encode(raw).decode()] for n,raw,_ in items]
        self.b.act("(()=>{const pick=new DataTransfer();for(const [n,s] of "+json.dumps(data)+
                   "){pick.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "resumePicker=resumeDraft;$('chatResumePicker').files=pick.files;$('chatResumePicker').dispatchEvent(new Event('change'));})()")

    def test_any_order_exact_remaining_slots_and_lost_receipt(self):
        a,b,task,path,rid,model=self.setup()
        with self.observe() as traffic:
            self.pick((ITEMS[3],))
            self.b.expect("!resumeDraft.reading&&"+LIST+"[2].textContent.includes('已核对')&&"+
                          LIST+"[0].textContent.includes('待选择')&&$('chatResumeSubmit').disabled",
                          "valid later same-name original could not be staged without forcing original selection order")
            self.pick((ITEMS[3],))
            self.b.expect("!resumeDraft.reading&&resumeDraft.parts.length===1&&resumeDraft.parts[0].slot===3&&"+
                          "$('chatResumeStatus').textContent.includes('与尚未核对的原件不一致')",
                          "an already matched same-name original was reused for another slot")
            self.pick((ITEMS[2],src("同名.txt",b"synthetic wrong digest")))
            self.b.expect("!resumeDraft.reading&&resumeDraft.parts.length===1&&"+LIST+"[1].textContent.includes('待选择')&&"+
                          LIST+"[2].textContent.includes('已核对')&&$('chatResumeSubmit').disabled",
                          "a mixed correct/incorrect selection partially changed previous verified slots")
            self.pick((src("不在清单.txt",ITEMS[1][1]),))
            self.b.expect("!resumeDraft.reading&&resumeDraft.parts.length===1&&$('chatResumeStatus').textContent.includes('不在当前尚未核对')",
                          "wrong filename with same digest was accepted")
            self.pick((ITEMS[2],ITEMS[1])) # next explicit pick also reversed
            self.b.expect("!resumeDraft.reading&&resumeDraft.parts.map(p=>p.slot).join(',')==='1,2,3'&&!$('chatResumeSubmit').disabled&&"+
                          "Array.from("+LIST+").every(x=>x.textContent.includes('已核对'))",
                          "all unique remaining originals did not become ready in original slot order")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.assertEqual(self.api.request(path)["ready"],1)

        sent=[];replied=[];lose=True;real_upload=Workbench.upload;real_reply=Handler.reply
        def upload(wb,key,payload):
            if wb is self.srv.workbench and key==task:
                sent.append((payload["event_id"],payload["filename"],sha256(b64decode(payload["data"])).hexdigest()))
            return real_upload(wb,key,payload)
        def reply(h,status,body,html=False):
            nonlocal lose
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                replied.append((h.path,status))
                if h.path==path+"/files" and status==200 and lose:
                    lose=False;return real_reply(h,503,{"error":"synthetic lost committed first missing receipt"},html)
            return real_reply(h,status,body,html)
        with patch.object(Workbench,"upload",upload),patch.object(Handler,"reply",reply):
            self.b.act("$('chatResumeSubmit').click()")
            self.b.expect("!sending&&resumeDraft?.started&&$('chatResumeStatus').textContent.includes('暂未确认')&&"+
                          "$('chatResumeSubmit').textContent==='重试续传'","actual lost receipt did not retain exact original recovery")
            self.assertEqual(self.api.request(path)["ready"],2)
            self.assertEqual(sent,[(rid+":1",ITEMS[1][0],ITEMS[1][2])])
            self.b.act("$('chatResumeSubmit').click()")
            self.b.expect("!sending&&"+PANE+".hidden&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('苔青')&&$('prompt').value==="+json.dumps(DRAFT),
                          "explicit original retry did not finish ordered slots or altered unrelated draft")
        self.assertEqual(sent,[(rid+":"+str(i),ITEMS[i][0],ITEMS[i][2]) for i in range(1,4)])
        self.assertEqual(replied,[(path+"/files",200)]*3)
        self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"][0]["task_id"],task)
        self.assertEqual(self.api.request(BASE+"/threads/"+b+"/task-links")["tasks"],[])
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",(task,)).fetchall(),
                             [(n,raw) for n,raw,_ in ITEMS])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox WHERE batch_id=?",(task,)).fetchone(),(1,))
        model.assert_not_called()

    def test_fresh_content_free_epoch_mismatch_refuses_before_any_upload(self):
        a,b,task,path,rid,model=self.setup()
        self.pick(tuple(reversed(ITEMS[1:])))
        self.b.expect("!$('chatResumeSubmit').disabled","selection not completely proved before epoch test")
        seen=[];heads=[];original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent",""):
                if h.command=="POST":seen.append(h.path)
                if h.command=="GET" and h.path==BASE+"/threads/"+a+"/history-head" and status==200:
                    heads.append(body["epoch"]);body={**body,"epoch":"f"*32}
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.b.act("$('chatResumeSubmit').click()")
            self.b.expect("!sending&&resumeDraft?.stale&&resumeDraft.parts.length===0&&$('chatResumeStatus').textContent.includes('服务已变化')",
                          "fresh wrong-epoch head did not retire selected bytes")
            self.assertTrue(heads)
            self.assertEqual(seen,[])
        self.assertEqual(self.api.request(path)["ready"],1);model.assert_not_called()

    def test_epoch_aba_during_actual_local_read_does_not_revive_old_picker_or_button(self):
        a,b,task,path,rid,model=self.setup()
        self.pick((ITEMS[3],));self.b.expect("resumeDraft.parts.length===1&&!resumeDraft.reading","prior exact slot not staged")
        selector=json.dumps('[data-continue-batch="'+task+'"]')
        self.b.act("window.oldResume=resumeDraft;window.oldOpen=document.querySelector("+selector+").onclick;"+
                   "const originalBuffer=Blob.prototype.arrayBuffer;Blob.prototype.arrayBuffer=function(){const file=this;return new Promise(resolve=>window.releaseOldRead=()=>resolve(originalBuffer.call(file))) }")
        self.pick((ITEMS[1],))
        self.b.expect("resumeDraft.reading&&typeof window.releaseOldRead==='function'","actual local hashing was not held")
        altered=True;seen=[];original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent",""):
                if h.command=="POST":seen.append(h.path)
                if h.command=="GET" and h.path==BASE and status==200 and altered:
                    body={**body,"memory_create_epoch":"e"*32}
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.poll()
            self.b.expect("$('chatResumeFiles').hidden&&resumeDraft===null&&window.oldResume.parts.length===0",
                          "workspace transition retained old selected bytes")
            altered=False;self.poll()
            self.b.expect("document.querySelector("+selector+")","new exact collecting receipt not reloaded after epoch transition")
            self.b.act("window.oldOpen();window.releaseOldRead()")
            self.b.spin(.15)
            self.b.expect("$('chatResumeFiles').hidden&&resumeDraft===null&&$('prompt').value==="+json.dumps(DRAFT),
                          "old generation button or delayed local read revived after epoch A-B-A")
            self.b.act("document.querySelector("+selector+").click()")
            self.b.expect("!$('chatResumeFiles').hidden&&resumeDraft!==window.oldResume&&resumeDraft.parts.length===0&&"+
                          "Array.from("+LIST+").every(x=>x.textContent.includes('待选择'))",
                          "fresh explicit current receipt did not offer blank recovery")
            self.assertEqual(seen,[])
        self.assertEqual(self.api.request(path)["ready"],1);model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="ResumeSlotsWebKit",verbosity=2)
