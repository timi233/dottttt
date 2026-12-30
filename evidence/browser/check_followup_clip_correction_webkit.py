"""A person's explicit copy/paste from a displayed synthetic reply must never save a clipped plan."""
from ctypes import CDLL, c_char_p, c_int, c_void_p
import json
from unittest import TestCase, main
from unittest.mock import patch

from server import Handler
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as Fixture
from evidence.mobile.run_webkit_relay_draft import bind


class FollowupClipCorrection(TestCase):
    setUp = Fixture.setUp

    def test_visible_excerpt_paste_correct_then_record(self):
        private_display()  # The native clipboard below is private to this disposable X server.
        b, store = self.b, self.srv.assistant.store
        thread = store.new_thread("合成交接结果")
        title = "甲" * 160 + "东库"
        step = "乙" * 2048 + "只联系东库"
        for text in (title, step):
            store.append(thread["id"], "assistant", text)
        # Use the real scoped loaders (no fake HTTP) to observe their existing
        # completion promises. A status receipt is painted before its ordinary
        # dashboard refresh and same-thread metadata reads have completed.
        b.act("""window.fixtureReaders=[];
          for(const name of ['loadProposals','loadTracked','loadLinkedTasks']){
            const actual=window[name];
            window[name]=(...args)=>{
              const mark={name,thread:args[0],done:false};fixtureReaders.push(mark);
              const result=actual(...args);
              void result.then(()=>{mark.done=true},()=>{mark.done=true});
              return result;
            };
          }
        """)
        edit = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command", None, c_void_p, c_char_p)
        gtk = CDLL("libgtk-3.so.0")
        win = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        wire = []
        # Observe at the HTTP handler: task-links and file routes are served
        # by Workbench directly, outside AssistantAPI.handle.
        real = Handler.serve

        def watch(handler):
            if handler.server is self.srv and handler.path.startswith("/api/"):
                wire.append((handler.command, handler.path))
            return real(handler)

        with patch.object(Handler, "do_GET", watch), patch.object(Handler, "do_POST", watch):
            b.act("window.pollDone=false;window.testPoll().then(()=>window.pollDone=true)")
            b.expect(f"pollDone&&!!document.querySelector('[data-thread-id=\"{thread['id']}\"]')", "thread available")
            b.act(f"document.querySelector('[data-thread-id=\"{thread['id']}\"]').click()")
            b.expect("!threadBusy&&document.querySelectorAll('#messages .bubble p').length===2&&"
                     "fixtureReaders.length===3&&fixtureReaders.every(r=>r.done&&r.thread===active)",
                     "explicit selection and its ordinary reads have settled")
            thread_path = "/api/assistant/threads/" + thread["id"]
            self.assertCountEqual(wire, [("GET", "/api/assistant"), ("GET", thread_path)] +
                                  [("GET", thread_path + "/" + p) for p in ("proposals", "turns", "task-links")])
            wire.clear()
            b.act("""fixtureReaders.length=0;
              window.write=(id,text)=>{const input=$(id);input.value=text;input.dispatchEvent(new Event('input',{bubbles:true}))};
              write('prompt','另一条对话草稿，不发送');$('prompt').setSelectionRange(2,4);
              $('followupPanel').querySelector('summary').click();
              window.submitFollow=$('followupForm').querySelector('button[type=submit]');
              window.selectReply=i=>{const p=document.querySelectorAll('#messages .bubble p')[i];
                p.scrollIntoView();const r=document.createRange();r.selectNodeContents(p);
                getSelection().removeAllRanges();getSelection().addRange(r)};
            """)
            for i, (field, text, width) in enumerate((("followText", title, 320), ("followStep", step, 1160))):
                resize(win, width, 640)
                b.expect(f"innerWidth==={width}", "fixture viewport")
                b.act(f"selectReply({i})")
                b.expect(f"String(getSelection())==={json.dumps(text)}", "copied only from displayed reply")
                edit(b.view, b"Copy")
                b.spin(.12)
                b.act(f"$('{field}').focus()")
                b.expect(f"document.activeElement===$('{field}')", "follow-up field focused")
                edit(b.view, b"Paste")
                b.expect(f"$('{field}').value.length>0", "native paste occurred")
                b.expect(f"$('{field}').value==={json.dumps(text)}", f"native paste silently clipped selected reply in {field}")
            for field, fixed in (("followText","复核东库"),("followStep","只联系东库")):
                b.act("submitFollow.click()")
                b.expect(f"document.activeElement===$('{field}')&&$('{field}').getAttribute('aria-invalid')==='true'&&"
                         f"!$('{field}Error').hidden&&$('{field}Error').innerText.includes('超出')",
                         "overlong text not rejected where the user can correct it")
                self.assertEqual(wire, [])
                self.assertEqual(store.followups(), [])
                b.act(f"write('{field}',{json.dumps(fixed)})")
            b.act("$('followupPanel').querySelector('summary').click()")
            b.expect("!$('followupPanel').open&&$('followStep').value==='只联系东库'&&$('followText').value==='复核东库'",
                     "leaving the editor should not commit or lose edits")
            self.assertEqual(wire, [])
            b.expect("fixtureReaders.length===0", "copy, reject, correct and close caused no scoped reload")
            b.act("$('followupPanel').querySelector('summary').click();submitFollow.click()")
            b.expect("!submitFollow.disabled&&$('followups').innerText.includes('只联系东库')&&"
                     "$('prompt').value==='另一条对话草稿，不发送'&&$('prompt').selectionStart===2&&$('prompt').selectionEnd===4",
                     "explicit corrected create or concurrent draft missing")
            b.expect("fixtureReaders.length===2&&fixtureReaders.every(r=>r.done&&r.thread===active)&&"
                     "fixtureReaders.some(r=>r.name==='loadTracked')&&fixtureReaders.some(r=>r.name==='loadLinkedTasks')",
                     "ordinary post-receipt dashboard refresh and exact same-thread metadata reads have settled")
        # Allow only the existing post-commit dashboard refresh and existing
        # current-conversation status reads: no content/history reread, task
        # artifact read, second creation, or action from the corrected draft.
        self.assertEqual(wire[:2], [("POST", "/api/assistant/followups"), ("GET", "/api/assistant")], wire)
        self.assertCountEqual(wire[2:], [("GET", thread_path + "/turns"), ("GET", thread_path + "/task-links")])
        print("explicit corrected submit wire:", [(m,p.replace(thread["id"], "<selected-thread>")) for m,p in wire], flush=True)
        row, = store.followups()
        self.assertEqual((row["text"],row["next_step"],row["due_at"]),("复核东库","只联系东库",None))
        self.assertFalse(store.reminders())
        self.assertFalse(self.turns)


if __name__ == "__main__":
    main(defaultTest="FollowupClipCorrection", verbosity=2)
