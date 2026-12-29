"""Close a temporary comparison in a populated attachment tray without losing the originating card."""
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_relation_followup_webkit import RelationFollowupWebKit as Harness, materials, OLD, DRAFT, PANE, ENTITY, SEND, RESULT, STATUS, CLOSE
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import src


class FollowupReturn(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    pick=Harness.pick

    def test_close_reveals_exact_origin_above_other_cards_without_rechecking(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        owner=self.api.request(BASE+"/threads",{"title":"合成盘点"})["id"]
        self.poll();self.choose(owner)
        # Same names and instructions; the later comparison must return to its own action, not its neighbour.
        for i in range(2):
            self.pick(materials())
            self.b.act("$('prompt').value="+json.dumps(OLD)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('send').click()")
            self.b.expect("!sending&&document.querySelectorAll('[data-inline-relation-followup-open]').length==="+str(i+1),"completed mixed pair did not settle")
        self.b.act("$('prompt').value="+json.dumps(DRAFT)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('prompt').setSelectionRange(2,4)")
        self.pick((src("备选.txt",b"synthetic pending"),))
        self.b.act("""window.originButton=document.querySelector('[data-inline-relation-followup-open]');
        window.originId=originButton.closest('[data-inline-batch]').dataset.inlineBatch;
        window.inTray=e=>{const r=e.getBoundingClientRect(),t=$('linkedTaskList').getBoundingClientRect();
         return r.top>=Math.max(0,t.top)-1&&r.bottom<=Math.min(innerHeight,t.bottom)+1};
        window.staged=chatFileDraft().files[0]""")
        self.b.act("document.title=originId")
        self.b.spin(.1)
        task=self.b._title(self.b.view).decode()
        links=self.api.request(BASE+"/threads/"+owner+"/task-links")["tasks"]
        before={r["task_id"]:self.api.request("/api/tasks/"+r["task_id"])["result"] for r in links}
        with self.observe() as traffic:
            for key,success in (("Port.22",True),("Port.77",False)):
                self.b.act("originButton.scrollIntoView({block:'center'});originButton.focus({preventScroll:true})")
                keypress(self.b,0xff0d)
                self.b.act(ENTITY+".value="+json.dumps(key)+";"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+SEND+".focus()")
                keypress(self.b,0xff0d)
                if success:
                    self.b.expect("!"+RESULT+".hidden&&"+RESULT+".innerText.includes('甲-09')","verified temporary answer missing")
                    self.b.act(PANE+".querySelector('summary').click();"+PANE+".querySelector('summary').focus()")
                    keypress(self.b,0xff1b)
                else:
                    self.b.expect(RESULT+".hidden&&"+STATUS+".innerText.includes('没有显示原值')","missing entity not withheld")
                    self.b.act(CLOSE+".focus()");keypress(self.b,0xff0d)
                self.b.expect("!"+PANE+"&&document.activeElement===originButton&&inTray(originButton)",
                              "closing the temporary answer left its focused original comparison action clipped outside the attachment tray")
                self.b.expect("originButton.closest('[data-inline-batch]').dataset.inlineBatch===originId&&"
                              "document.querySelectorAll('[data-inline-relation-followup-open]').length===2&&"
                              "$('prompt').value==="+json.dumps(DRAFT)+"&&$('prompt').selectionStart===2&&$('prompt').selectionEnd===4&&chatFileDraft().files[0]===staged",
                              "returning to comparison altered draft selection, picked file, or task")
        self.assertEqual([(p,s) for m,p,s in traffic if m=="POST" or "/sources/" in p],
                         [(BASE+"/threads/"+owner+"/tasks/"+task+"/relation-followup",s) for s in (200,409)])
        self.assertEqual(self.api.request(BASE+"/threads/"+owner+"/task-links")["tasks"],links)
        self.assertEqual({k:self.api.request("/api/tasks/"+k)["result"] for k in before},before)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(defaultTest="FollowupReturn",verbosity=2)
