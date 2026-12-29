"""A conversation draft and two indistinguishable plans: navigate by the verified link only."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Fixture
from server import Handler


class LinkedReminderVisit(unittest.TestCase):
    setUp = _Fixture.setUp

    def poll(self):
        self.b.act("window.donePoll=false;testPoll().then(()=>window.donePoll=true)")
        self.b.expect("window.donePoll===true", "ordinary overview response")

    def test_same_caption_and_instant_open_only_exact_link_leave_draft_untouched(self):
        b, store = self.b, self.srv.assistant.store
        thread = store.new_thread("合成周末安排")
        topic, step, due = "确认周末地点", "问场地", "2098-07-11T11:00:00.000000+00:00"
        pairs = [store.new_followup(topic, step, due) for _ in range(2)]
        orphan = store.new_followup(topic, step)
        before = store.reminders()
        self.assertEqual(len({(r["text"], r["due_at"], r["state"]) for r in before}), 1)
        by_id = lambda k, id_: f"document.querySelector('[data-{k}-id={json.dumps(id_)}]')"
        posts = []
        handle = AssistantAPI.handle
        def observe(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST":
                posts.append(path)
            return handle(api, method, path, payload)
        with patch.object(AssistantAPI, "handle", observe):
            self.poll()
            b.act(f"{by_id('thread', thread['id'])}.click()")
            b.expect(f"active==={json.dumps(thread['id'])}&&!threadBusy", "selected actual existing conversation")
            b.act("const editor=$('prompt');editor.value='周末未发送的原稿';editor.dispatchEvent(new Event('input'));"
                  "$('followupPanel').open=true;")
            # Every visible target below has the same text/time and state; a
            # label search or jump-to-earliest would select the wrong sibling.
            for row in pairs:
                card = by_id("followup", row["id"])
                link = f"{card}.querySelector('[data-linked-reminder]:not([hidden])')"
                b.expect(f"!!{link}&&{link}.textContent.includes('查看关联提醒')", "missing exact read-only way to distinguish identical plans")
                b.act(f"{link}.click()")
                b.expect(f"$('reminderPanel').open&&document.activeElement==={by_id('reminder', row['reminder_id'])}&&"
                         "document.activeElement.tagName==='LI'&&$('prompt').value==='周末未发送的原稿'",
                         "only the exact passive plan should be opened; no cancel/complete or draft reset")
            b.expect(f"!{by_id('followup', orphan['id'])}.querySelector('[data-linked-reminder]:not([hidden])')",
                     "no link should be invented for an unplanned follow-up")
            # A held control from a previously verified display cannot open
            # a stale/missing plan when the next ordinary overview fails.
            b.act(f"window.prior={link};$('reminderPanel').open=false;editor.focus()")
            self.drop.set()
            self.poll()
            b.act("prior.click()")
            b.expect("!$('reminderPanel').open&&document.activeElement===editor&&"
                     "editor.value==='周末未发送的原稿'", "failed read still navigated the old link")
            self.drop.clear()
            target_rid = pairs[1]["reminder_id"]
            reply = Handler.reply
            def duplicate(handler, status, body, html=False):
                if handler.server is self.srv and handler.command == "GET" and handler.path == BASE:
                    twin = next(row for row in body["reminders"] if row["id"] == target_rid)
                    body = {**body, "reminders": [*body["reminders"], twin]}
                return reply(handler, status, body, html)
            with patch.object(Handler, "reply", duplicate):
                self.poll()
                b.expect(f"!{link}&&!!{by_id('followup',pairs[0]['id'])}.querySelector('[data-linked-reminder]:not([hidden])')",
                         "ambiguous target must have no jump; the independent verified sibling stays available")
            self.poll()
            b.act(f"{link}.click();editor.focus()")
            b.expect(f"active==={json.dumps(thread['id'])}&&document.activeElement===editor&&"
                     "editor.value==='周末未发送的原稿'", "return to the original unsent draft")
        self.assertEqual(posts, [])
        self.assertEqual(store.reminders(), before)
        self.assertTrue(all(row["state"] == "open" for row in store.followups()))
        self.assertEqual(self.api.request(BASE + "/threads/" + thread['id'])["messages"], [])


if __name__ == "__main__":
    private_display()
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(LinkedReminderVisit)).wasSuccessful())
