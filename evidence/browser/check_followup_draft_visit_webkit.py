"""Review follow-ups without entering their form or losing the current chat draft."""
from ctypes import CDLL, c_int, c_void_p
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Fixture
from evidence.mobile.run_webkit_relay_draft import bind


class FollowupDraftVisit(unittest.TestCase):
    setUp = _Fixture.setUp

    def test_review_same_title_steps_then_return_to_current_draft(self):
        b, store = self.b, self.srv.assistant.store
        thread = store.new_thread("本周合成计划")
        steps = ["核对 甲\n乙", "核对\n甲 乙"]
        rows = [store.new_followup("安排核对", s) for s in steps]
        original = store.followups()
        b.act("window.loaded=false;window.testPoll().then(()=>window.loaded=true)")
        b.expect("window.loaded===true", "read ordinary overview")
        b.act(f"document.querySelector('[data-thread-id=\"{thread['id']}\"]').click()")
        b.expect(f"active==={json.dumps(thread['id'])}&&!threadBusy", "existing conversation opened")
        b.act("$('prompt').value='周五核对，两行草稿\\n还没发送';$('prompt').dispatchEvent(new Event('input'));"
              "$('followupPanel').querySelector('summary').click()")
        win = bind(CDLL("libgtk-3.so.0"), "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
        resize = bind(CDLL("libgtk-3.so.0"), "gtk_window_resize", None, c_void_p, c_int, c_int)
        wire = []
        real = AssistantAPI.handle

        def record(api, method, path, payload=None):
            if api is self.srv.assistant:
                wire.append((method, path))
            return real(api, method, path, payload)

        with patch.object(AssistantAPI, "handle", record):
            for width in (320, 390):
                resize(win, width, 640)
                b.expect(f"innerWidth==={width}", "requested narrow viewport")
                for row, step in zip(rows, steps):
                    label = f"document.querySelector('[data-followup-id=\"{row['id']}\"] > small')"
                    expected = json.dumps("下一步：" + step)
                    # innerText models how the DOM lays out user-authored explicit breaks,
                    # unlike textContent which does not account for whitespace collapse.
                    b.expect(f"{label}?.innerText==={expected}",
                             "next-step line breaks were lost between identically titled tasks")
                b.expect("!!$('followupPanel').querySelector('button[aria-controls=followups]')&&"
                         "!!$('followupPanel').querySelector('button[aria-controls=prompt]')",
                         "no in-panel visit and return controls")
                b.act("$('followupPanel').querySelector('button[aria-controls=followups]').click()")
                b.expect("document.activeElement===$('followups')&&"
                         "$('followups').getBoundingClientRect().top<innerHeight&&"
                         "document.documentElement.scrollWidth<=innerWidth+1",
                         "jump did not reach the passive list at this width")
                b.act("$('followupPanel').querySelector('button[aria-controls=prompt]').click()")
                b.expect(f"active==={json.dumps(thread['id'])}&&document.activeElement===$('prompt')&&"
                         "$('prompt').value==='周五核对，两行草稿\\n还没发送'&&"
                         "$('prompt').getBoundingClientRect().top<innerHeight",
                         "return did not focus the original untouched chat input")
        self.assertEqual(wire, [])
        self.assertEqual(store.followups(), original)
        self.assertFalse(self.turns)


if __name__ == "__main__":
    private_display()
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(FollowupDraftVisit)).wasSuccessful())
