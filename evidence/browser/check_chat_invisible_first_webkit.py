"""Format-only first drafts must not create blank-looking conversations."""
import json
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler


class ChatInvisibleFirst(DashboardPollWebKit):
    def exercise(self, offline):
        b = self.b
        marks = "\u200b\u200d \u2060\ufe0f"
        valid = "👩\u200d🔬 在济南，س\u200cلام ✈\ufe0f"
        posts = []
        old = Handler.do_POST

        def observe(handler):
            if handler.server is self.srv:
                posts.append(handler.path)
            return old(handler)

        def fill(value):
            b.act(f"{{const p=$('prompt');p.value={json.dumps(value)};"
                  "p.dispatchEvent(new Event('input',{bubbles:true}));p.focus()}")
            b.expect("$('prompt').value===" + json.dumps(value), "exact draft set")

        def send():
            if offline:
                b.expect("!$('firstOfflineSend').hidden&&!$('firstOfflineSend').disabled", "offline control available")
                b.act("$('firstOfflineSend').click()")
            else:
                ctrl_enter(b.view)

        self.release.set()
        with patch.object(Handler, 'do_POST', observe):
            fill(marks)
            send()
            b.expect("$('notice').textContent.includes('可见')||!!active", "blank attempt resolved")
            self.assertEqual(posts, [], "blank draft wrote to the service")
            self.assertEqual(self.api.request(BASE)["threads"], [])
            b.expect("!active&&document.activeElement===$('prompt')&&$('prompt').value===" +
                     json.dumps(marks), "exact draft and correction focus retained")
            fill(valid)
            self.assertEqual(posts, [], "editing alone must not submit")
            send()
            b.expect("!!active&&!sending&&$('prompt').value===''&&"
                     "document.querySelector('#messages .human p')?.textContent===" +
                     json.dumps(valid), "mixed-script first message saved literally")
            (row,) = self.api.request(BASE)["threads"]
            real = self.api.request(BASE + "/threads/" + row["id"])["messages"]
            self.assertEqual([m["text"] for m in real if m["role"]=="user"], [valid])
            path = BASE + "/threads/" + row["id"]
            self.assertEqual(posts, [BASE + "/first-offline-turn"] if offline else
                             [BASE + "/threads", path + "/proposals", path + "/turns"])

    def test_ordinary(self):
        self.exercise(False)

    def test_offline(self):
        self.exercise(True)


if __name__ == '__main__':
    private_display()
    suite = unittest.TestSuite(ChatInvisibleFirst(t) for t in ("test_ordinary", "test_offline"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
