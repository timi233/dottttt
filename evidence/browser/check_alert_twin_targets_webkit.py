"""Fired same-text, same-time notifications identify the original plan before acting."""
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import check_followup_completion_plan_webkit as fixture


class TwinAlertTargets(unittest.TestCase):
    setUp = fixture.FollowupCompletionPlan.setUp
    poll = fixture.FollowupCompletionPlan.poll

    def exercise(self, kind):
        now = datetime.now(timezone.utc)
        clock = now + timedelta(days=2)
        store = self.srv.assistant.store
        def add(when):
            data = {"text": "带文件去会场", "due_at": when.isoformat()}
            if kind == "followup":
                data["next_step"] = "交给前台"
            return self.api.request(BASE + "/" + kind + "s", data)
        first, different = add(clock), add(clock + timedelta(minutes=1))
        store.tick(clock + timedelta(days=1))
        self.poll()
        b = self.b
        b.act("window.card=id=>$('alerts').children[state.alerts.findIndex(r=>r.reminder_id===id)];"
              f"window.one={json.dumps(first.get('reminder_id', first['id']))};"
              f"window.other={json.dumps(different.get('reminder_id', different['id']))};"
              "$('alertPanel').open=true;$('prompt').value='未发的行程';"
              "window.control=card(one).querySelector('button');control.focus()")
        b.expect("document.activeElement===control&&!card(one).querySelector('.notice-record-identity')",
                 "no extraneous identity on a unique item")
        twin = add(clock)
        store.tick(clock + timedelta(days=1))
        before = store.notification_snapshot()
        writes = []
        handle = AssistantAPI.handle
        def observe(api, method, path, payload=None):
            if method != "GET":
                writes.append((method, path))
            return handle(api, method, path, payload)
        with patch.object(AssistantAPI, "handle", observe):
            self.poll()
            b.act(f"window.two={json.dumps(twin.get('reminder_id', twin['id']))};"
                  f"window.ids={json.dumps([first['id'], twin['id']])}")
            b.expect("[one,two].every((key,i)=>card(key).innerText.includes(ids[i])&&"
                     "[...card(key).querySelectorAll('button')].every(b=>"
                     "b.getAttribute('aria-label')?.includes(ids[i])))",
                     "two matching notices hide their original record IDs before choosing which to open or mark read")
            b.expect("document.activeElement===control&&!card(other).querySelector('.notice-record-identity')&&"
                     "$('prompt').value==='未发的行程'","relabeling moved focus or changed a distinct notice")
            self.assertEqual(store.notification_snapshot(), before)
            alert = next(r for r in before['alerts'] if r['reminder_id'] == twin.get('reminder_id', twin['id']))
            store.dismiss(alert['id'])  # Simulate dismissal on a separate session.
            self.poll()
            b.expect("document.activeElement===control&&!card(one).querySelector('.notice-record-identity')&&"
                     "!control.hasAttribute('aria-label')","stale identity after sibling removed")
        self.assertFalse(writes)
        self.assertFalse(self.turns)

    def test_standalone_plans(self):
        self.exercise("reminder")

    def test_linked_followups(self):
        self.exercise("followup")


if __name__ == "__main__":
    unittest.main()
