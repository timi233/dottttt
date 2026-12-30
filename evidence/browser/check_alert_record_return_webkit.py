"""Return to the exact unread notification, not its same-caption sibling."""
from ctypes import CDLL, c_int, c_void_p
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import check_followup_completion_plan_webkit as fixture
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.mobile.run_webkit_relay_draft import bind


class NoticeRecordReturn(unittest.TestCase):
    setUp = fixture.FollowupCompletionPlan.setUp
    poll = fixture.FollowupCompletionPlan.poll

    def exercise(self, kind):
        now = datetime.now(timezone.utc)
        due = (now + timedelta(days=1)).isoformat()
        store = self.srv.assistant.store
        payload = {"text":"明日会议", "due_at":due}
        if kind == "followup":
            payload["next_step"] = "核对行程"
        first, second = [self.api.request(BASE + "/" + kind + "s", payload) for _ in range(2)]
        store.tick(now + timedelta(days=2))
        before = store.notification_snapshot()
        self.assertEqual(len(before["alerts"]), 2)
        plan_id = second.get("reminder_id", second["id"])
        source = next(row for row in before["alerts"] if row["reminder_id"] == plan_id)
        self.poll()
        width = 320 if kind == "reminder" else 1160
        gtk = CDLL("libgtk-3.so.0")
        win = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(win, width, 680)
        self.b.expect(f"innerWidth==={width}", "requested responsive viewport")
        label = "查看提醒计划" if kind == "reminder" else "查看跟进"
        target = f"document.querySelector('#{kind}s li[data-{kind}-id={json.dumps(second['id'])}]')"
        self.b.act(f"window.destination={target};"
                   "$('alertPanel').open=true;$('prompt').value='尚未发送的行程';"
                   f"window.origin=[...$('alerts').children[state.alerts.findIndex(r=>r.id==={json.dumps(source['id'])})]"
                   f".querySelectorAll('button')].find(b=>b.textContent==={json.dumps(label)});origin.focus()")
        self.b.expect("document.activeElement===origin && destination!==null", "origin and target")
        wire = []
        real = AssistantAPI.handle
        def observe(service, method, path, payload=None):
            if service is self.srv.assistant:
                wire.append((method, path))
            return real(service, method, path, payload)
        with patch.object(AssistantAPI, "handle", observe):
            keypress(self.b, 0xff0d)
            self.b.expect("document.activeElement===destination", "verified source record opened")
            keypress(self.b, 0xff09)
            self.b.expect("document.activeElement.textContent==='返回原通知' && "
                          "destination.contains(document.activeElement)", "cannot return from record to the exact originating notice by keyboard")
            keypress(self.b, 0xff0d)
            self.b.expect("document.activeElement===origin && $('prompt').value==='尚未发送的行程' && "
                          "!destination.querySelector('[data-alert-return]')", "return selected a sibling, changed draft or left stale action")
            self.assertEqual(wire, [("GET", BASE)])
        self.assertEqual(store.notification_snapshot(), before)
        self.assertFalse(self.turns)
        # A source disappearing in another session must invalidate, never retarget.
        keypress(self.b, 0xff0d)
        self.b.expect("document.activeElement===destination && !!destination.querySelector('[data-alert-return]')", "second visit")
        self.b.act("window.stale=destination.querySelector('[data-alert-return]')")
        store.dismiss(source["id"])
        self.poll()
        self.b.expect("!stale.isConnected && !origin.isConnected && $('alerts').children.length===1", "stale return action survived removal")
        with patch.object(AssistantAPI, "handle", observe):
            reads = len(wire)
            self.b.act("$('prompt').focus();stale.click()")
            self.b.expect("document.activeElement===$('prompt') && $('prompt').value==='尚未发送的行程'", "stale action moved focus")
            self.assertEqual(len(wire), reads)
        self.assertEqual([r["reminder_id"] for r in store.alerts()], [first.get("reminder_id", first["id"])])

    def test_followup_twins(self):
        self.exercise("followup")

    def test_reminder_twins(self):
        self.exercise("reminder")

if __name__ == "__main__":
    unittest.main()
