"""Distinguish completed same-name follow-ups without confusing due and actual time."""
from ctypes import CDLL, c_int, c_void_p
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class FollowupDoneClock(unittest.TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def test_same_title_distinct_done_clock_is_verified_even_across_outage(self):
        b, store = self.b, self.srv.assistant.store
        rows = [store.new_followup("验收同名样稿", "核对附件并联系编辑",
                                   "2099-06-01T12:30:35.000000+00:00" if i == 0 else None)
                for i in range(3)]
        done = [store.complete_followup(row["id"]) for row in rows[:2]]
        self.assertNotEqual(done[0]["completed_at"], done[1]["completed_at"])
        # The cards must not substitute their creation or reminder times.
        expected = [row["completed_at"].replace("T", " ") for row in done]
        original = store.followups()
        wire = []
        real = AssistantAPI.handle

        def observe(api, method, path, payload=None):
            if api is self.srv.assistant:
                wire.append((method, path))
            return real(api, method, path, payload)

        with patch.object(AssistantAPI, "handle", observe):
            b.act("window.testPoll()")
            b.expect("state.followups.length===3", "real distinct rows received")
            b.act("$('followupPanel').open=true;"
                  "window.card=id=>document.querySelector('#followups [data-followup-id=\"'+id+'\"]');"
                  "$('prompt').value='草稿甲\\n草稿乙';$('prompt').dispatchEvent(new Event('input'));"
                  "$('prompt').setSelectionRange(2,5);"
                  "$('followStep').value='另一件事：不提交';$('followStep').focus()")
            win = bind(CDLL("libgtk-3.so.0"), "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
            resize = bind(CDLL("libgtk-3.so.0"), "gtk_window_resize", None, c_void_p, c_int, c_int)
            for width in (320, 1160):
                resize(win, width, 640)
                b.expect(f"innerWidth==={width}", "fixture viewport")
                for i,row in enumerate(done):
                    selector = f"card({json.dumps(row['id'])})"
                    b.expect(f"{selector}.innerText.includes('完成时间（本机）')&&"
                             f"{selector}.innerText.includes({json.dumps(expected[i])})&&"
                             f"!{selector}.innerText.includes({json.dumps(expected[1-i])})&&"
                             f"{selector}.scrollWidth<={selector}.clientWidth+1",
                             "completed rows do not show their individual actual times")
                b.expect(f"!card({json.dumps(rows[2]['id'])}).innerText.includes('完成时间')",
                         "open sibling has no completed timestamp")
            self.drop.set()
            b.act("window.testPoll()")
            b.expect("$('listSyncStatus').textContent.includes('列表暂未刷新')", "real 503 arrived")
            for i,row in enumerate(done):
                selector = f"card({json.dumps(row['id'])})"
                b.expect(f"{selector}.innerText.includes('完成时间待核对')&&"
                         f"!{selector}.innerText.includes({json.dumps(expected[i])})", "stale clock withheld")
            self.drop.clear()
            b.act("window.testPoll()")
            b.expect(f"card({json.dumps(done[0]['id'])}).innerText.includes({json.dumps(expected[0])})&&"
                     f"card({json.dumps(done[1]['id'])}).innerText.includes({json.dumps(expected[1])})&&"
                     "document.activeElement===$('followStep')&&$('followStep').value==='另一件事：不提交'&&"
                     "$('prompt').value==='草稿甲\\n草稿乙'&&$('prompt').selectionStart===2&&$('prompt').selectionEnd===5",
                     "recovery restores only verified times and keeps drafts, selection and focus")
        self.assertEqual(wire, [("GET", "/api/assistant")] * 3)
        self.assertEqual(store.followups(), original)
        self.assertFalse(self.turns)


if __name__ == "__main__":
    private_display()
    unittest.main(defaultTest="FollowupDoneClock", verbosity=2)
