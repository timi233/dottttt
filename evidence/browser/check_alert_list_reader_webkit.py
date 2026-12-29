"""Read simultaneous long notices by keyboard without selecting any action."""
from ctypes import CDLL, c_int, c_void_p
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import check_followup_completion_plan_webkit as fixture
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.mobile.run_webkit_relay_draft import bind


class NoticeReader(unittest.TestCase):
    setUp = fixture.FollowupCompletionPlan.setUp
    poll = fixture.FollowupCompletionPlan.poll

    def test_read_without_activating_or_marking_either_twin(self):
        now = datetime.now(timezone.utc)
        due = (now + timedelta(days=2)).isoformat()
        text = "\n".join("合成通知第%02d行：核对明天的会议安排。" % i for i in range(38))
        for _ in range(2):
            self.api.request(BASE + "/reminders", {"text": text, "due_at": due})
        store = self.srv.assistant.store
        store.tick(now + timedelta(days=3))
        before = store.notification_snapshot()
        self.assertEqual(len(store.alerts()), 2)
        self.poll()
        gtk = CDLL("libgtk-3.so.0")
        win = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(win, 320, 640)
        self.b.act("$('alertPanel').open=true;$('prompt').value='未发送的草稿';"
                   "$('alertPanel').querySelector('summary').focus();$('alerts').scrollTop=0")
        self.b.expect("innerWidth===320 && $('alerts').children.length===2 && "
                      "$('alerts').scrollHeight > 3*$('alerts').clientHeight", "two tall rendered notices")
        wire = []
        real = AssistantAPI.handle

        def observe(service, method, path, payload=None):
            if service is self.srv.assistant:
                wire.append((method, path))
            return real(service, method, path, payload)

        with patch.object(AssistantAPI, "handle", observe):
            keypress(self.b, 0xff09)  # Tab from summary
            self.b.expect("document.activeElement===$('alerts') && $('alerts').scrollTop<2",
                          "first Tab skipped the notification text directly to an action")
            keypress(self.b, 0xff56)  # PageDown
            self.b.expect("document.activeElement===$('alerts') && $('alerts').scrollTop>50",
                          "could not read past the first lines with the keyboard")
            self.b.spin(.4)  # let GTK's scrolling settle before the independent overview poll
            self.b.act("window.readerTop=$('alerts').scrollTop;window.readerCard=$('alerts').firstElementChild")
            self.poll()
            self.b.expect("document.activeElement===$('alerts') && $('alerts').firstElementChild===readerCard && "
                          "Math.abs($('alerts').scrollTop-readerTop)<2","unchanged poll reset the reading position")
            keypress(self.b, 0xff57)  # End
            self.b.expect("$('alerts').scrollTop+$('alerts').clientHeight >= $('alerts').scrollHeight-2",
                          "cannot read the second notice's last lines")
            keypress(self.b, 0xff50)  # Home
            self.b.expect("$('alerts').scrollTop < 2", "cannot return to first notice")
            keypress(self.b, 0xff09)
            self.b.expect("document.activeElement===$('alerts').querySelector('button') && "
                          "$('prompt').value==='未发送的草稿'", "action order or chat draft changed")
            self.assertEqual(wire, [("GET", BASE)])
        self.assertEqual(store.notification_snapshot(), before)
        self.assertFalse(self.turns)


if __name__ == "__main__":
    unittest.main()
