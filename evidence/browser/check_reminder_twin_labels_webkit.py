"""Identical one-off plans remain distinguishable on the ordinary narrow Web list."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Fixture


class ReminderTwinLabels(unittest.TestCase):
    setUp = _Fixture.setUp

    def test_visible_ids_and_keyboard_labels_for_same_time_without_mutation(self):
        b, store = self.b, self.srv.assistant.store
        due = "2098-05-20T02:43:00+00:00"
        title = "把资料带去会场"
        first = store.schedule(title, due)
        separate = store.schedule(title, "2098-05-20T02:44:00+00:00")
        ids = [first["id"], separate["id"]]
        posts = []
        handle = AssistantAPI.handle

        def watch(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST":
                posts.append(path)
            return handle(api, method, path, payload)

        def poll():
            b.act("window.readDone=false;testPoll().then(()=>window.readDone=true)")
            b.expect("window.readDone", "ordinary reminder overview read")

        with patch.object(AssistantAPI, "handle", watch):
            poll()
            b.act(f"window.ids={json.dumps(ids)};window.cardAt=id=>"
                  "document.getElementById('reminder-record-'+id);"
                  "$('reminderPanel').open=true;document.documentElement.style.fontSize='140%';"
                  "$('remText').value='未保存的提醒草稿';"
                  "window.firstAction=cardAt(ids[0]).querySelector('button');firstAction.focus()")
            b.expect("innerWidth<=400&&document.activeElement===firstAction&&"
                     "!cardAt(ids[0]).innerText.includes(ids[0])", "original unique plan")
            twin = store.schedule(title, due)
            b.act(f"window.twinId={json.dumps(twin['id'])}")
            before = store.reminders()
            poll()
            b.expect("cardAt(twinId)&&cardAt(ids[0]).innerText!==cardAt(twinId).innerText",
                     "two separately saved plans have indistinguishable visible exact-time cards")
            b.expect("[ids[0],twinId].every(id=>{const c=cardAt(id),b=c.querySelector('button');"
                     "return c.innerText.includes(id)&&b.getAttribute('aria-label')?.includes(id)&&"
                     "c.scrollWidth<=c.clientWidth+1})&&!cardAt(ids[1]).innerText.includes(ids[1])",
                     "exact IDs must label just the colliding rows, including their keyboard controls")
            b.expect("document.activeElement===firstAction&&firstAction.isConnected&&"
                     "$('remText').value==='未保存的提醒草稿'", "refresh must preserve focus and draft")
            b.act("cardAt(twinId).querySelector('button').focus()")
            poll()
            b.expect("document.activeElement===cardAt(twinId).querySelector('button')&&"
                     "$('remText').value==='未保存的提醒草稿'", "reading a twin must not move to its sibling")
            self.assertEqual(store.reminders(), before)
        self.assertEqual(posts, [])


if __name__ == "__main__":
    private_display()
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(ReminderTwinLabels)).wasSuccessful())
