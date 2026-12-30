"""A mixed resume pick is atomic: distinguish chooser positions from saved slots."""
from base64 import b64encode
from contextlib import closing
import json
import sqlite3
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
from evidence.browser.check_resume_slots_webkit import ResumeSlotsWebKit as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import src


class ResumeSelectionCorrection(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    pick=Harness.pick
    observe=Harness.observe

    def test_mixed_duplicate_names_report_atomic_group_and_preserve_earlier_choices(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        thread=self.api.request(BASE+"/threads",{"title":"新交接"})["id"]
        items=[src("巡检.txt",f"负责人：松青\n分区：{zone}".encode())
               for zone in ("北","西","西","南","东","中")]
        rid=uuid4().hex
        task=self.api.request(BASE+"/threads/"+thread+"/attachment-batches",{
            "request_id":rid,"instruction":"这六份附件的「负责人」是什么？","expected":len(items),
            "files":[{"filename":n,"sha256":h} for n,_,h in items]},source_preview=True)["batch_id"]
        uploads="/api/tasks/"+task+"/files"
        self.api.request(uploads,{"event_id":rid+":0","filename":items[0][0],"data":b64encode(items[0][1]).decode()})
        self.poll();self.choose(thread)
        self.b.expect("document.querySelector("+json.dumps('[data-continue-batch="'+task+'"]')+")",
                      "the original collecting receipt is available")
        self.b.act("document.querySelector("+json.dumps('[data-continue-batch="'+task+'"]')+").click();"
                   "$('prompt').value='独立的另一件事';$('prompt').setSelectionRange(1,3);"
                   "window.reads=0;const old=File.prototype.arrayBuffer;"
                   "File.prototype.arrayBuffer=function(){reads++;return old.call(this)}")
        self.b.expect("!$('chatResumeFiles').hidden&&resumeDraft.item.received===1&&"
                      "document.querySelectorAll('#chatResumeMissing li').length===5",
                      "the confirmed partial receipt has opened")
        with self.observe() as traffic:
            self.pick(items[1:3])
            self.b.expect("!resumeDraft.reading&&resumeDraft.parts.map(p=>p.slot).join()==='1,2'&&reads===2",
                          "two physically distinct, byte-identical originals must still fill only their own two slots")
            self.pick((items[4],items[0]))
            self.b.expect("!resumeDraft.reading&&resumeDraft.parts.map(p=>p.slot).join()==='1,2'&&reads===4",
                          "an invalid group must retain previous choices but not its good first file")
            self.b.expect("['本次选择的第 2 份','原清单第 1 份已保存','本次 2 份均未加入','之前核对的 2 份仍保留']"
                          ".every(s=>$('chatResumeStatus').textContent.includes(s))",
                          "the mixed pick must explain which file is already saved and that the whole current pick was rejected")
            self.pick(items[1:2])
            self.b.expect("!resumeDraft.reading&&reads===5","duplicate original check pending")
            self.b.expect("!$('chatResumeStatus').textContent.includes('原清单第')&&"
                          "$('chatResumeStatus').textContent.includes('本次 1 份未加入')&&$('chatResumeSubmit').disabled",
                          "identical originals must not be assigned a guessed prior slot")
            self.assertEqual(self.api.request("/api/tasks/"+task)["ready"],1)
            self.pick((items[3],items[3]))
            self.b.expect("!resumeDraft.reading&&reads===7&&resumeDraft.parts.map(p=>p.slot).join()==='1,2'&&"
                          "$('chatResumeStatus').textContent.includes('原清单第 4 份在本次选择中重复')",
                          "chooser duplicates must not be confused with saved or previously checked originals")
            self.pick(items[4:5])
            self.b.expect("!resumeDraft.reading&&reads===8&&resumeDraft.parts.map(p=>p.slot).join()==='1,2,4'",
                          "a new unique same-name choice is verified only locally")
            self.pick(items[4:5])
            self.b.expect("!resumeDraft.reading&&reads===9&&resumeDraft.parts.map(p=>p.slot).join()==='1,2,4'&&"
                          "$('chatResumeStatus').textContent.includes('原清单第 5 份之前已核对')",
                          "checking in the page is not a server receipt")
            self.pick((items[5],items[3]))
            self.b.expect("!resumeDraft.reading&&reads===11&&!$('chatResumeSubmit').disabled"
                          "&&resumeDraft.parts.map(p=>p.slot).join()==='1,2,3,4,5'"
                          "&&$('prompt').value==='独立的另一件事'&&$('prompt').selectionStart===1&&$('prompt').selectionEnd===3",
                          "correcting the group must leave the independent draft and its selection alone")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.b.act("$('chatResumeSubmit').click()")
            self.b.expect("!sending&&!resumeDraft&&document.querySelector('#linkedTaskList .inline-task-result')",
                          "explicitly accepted correction did not finish the original batch")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],[(uploads,200)]*5)
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",(task,)).fetchall(),
                             [(n,raw) for n,raw,_ in items])
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="ResumeSelectionCorrection",verbosity=2)
