"""Read long reminder plans by keyboard, without having to focus a cancellation."""
from unittest import TestCase, main
from unittest.mock import patch
from assistant_api import AssistantAPI
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.check_workbench_result_keyboard_webkit import keypress


class PlanReader(TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def test_keyboard_reads_passive_list_before_cancel_or_leaving_panel(self):
        b, store = self.b, self.srv.assistant.store
        text = "\n".join("合成清单第%02d项，带上明天要用的文件。" % i for i in range(38))
        a = store.schedule(text, "2099-11-01T08:00:00+00:00")
        other = store.schedule("另一条：" + text, "2099-11-02T08:00:00+00:00")
        store.cancel_reminder(a["id"])
        def refresh():
            b.act("window.updated=false;testPoll().then(()=>window.updated=true)")
            b.expect("updated", "ordinary overview returned")
        refresh()
        b.act("$('reminderPanel').open=true;$('remText').value='还在写的计划';"
              "$('remForm').querySelector('[type=submit]').focus()")
        b.expect("$('reminders').children.length===2 && $('reminders').scrollHeight>3*$('reminders').clientHeight", "tall reminder plans")
        posts = []
        original = AssistantAPI.handle
        def observe(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST": posts.append(path)
            return original(api, method, path, payload)
        with patch.object(AssistantAPI, "handle", observe):
            keypress(b, 0xff09)
            b.expect("document.activeElement===$('reminders')", "Tab skips plan text for a cancel action")
            keypress(b, 0xff57)
            b.expect("$('reminders').scrollTop+$('reminders').clientHeight >= $('reminders').scrollHeight-2", "cannot read bottom")
            keypress(b, 0xff50)
            b.expect("$('reminders').scrollTop<2", "cannot return to first lines")
            keypress(b, 0xff09)
            b.expect(f"document.activeElement.closest('li')?.dataset.reminderId==='{other['id']}' && "
                     "document.activeElement.textContent==='撤回提醒'", "explicit action is next, not activated")
            store.cancel_reminder(other["id"])
            refresh()
            b.act("$('remForm').querySelector('[type=submit]').focus()")
            keypress(b, 0xff09)
            b.expect("document.activeElement===$('reminders')&&!$('reminders').querySelector('button')&&"
                     "$('remText').value==='还在写的计划'", "cannot reach all-cancelled plan history or draft changed")
            keypress(b, 0xff56)
            b.expect("$('reminders').scrollTop>40", "cannot page through passive plan history")
        self.assertEqual(posts, [])
        self.assertFalse(self.turns)
        self.assertEqual([r["state"] for r in store.reminders()], ["cancelled","cancelled"])


if __name__ == "__main__": main()
