"""A real sibling registration or completed task must not strand a keyboard reader."""
from base64 import b64encode
from time import monotonic, sleep
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import src


class ResumeActionFocus(TestCase):
    setUp, poll, choose, observe = Harness.setUp, Harness.poll, Harness.choose, Harness.observe
    originals = tuple(src(n, f"负责人：苔青\n序号：{i}".encode()) for i,n in enumerate(("a.txt","b.txt")))

    def register(self, thread, rid):
        manifest = [{"filename":n,"sha256":h} for n,_,h in self.originals]
        return self.api.request(BASE+"/threads/"+thread+"/attachment-batches", {
            "request_id":rid,"instruction":"两份附件的「负责人」是谁？","expected":2,"files":manifest},
            source_preview=True)["batch_id"]

    def prep(self):
        model=self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        thread=self.api.request(BASE+"/threads",{"title":"合成会话"})["id"]
        rid="a"*32
        target=self.register(thread,rid)
        self.poll();self.choose(thread)
        self.b.act(f"window.target='{target}';window.resumeFor=id=>document.querySelector('[data-continue-batch=\"'+id+'\"]');"
                   "window.card=id=>document.querySelector('[data-inline-batch=\"'+id+'\"]');"
                   "$('prompt').value='未发送的独立草稿';$('prompt').dispatchEvent(new Event('input'));")
        self.b.expect("resumeFor(target)&&!resumeFor(target).disabled","original collecting task loaded")
        return thread,rid,target,model

    def test_sibling_registration_and_target_completion_preserve_exact_keyboard_destination(self):
        thread,rid,target,model=self.prep()
        self.b.act("resumeFor(target).focus();window.oldResume=resumeFor(target)")
        self.b.expect("document.activeElement===oldResume","keyboard focused exact resume action")
        with self.observe() as traffic:
            twin=self.register(thread,"b"*32)
            self.poll()
            self.b.expect(f"resumeFor('{twin}')&&resumeFor(target)","second identical collecting batch loaded")
            self.b.expect("document.activeElement===resumeFor(target)&&$('chatResumeFiles').hidden",
                          "passive sibling registration lost the focused original resume action")
            press_return(self.b.view)
            self.b.expect("!$('chatResumeFiles').hidden&&resumeDraft.item.task_id===target&&"
                          "document.activeElement===$('chatResumeTitle')",
                          "keyboard opened a sibling or failed to open the exact original")
            self.b.act("$('chatResumeCancel').click()")
            self.b.expect("document.activeElement===resumeFor(target)&&$('chatResumeFiles').hidden",
                          "closing did not return to original control")
            for i,(name,data,_) in enumerate(self.originals):
                self.api.request("/api/tasks/"+target+"/files",{"event_id":rid+":"+str(i),
                                 "filename":name,"data":b64encode(data).decode()})
            end=monotonic()+5
            while monotonic()<end and self.api.request("/api/tasks/"+target)["state"]!="complete":sleep(.025)
            self.assertEqual(self.api.request("/api/tasks/"+target)["state"],"complete")
            self.poll()
            self.b.expect("card(target)?.querySelector('.inline-task-result')&&!resumeFor(target)",
                          "original completed task not shown")
            self.b.expect(f"document.activeElement===card(target).querySelector('.inline-task-result')&&resumeFor('{twin}')&&"
                          "$('chatResumeFiles').hidden&&$('prompt').value==='未发送的独立草稿'",
                          "terminal transition stranded keyboard reader or moved to identically named sibling")
            self.assertFalse(any(method=="POST" for method,_,_ in traffic))
        model.assert_not_called()

    def test_unrelated_composer_is_not_refocused(self):
        thread,_,_,model=self.prep()
        self.b.act("$('prompt').focus();$('prompt').setSelectionRange(2,5)")
        with self.observe() as traffic:
            twin=self.register(thread,"c"*32)
            self.poll()
            self.b.expect(f"resumeFor('{twin}')&&document.activeElement===$('prompt')&&"
                          "$('prompt').selectionStart===2&&$('prompt').selectionEnd===5&&$('chatResumeFiles').hidden",
                          "collecting card drew focus away from unrelated selected draft")
            self.assertFalse(any(method=="POST" for method,_,_ in traffic))
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(defaultTest="ResumeActionFocus", verbosity=2)
