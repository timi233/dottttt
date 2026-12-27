"""Real local chat with explicit DOM IME events and hardware-keyboard fixture.

The private X11 keyboard sends Ctrl+Enter; composition notifications model
ordinary preedit and WebKit's legacy keyCode 229 boundary, not a native IME.
All resulting HTTP and SQLite traffic is real and offline.
"""
import json
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from test_attachment_typed_field import src
from server import Handler


class ChatIMEReceipt(TestCase):
    def setUp(self):
        Harness.setUp(self)
        self.enterContext(patch("server.ask_model",side_effect=AssertionError("no inference")))
        self.enterContext(patch.object(AssistantAPI,"_model_response",side_effect=AssertionError("no inference")))

    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    held=DashboardPollWebKit.held
    pick=MixedFieldComposer.pick
    initial="  合成待确认文字  "
    final="  合成已经完成输入的文字  "

    def siblings(self):
        a,b = [self.api.request(BASE+"/threads",{"title":"同名会话"})["id"] for _ in range(2)]
        self.poll()
        self.choose(a)
        return a,b

    def draft(self,raw):
        self.b.act("$('prompt').value="+json.dumps(raw)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('prompt').focus()")

    def start(self):
        self.b.act("$('prompt').dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true,data:''}));")
        self.b.expect("promptComposing&&document.activeElement===$('prompt')","actual DOM preedit state not entered")

    def end(self):
        self.b.act("$('prompt').dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'完成'}));")
        self.b.expect("!promptComposing","composition did not end")

    def check_turn(self,a,b,events):
        self.assertEqual([m["text"] for m in self.srv.assistant.store.history(a) if m["role"]=="user"],[self.final.strip()])
        self.assertEqual(self.srv.assistant.store.history(b),[])
        path=BASE+"/threads/"+a
        self.assertEqual([(p,s) for m,p,s in events if m=="POST"],[(path+"/proposals",200),(path+"/turns",200)])

    def test_preedit_shortcut_and_button_wait_for_finished_text(self):
        a,b=self.siblings()
        self.release.set()
        self.draft(self.initial)
        self.start()
        with self.observe() as events:
            ctrl_enter(self.b.view)
            self.b.spin(.6)
            self.assertFalse(any(m=="POST" for m,_,_ in events),"shortcut sent pending preedit")
            self.b.act("$('send').click()")
            self.b.spin(.6)
            self.assertFalse(any(m=="POST" for m,_,_ in events),"button sent pending preedit")
            self.b.expect("active==="+json.dumps(a)+"&&!sending&&$('prompt').value.includes('合成待确认文字')",
                          "preedit was erased without a finished user send")
            self.end()
            self.draft(self.final)
            ctrl_enter(self.b.view)
            self.b.expect("!sending&&$('messages').textContent.includes('合成已经完成输入的文字')&&$('prompt').value===''",
                          "finished composition did not use normal save")
            self.check_turn(a,b,events)

    def test_legacy_ime_key_229_is_not_explicit_send(self):
        a,b=self.siblings()
        self.release.set()
        self.draft(self.initial)
        with self.observe() as events:
            self.b.act("""(()=>{const key=new KeyboardEvent('keydown',{key:'Enter',ctrlKey:true,bubbles:true,cancelable:true,isComposing:false});
                Object.defineProperty(key,'keyCode',{value:229});$('prompt').dispatchEvent(key)})()""")
            self.b.spin(.6)
            self.assertFalse(any(m=="POST" for m,_,_ in events),"legacy IME event sent raw text")
            self.b.expect("!sending&&$('prompt').value==="+json.dumps(self.initial),"legacy confirmation mutated draft")
            self.draft(self.final)
            ctrl_enter(self.b.view)
            self.b.expect("!sending&&$('messages').textContent.includes('合成已经完成输入的文字')","normal keyboard send lost")
            self.check_turn(a,b,events)

    def test_attachment_button_waits_for_finished_instruction(self):
        a,b=self.siblings()
        files=tuple(src(f"合成{n}.txt","负责人：苔青".encode()) for n in range(1,4))
        self.pick(files)
        self.draft("三份附件的「负责人」")
        self.start()
        with self.observe() as events:
            self.b.act("$('send').click()")
            self.b.spin(.6)
            self.assertFalse(any(m=="POST" for m,_,_ in events),"unfinished instruction sent attachment originals")
            self.b.expect("!sending&&$('chatFiles').children.length===3&&!chatFileDraft().attempt",
                          "preedit changed the staged original files")
            self.end()
            self.draft("这三份附件的「负责人」是什么？")
            self.b.act("$('send').click()")
            self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('苔青')",
                          "ordinary explicit finished attachment task unavailable")
            links=self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            self.assertEqual(len(links),1)
            task=links[0]["task_id"]
            self.assertEqual([(p,s) for m,p,s in events if m=="POST"],
                             [(BASE+"/threads/"+a+"/attachment-batches",201)]+[("/api/tasks/"+task+"/files",200)]*3)
            self.assertEqual(self.api.request(BASE+"/threads/"+b+"/task-links")["tasks"],[])

    def late(self,*,proposal):
        a,b=self.siblings()
        path=BASE+"/threads/"+a
        raw="  记个跟进：合成记录；下一步：整理笔记  " if proposal else self.final
        held,release=Event(),Event()
        events=[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent","") and handler.command=="POST":
                events.append((handler.path,status))
                if proposal and handler.path==path+"/proposals":
                    held.set()
                    if not release.wait(15):raise AssertionError("proposal receipt not released")
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.draft(raw)
                ctrl_enter(self.b.view)
                self.held(held if proposal else self.turn_held)
                self.b.act("$('prompt').focus();$('prompt').setSelectionRange(4,4)")
                self.start() # preedit may have no committed textarea value different from the old text yet.
                release.set()
                self.release.set()
                self.b.expect("!sending&&promptComposing&&document.activeElement===$('prompt')&&"
                              "$('prompt').value==="+json.dumps(raw)+"&&$('prompt').selectionStart===4",
                              "valid late receipt erased preedit or moved focus")
                self.end()
                self.draft("这是继续编辑的新内容")
                self.b.expect("$('prompt').value==='这是继续编辑的新内容'&&document.activeElement===$('prompt')",
                              "cannot continue editing after genuine receipt")
            finally:
                release.set()
                self.release.set()
        self.assertEqual(events,[(path+"/proposals",200)]+([] if proposal else [(path+"/turns",200)]))
        self.assertEqual([m["text"] for m in self.srv.assistant.store.history(a) if m["role"]=="user"],[raw.strip()])
        self.assertEqual(self.srv.assistant.store.history(b),[])
        if proposal:
            self.assertEqual([p["state"] for p in self.api.request(path+"/proposals")["proposals"]],["pending"])
            self.assertEqual(self.api.request(BASE)["followups"],[])

    def test_late_turn_receipt_does_not_erase_preedit(self):
        self.late(proposal=False)

    def test_late_proposal_receipt_does_not_erase_preedit_or_focus_review(self):
        self.late(proposal=True)


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="ChatIMEReceipt",verbosity=2)
