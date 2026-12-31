"""Manual, literal handoff of two exact local attachment citations into a recoverable plan."""
from ctypes import CDLL, c_char_p, c_void_p
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer as Fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_attachment_typed_field import txt, word, book, cols


class AttachmentFollowupExcerpt(TestCase):
    setUp = Fixture.setUp
    choose = Fixture.choose
    poll = Fixture.poll
    pick = Fixture.pick
    observe = Fixture.observe

    def test_copy_two_source_lines_save_once_and_reopen(self):
        private_display()
        b = self.b
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        thread = self.api.request(BASE+"/threads", {"title":"场馆核单"})["id"]
        self.poll()
        self.choose(thread)
        self.pick((txt("入口：西厅\n票根编号：青-47", name="清册.txt"),
                   word("场馆：西厅", "票根编号：青-47"), book(cols(8, "票根编号", "青-47"))))
        b.act("$('prompt').value='这三份附件的「票根编号」是什么？';$('prompt').dispatchEvent(new Event('input'));$('send').click()")
        b.expect("!sending&&document.querySelector('.inline-task-result')", "real local result")
        task, = self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"]
        path = "/api/tasks/"+task["task_id"]
        result = self.api.request(path)["result"]
        self.assertEqual(result["mode"], "literal-fields", result["text"])
        lines = result["text"].splitlines()
        excerpt = "\n".join(lines[next(i for i,l in enumerate(lines) if l.startswith("附件 1 · ")):][:2])
        self.assertIn('第 2 行', excerpt)
        self.assertIn('\n附件 2 · ', excerpt)
        self.assertIn('正文第 2 段', excerpt)
        self.assertLess(len(excerpt),160)
        self.poll()
        edit = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command", None, c_void_p, c_char_p)
        with self.observe() as traffic:
            b.act("""$('followupPanel').open=true;const src=document.querySelector('.inline-task-result');
                const excerpt="""+json.dumps(excerpt)+""";
                const text=src.firstChild,offset=text.data.indexOf(excerpt);
                const range=document.createRange();range.setStart(text,offset);range.setEnd(text,offset+excerpt.length);
                const selection=getSelection();selection.removeAllRanges();selection.addRange(range);""")
            b.expect("String(getSelection())==="+json.dumps(excerpt), "selected exact two visible citations")
            edit(b.view,b"Copy")
            b.spin(.1)
            b.act("$('followText').focus()")
            edit(b.view,b"Paste")
            b.expect("$('followText').value.length>0", "native private clipboard paste")
            b.act("$('followStep').value='逐份复核原行';$('followStep').dispatchEvent(new Event('input'));")
            self.assertEqual(traffic, [], "copying should have no service side effect")
            self.assertEqual(self.srv.assistant.store.followups(), [])
            b.act("$('followupForm').querySelector('button[type=submit]').click()")
            b.expect("!followupPointer&&$('followups').innerText.includes('逐份复核原行')","saved explicit follow-up")
            row, = self.api.request(BASE)["followups"]
            self.assertEqual([(p,s) for m,p,s in traffic if m=='POST'], [(BASE+'/followups',200)])
            self.assertEqual(row["text"], excerpt, "manual follow-up silently changed the copied citation boundaries")
            self.assertIsNone(row["reminder_id"])
        b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        target="document.querySelector("+json.dumps('[data-followup-id="'+row["id"]+'"] > p')+")"
        b.expect(target, "persisted plan present in fresh page")
        b.act("$('followupPanel').open=true")
        b.expect(target+".innerText==="+json.dumps(excerpt), "reopened item lost the two visibly separate source rows")
        self.assertEqual(self.api.request(path)["result"], result)
        self.assertEqual(self.api.request(BASE)["reminders"], [])
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__, defaultTest="AttachmentFollowupExcerpt", verbosity=2)
