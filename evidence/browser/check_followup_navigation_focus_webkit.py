"""Ordinary Web follow-up navigation across actual dashboard snapshots."""
from ctypes import CDLL, c_int, c_void_p
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind


class FollowupNavigationFocus(unittest.TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def test_long_list_same_title_focus_survives_remote_arrival(self):
        b, store = self.b, self.srv.assistant.store
        records = [store.new_followup("相同名称的合成事项", f"核对合成记录 {i}") for i in range(14)]
        target, sibling = records[2], records[3]
        selector = f"document.querySelector('#followups [data-followup-id=\"{target['id']}\"]')"
        posts = []
        real = AssistantAPI.handle

        def record(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST":
                posts.append((path, payload))
            return real(api, method, path, payload)

        with patch.object(AssistantAPI, "handle", record):
            b.act("window.testPoll()")
            b.expect("state.followups.length===14", "real list arrived")
            b.act("document.querySelector('#followupPanel').open=true;"
                  "$('followText').value='尚未保存的事项';$('followStep').value='尚未保存的下一步';"
                  f"window.originalCard={selector};window.originalButton=originalCard.querySelector('button');"
                  "originalButton.focus();originalButton.scrollIntoView({block:'nearest'});")
            b.expect("innerWidth<=400&&document.activeElement===originalButton&&"
                     "originalCard.textContent.includes('核对合成记录 2')&&"
                     "$('followups').scrollTop>0", "exact keyboard control behind long history is focused")
            new = store.new_followup("相同名称的合成事项", "另一窗口新事项")
            b.act("window.testPoll()")
            b.expect(f"state.followups.length===15&&$('followups').firstElementChild.dataset.followupId==='{new['id']}'",
                     "real newly created record arrived")
            b.expect(f"document.activeElement===originalButton&&originalButton.isConnected&&"
                     f"originalCard==={selector}&&originalCard.textContent.includes('核对合成记录 2')&&"
                     "(()=>{const r=originalButton.getBoundingClientRect(),l=$('followups').getBoundingClientRect();"
                     "return r.top>=Math.max(0,l.top)-1&&r.bottom<=Math.min(innerHeight,l.bottom)+1})()&&"
                     "$('followText').value==='尚未保存的事项'&&$('followStep').value==='尚未保存的下一步'",
                     "remote arrival lost exact focused card/button or altered draft")
            # An actual completion from another local window must not leave
            # the old actionable button focused or silently focus a sibling.
            store.complete_followup(target["id"])
            b.act("window.testPoll()")
            b.expect(f"state.followups.find(r=>r.id==='{target['id']}').state==='done'&&"
                     f"!originalButton.isConnected&&document.activeElement==={selector}&&"
                     f"!{selector}.querySelector('button')&&"
                     f"state.followups.find(r=>r.id==='{sibling['id']}').state==='open'",
                     "changed target must retire its action and focus only its passive card")
            # Editing the form independently must keep focus when an unrelated
            # record appears; use an actual wider desktop viewport too.
            gtk = CDLL("libgtk-3.so.0")
            window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
            bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(window, 1160, 800)
            b.expect("innerWidth>1050", "desktop width reached")
            b.act("$('followStep').focus()")
            store.new_followup("相同名称的合成事项", "桌面期间的新事项")
            b.act("window.testPoll()")
            b.expect("state.followups.length===16&&document.activeElement===$('followStep')&&"
                     "$('followStep').value==='尚未保存的下一步'",
                     "passive update stole focus from independent draft")
        self.assertEqual(posts, [])
        rows = store.followups()
        self.assertEqual(len(rows), 16)
        self.assertEqual([r["id"] for r in rows if r["state"] == "done"], [target["id"]])
        self.assertEqual(store.reminders(), [])

    def test_linked_plan_changes_in_place_without_losing_focus(self):
        b, store = self.b, self.srv.assistant.store
        row = store.new_followup("已关联提醒的合成事项", "核对计划", "2099-01-02T03:04:05.000000+00:00")
        selector = f"document.querySelector('#followups [data-followup-id=\"{row['id']}\"]')"
        posts = []
        real = AssistantAPI.handle

        def record(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST":
                posts.append((path, payload))
            return real(api, method, path, payload)

        with patch.object(AssistantAPI, "handle", record):
            b.act("window.testPoll()")
            b.expect(f"!!{selector}&&{selector}.querySelector('[data-followup-plan-status]').textContent.includes('待触发')",
                     "actual current scheduled plan arrived")
            b.act("$('followupPanel').open=true;"
                  f"window.planCard={selector};window.planLabel=planCard.querySelector('[data-followup-plan-status]');"
                  "window.planButton=planCard.querySelector('button');planButton.focus();"
                  f"window.originalPlanRow=JSON.stringify(state.followups.find(r=>r.id==='{row['id']}'));")
            b.expect("document.activeElement===planButton", "exact follow-up control focused")
            # Real linked-plan cancellation in another local client does not
            # mutate the follow-up row or authorize any click from this tab.
            store.cancel_reminder(row["reminder_id"])
            b.act("window.testPoll()")
            b.expect(f"JSON.stringify(state.followups.find(r=>r.id==='{row['id']}'))===originalPlanRow&&"
                     "planLabel.textContent==='关联提醒：已撤回 · 不会触发'&&"
                     f"planCard==={selector}&&planLabel.isConnected&&document.activeElement===planButton&&planButton.isConnected",
                     "unchanged reused follow-up card retained a stale linked label or lost focus")
            self.drop.set()
            b.act("window.testPoll()")
            b.expect("planLabel.textContent==='关联提醒：状态待核对'&&document.activeElement===planButton",
                     "outage must retire linked label in place")
            self.drop.clear()
            b.act("window.testPoll()")
            b.expect("planLabel.textContent==='关联提醒：已撤回 · 不会触发'&&document.activeElement===planButton",
                     "verified recovery did not repaint the reused label in place")
        self.assertEqual(posts, [])
        self.assertEqual(store.followups(), [row])
        self.assertEqual(store.followup_receipt(row["id"])["reminder"]["state"], "cancelled")

    def test_replacement_service_does_not_focus_new_copy_of_old_button(self):
        b, old = self.b, self.srv.assistant
        row = old.store.new_followup("合成事项", "核对同一编号")
        selector = f"document.querySelector('#followups [data-followup-id=\"{row['id']}\"]')"
        b.act("window.testPoll()")
        b.expect(f"!!{selector}", "real fixture record arrived")
        b.act("$('followupPanel').open=true;"
              f"window.oldFocus={selector}.querySelector('button');oldFocus.focus();")
        b.expect("document.activeElement===oldFocus", "exact old service control focused")
        self.addCleanup(setattr, self.srv, "assistant", old)
        self.srv.assistant = AssistantAPI(old.store, actions=old.actions, file_watch=old.file_watch)
        epoch = self.srv.assistant._memory_create_epoch
        self.assertNotEqual(epoch, old._memory_create_epoch)
        b.act("window.testPoll()")
        b.expect(f"state.memory_create_epoch==='{epoch}'&&!!{selector}&&"
                 f"document.activeElement===$('followupPanel').querySelector('summary')&&"
                 f"!oldFocus.isConnected&&{selector}.querySelector('button')!==oldFocus",
                 "old keyboard action moved into new service instead of passive section heading")
        self.assertEqual(old.store.followups(), [row])
        self.assertEqual(old.store.reminders(), [])

if __name__ == "__main__":
    unittest.main()
