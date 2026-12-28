"""Actual ordinary Web per-slot registered receipt, not per-file analysis proof."""

from contextlib import closing
import json
import sqlite3
from unittest import TestCase,TestSuite,TextTestRunner
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_attachment_typed_field import txt,src,book_xml,cols

Q="逐份比较这3份附件中「区号」为「Dock-41」的「余项」原文字面及原始类型"
DRAFT="下一条未发送草稿"


def material(failed):
    return (
        txt("区号\t余项\nDock-41\t甲-"+("13" if failed else "23")+"\n",name="同名交接.txt"),
        txt("区号\t余项\n"+("Dock-99" if failed else "Dock-41")+"\t乙-35\n",name="同名交接.txt"),
        src("清点.xlsx",book_xml(cols(1,"区号","余项")+cols(16,"Dock-41","丙-"+("46" if failed else "56")))[1]),
    )


class InlineReceivedManifest(TestCase):
    setUp=Harness.setUp
    poll=Harness.poll
    choose=Harness.choose
    observe=Harness.observe
    pick=MixedFieldComposer.pick

    def send(self,thread,items,failed):
        previous={r["task_id"] for r in self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"]}
        self.pick(items)
        self.b.act("$('prompt').value="+json.dumps(Q)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('send').click()")
        self.b.expect("!sending&&Array.from(document.querySelectorAll('#linkedTaskList [data-inline-batch]')).some(r=>"
                      +("r.textContent.includes('未给出部分值')" if failed else "r.querySelector('.inline-task-result')?.textContent.includes('已逐份比较原文关系')")+")",
                      "actual three-file terminal task not settled")
        task,=[r["task_id"] for r in self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"] if r["task_id"] not in previous]
        detail=self.api.request("/api/tasks/"+task)
        self.assertEqual((detail["state"],detail["expected"],detail["ready"]),("failed" if failed else "complete",3,3))
        self.assertEqual([(r["filename"],r["sha256"],r["status"]) for r in detail["files"]],
                         [(name,digest,"ready") for name,_,digest in items])
        if failed:self.assertIsNone(detail["result"])
        # Settle the existing terminal metadata catch-up before attributing
        # network activity to the explicit receipt expansion. No production
        # timer or deadline is changed.
        self.poll()
        self.b.expect("linkedTaskRead===null","ordinary status projection not settled")
        return task,detail

    def card(self,task):
        return "document.querySelector("+json.dumps('[data-inline-batch="'+task+'"]')+")"

    def pane(self,task):
        return self.card(task)+".querySelector('[data-inline-receipt]')"

    def open_receipt(self,task,items,failed):
        card=self.card(task);pane=self.pane(task);summary=pane+".querySelector('summary')"
        # Before any product change the genuine terminal card contains only
        # joined basenames. Verify the old actual UI outcome, not just timeout.
        try:
            self.b.expect(pane+"&&"+summary+".textContent.includes('3/3')&& !"+pane+".open",
                          "terminal registration metadata has no accessible ordered receipt list")
        except AssertionError:
            self.b.expect(card+".textContent.includes('同名交接.txt、同名交接.txt、清点.xlsx')&&!"
                          +pane,"missing affordance did not demonstrate actual joined-only terminal filename list")
            self.fail("Ordinary Web terminal card only shows joined filenames; no exact per-slot receipt versus analysis list")
        self.b.expect("!"+pane+".textContent.includes("+json.dumps(items[0][2])+")",
                      "collapsed receipt exposed detailed digest without explicit opening")
        self.b.act(summary+".scrollIntoView({block:'nearest'});"+summary+".focus({preventScroll:true})")
        keypress(self.b,0xff0d)
        rowlist=pane+".querySelectorAll('[data-inline-received-slot]')"
        self.b.expect(pane+".open&&"+rowlist+".length===3&&"+
                      pane+".textContent.includes('收件不等于已分析')&&"+
                      pane+".textContent.includes('未重新读取原件')&&"+
                      pane+".textContent.includes("+json.dumps("任务未完成，未发布可核对结果" if failed else "已有原文核对报告")+")",
                      "expanded receipt did not clearly distinguish registration from processing")
        for i,(name,_,digest) in enumerate(items):
            r=rowlist+f"[{i}]"
            self.b.expect(r+".dataset.inlineReceivedSlot==="+json.dumps(str(i+1))+"&&"+
                          r+".textContent.includes("+json.dumps("附件 "+str(i+1)) +")&&"+
                          r+".textContent.includes("+json.dumps(name)+")&&"+r+".textContent.includes("+json.dumps(digest)+")&&"+
                          r+".textContent.includes('登记状态：已收件')&&"+
                          r+".textContent.includes("+json.dumps("无已发布结论" if failed else "逐份范围见原报告")+")",
                          "wrong exact slot, ordered digest, registered status or report disposition")
        self.b.expect("document.documentElement.scrollWidth<=innerWidth&&document.activeElement==="+summary,
                      "explicit receipt keyboard expansion overflowed narrow window or stole focus")
        return pane,summary

    def test_failed_and_complete_same_names_show_only_exact_current_registration_receipt(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名合成任务"})["id"] for _ in range(2)]
        self.poll();self.choose(a)
        bad=material(True);failed,old_failed=self.send(a,bad,True)
        # Failed card must be useful without turning receipt metadata into
        # a successful result, source grant, or model conclusion.
        with self.observe() as traffic:
            pane,summary=self.open_receipt(failed,bad,True)
            self.b.expect("!"+self.card(failed)+".querySelector('.inline-task-result,[data-inline-relation-compare-open]')",
                          "failed receipt became a result or source authority")
            self.b.act(summary+".focus()");keypress(self.b,0xff0d)
            self.b.expect("!"+pane+".open&&!"+pane+".textContent.includes("+json.dumps(bad[0][2])+")",
                          "collapse did not scrub detailed receipt")
            self.assertEqual(traffic,[],"expanding/collapsing already loaded receipt contacted service")
        good=material(False);complete,old_complete=self.send(a,good,False)
        self.b.act("$('prompt').value="+json.dumps(DRAFT)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('prompt').setSelectionRange(2,2)")
        self.pick((src("未发送.txt",b"local synthetic draft"),))
        self.b.act("window.stagedRaw=chatFileDraft().files[0]")
        with self.observe() as traffic:
            goodpane,_=self.open_receipt(complete,good,False)
            self.b.expect("!"+goodpane+".textContent.includes("+json.dumps(bad[0][2])+")",
                          "same-name failed task digest leaked into the completed task")
            self.b.expect("$('prompt').value==="+json.dumps(DRAFT)+"&&$('prompt').selectionStart===2&&"+
                          "chatFileDraft().files[0]===window.stagedRaw","read-only receipt changed unrelated pending draft")
            self.assertEqual(traffic,[])
        # A selected old terminal receipt must be retired when its fresh
        # detail no longer carries exact ordered slot metadata. Preserve
        # original task and failed state; don't synthesize a result.
        self.b.act("window.retiredReceipt="+goodpane)
        faulty=True;original=Handler.reply
        def reply(h,status,body,html=False):
            if (faulty and h.server is self.srv and h.command=="GET" and h.path=="/api/tasks/"+complete
                    and status==200):
                files=list(body["files"]);files[1]={**files[1],"event_id":files[0]["event_id"]}
                body={**body,"files":files}
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.poll()
            self.b.expect("!"+self.pane(complete)+"&&!window.retiredReceipt.isConnected&&!window.retiredReceipt.open&&"+
                          "!window.retiredReceipt.textContent.includes("+json.dumps(good[0][2])+")",
                          "malformed slot receipt remained accessible or retained stale detail")
            faulty=False;self.poll()
            self.b.expect(self.pane(complete)+"&&!"+self.pane(complete)+".open","fresh exact receipt did not recover")
        self.open_receipt(complete,good,False)
        self.b.act("window.oldVisitReceipt="+self.pane(complete))
        self.choose(b);self.choose(a)
        self.b.expect("!window.oldVisitReceipt.isConnected&&!window.oldVisitReceipt.open&&"+
                      "!window.oldVisitReceipt.textContent.includes("+json.dumps(good[0][2])+")&&"+
                      self.pane(complete)+"&&!"+self.pane(complete)+".open&&$('prompt').value==="+json.dumps(DRAFT)+"&&"+
                      "chatFileDraft().files[0]===window.stagedRaw",
                      "same-name conversation ABA revived old receipt or lost staged draft")
        self.assertEqual(self.api.request("/api/tasks/"+failed),old_failed)
        self.assertEqual(self.api.request("/api/tasks/"+complete),old_complete)
        self.assertEqual(self.api.request(BASE+"/threads/"+b+"/task-links")["tasks"],[])
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM batches").fetchone(),(2,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM files").fetchone(),(6,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox").fetchone(),(2,))
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite([
        InlineReceivedManifest("test_failed_and_complete_same_names_show_only_exact_current_registration_receipt")
    ])).wasSuccessful())
