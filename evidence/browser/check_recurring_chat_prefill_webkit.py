"""Actual WebKit/HTTP/SQLite: opt-in recurring chat form handoff, not activation."""
from contextlib import contextmanager
import json
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Harness
from server import Handler


RAW = "每周五下午三点半提醒我核对清单"


class RecurringChatPrefill(TestCase):
    setUp = _Harness.setUp
    held = _Harness.held

    def conversations(self):
        a, b = [self.srv.assistant.store.new_thread("同名会话")["id"] for _ in range(2)]
        self.b.act("window.testPoll()")
        self.b.expect("state.threads.length===2", "both same-name conversations available")
        self.select(a)
        self.b.act("$('proposalOffset').value='+08:00';$('applyOffset').click()")
        return a, b

    def select(self, key):
        self.b.act(f"document.querySelector('#threads [data-thread-id=\"{key}\"]').click()")
        self.b.expect(f"active==='{key}'&&!sending", "exact conversation selected")

    def edit(self, value):
        self.b.act(f"$('prompt').value={json.dumps(value)};"
                   "$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")

    def preview(self):
        self.edit(RAW)
        self.b.act("$('send').click()")
        self.b.expect("!sending&&!!$('recurringPrefill')&&!$('recurringPrefill').hidden&&"
                      "!$('recurringPrefill').disabled&&$('proposalNotice').textContent.includes('未安排')",
                      "exact recurring chat review absent")

    def no_chat_writes(self, *ids):
        store = self.srv.assistant.store
        for key in ids:
            self.assertEqual(store.history(key), [])
            self.assertEqual(store.proposals(key), [])
        self.assertEqual(self.turns, [])

    @contextmanager
    def observe(self, *, hold=False, invalid=False):
        ready, release, posts = Event(), Event(), []
        old = Handler.reply
        def inspect(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST":
                posts.append((handler.path, status))
                if handler.path.endswith("/proposals"):
                    self.assertEqual(body.get("status"), "clarify")
                    if invalid:
                        body = {**body, "recurring_preview": {**body["recurring_preview"], "epoch":"unexpected"}}
                    ready.set()
                    if hold and not release.wait(15):
                        raise AssertionError("held preview was never released")
            return old(handler, status, body, html)
        with patch.object(Handler, "reply", inspect):
            try:
                yield ready, release, posts
            finally:
                release.set()

    def test_prefill_is_readonly_exact_form_then_explicit_save(self):
        a, b = self.conversations()
        with self.observe() as (_, _, posts):
            self.preview()
            self.assertEqual(posts, [(BASE+"/threads/"+a+"/proposals", 200)])
            self.b.act("$('recurringPrefill').click()")
            self.b.expect("$('recurringPanel').open&&!$('rcCreate').disabled&&$('rcText').value==='核对清单'&&"
                          "$('rcTime').value==='15:30'&&$('rcRepeat').value==='4'&&$('rcZone').value==='UTC+08:00'&&"
                          "$('recurringPrefill').hidden&&$('proposalNotice').textContent.includes('尚未启用')&&"
                          f"$('prompt').value==={json.dumps(RAW)}", "exact form handoff not visible")
            self.assertEqual(posts, [(BASE+"/threads/"+a+"/proposals", 200)], "prefill sent a write")
            self.assertEqual(self.api.request(BASE+"/recurring")["rules"], [])
            self.no_chat_writes(a,b)
            self.b.act("$('rcCreate').click()")
            self.b.expect("$('rcRules').textContent.includes('核对清单')&&$('rcRules').textContent.includes('每周五 15:30 · UTC+08:00')",
                          "separate explicit Save and Enable not preserved")
            self.assertEqual(posts, [(BASE+"/threads/"+a+"/proposals", 200),(BASE+"/recurring",200)])
            rule, = self.api.request(BASE+"/recurring")["rules"]
            self.assertEqual((rule["text"], rule["zone"], rule["minute"], rule["weekday"], rule["active"]),
                             ("核对清单","UTC+08:00","15:30",4,True))

    def test_existing_form_draft_blocks_overwrite(self):
        a,b = self.conversations()
        with self.observe() as (_,_,posts):
            self.b.act("$('recurringPanel').open=true")
            self.b.expect("!$('rcCreate').disabled", "ordinary rule list ready")
            self.b.act("$('rcText').value='尚未保存的旧规则';$('rcTime').value='06:45';$('rcRepeat').value='1';$('rcZone').value='UTC'")
            self.preview()
            self.b.act("$('recurringPrefill').click()")
            self.b.expect("$('proposalNotice').textContent.includes('未覆盖')&&$('rcText').value==='尚未保存的旧规则'&&"
                          "$('rcTime').value==='06:45'&&$('rcRepeat').value==='1'&&$('rcZone').value==='UTC'",
                          "current unsent form changed")
            self.assertEqual(posts,[(BASE+"/threads/"+a+"/proposals",200)])
            self.assertEqual(self.api.request(BASE+"/recurring")["rules"],[])
            self.no_chat_writes(a,b)

    def test_same_name_and_draft_change_retires_candidate(self):
        a,b = self.conversations()
        with self.observe() as (_,_,posts):
            self.preview()
            self.edit("另一条未发送原稿")
            self.b.expect("$('recurringPrefill').hidden", "edited draft did not retire preview")
            self.edit(RAW)
            self.b.expect("$('recurringPrefill').hidden", "restoring exact text resurrected preview")
            self.preview()
            self.select(b)
            self.edit(RAW)
            self.b.expect("$('recurringPrefill').hidden", "same-title conversation inherited old preview")
            self.select(a)
            self.b.expect("$('recurringPrefill').hidden", "return to original conversation restored stale preview")
            self.b.act("$('recurringPrefill').click()")
            self.assertEqual(posts,[(BASE+"/threads/"+a+"/proposals",200)]*2)
            self.assertEqual(self.api.request(BASE+"/recurring")["rules"],[])
            self.no_chat_writes(a,b)

    def test_late_preview_after_edit_and_return_is_not_eligible(self):
        a,b = self.conversations()
        with self.observe(hold=True) as (ready,release,posts):
            self.edit(RAW)
            self.b.act("$('send').click()")
            self.held(ready)
            self.edit("临时编辑")
            self.edit(RAW)
            release.set()
            self.b.expect("!sending&&!!$('recurringPrefill')&&$('recurringPrefill').hidden",
                          "late preview acquired new edit generation")
            self.b.act("$('recurringPrefill').click()")
            self.assertEqual(posts,[(BASE+"/threads/"+a+"/proposals",200)])
            self.assertEqual(self.api.request(BASE+"/recurring")["rules"],[])
            self.no_chat_writes(a,b)

    def test_unknown_or_malformed_preview_is_not_a_form_grant(self):
        a,b = self.conversations()
        with self.observe(invalid=True) as (_,_,posts):
            self.edit(RAW)
            self.b.act("$('send').click()")
            self.b.expect("!sending&&!!$('recurringPrefill')&&$('recurringPrefill').hidden",
                          "malformed optional fields became an actionable handoff")
            self.b.act("$('recurringPrefill').click()")
            self.assertEqual(posts,[(BASE+"/threads/"+a+"/proposals",200)])
            self.assertEqual(self.api.request(BASE+"/recurring")["rules"],[])
            self.no_chat_writes(a,b)


if __name__ == "__main__":
    from evidence.browser.measure_offline_first_turn_webkit import private_display
    from unittest import TestSuite, TextTestRunner
    private_display()
    cases = [name for name in RecurringChatPrefill.__dict__ if name.startswith("test_")]
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite(RecurringChatPrefill(n) for n in cases)).wasSuccessful())
