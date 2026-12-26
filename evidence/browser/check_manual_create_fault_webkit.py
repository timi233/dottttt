"""Isolated WebKit witness for the same post-commit fault as the installed Edge suite."""
from time import monotonic
from unittest import TestSuite, TextTestRunner

from assistant_desktop import BASE
from evidence.browser.manual_create_fault import hold_create_reply
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit


class ManualCreateFault(DashboardPollWebKit):
    def check(self, outcome, *, hold_past_gate=False):
        first, source = [self.api.request(BASE + "/threads", {"title": name})["id"]
                         for name in ("Synthetic scoped A", "Synthetic scoped B")]
        self.b.act("window.testPoll()")
        source_button = f"document.querySelector('#threads [data-thread-id=\"{source}\"]')"
        self.b.expect(source_button, "exact source row did not load")
        self.b.act(source_button + ".click()")
        self.b.expect("document.querySelector('#chatTitle').textContent==='Synthetic scoped B' && "
                      "!document.querySelector('#messages').textContent.includes('读取历史记录')", "source not ready")
        self.b.act("const p=document.querySelector('#prompt');p.value='Unsent in B';"
                   "p.dispatchEvent(new Event('input',{bubbles:true}));"
                   "document.querySelector('#title').value='Synthetic scoped A'")
        source_ok = ("document.querySelector('#chatTitle').textContent==='Synthetic scoped B' && "
                     "document.querySelector('#prompt').value==='Unsent in B' && "
                     "document.querySelector('#title').value==='Synthetic scoped A'")
        pending = (source_ok + " && document.querySelector('#newForm button').disabled && "
                   "document.querySelector('#newForm button').textContent==='正在新建…' && "
                   "document.querySelector('#notice').textContent.includes('收到确认后会切换')")
        unknown = "document.querySelector('#notice').textContent.includes('不要重复创建')"
        with hold_create_reply(self.srv, "Synthetic scoped A", first, outcome) as (release, phases):
            start = monotonic()
            self.b.act("document.querySelector('#newForm button').click()")
            self.b.expect(pending, "unanswered create did not retain the original editor")
            if hold_past_gate:
                # A late real response still fails the original acceptance;
                # no synthetic failure may be inferred while the socket waits.
                while monotonic() - start < 5.05:
                    self.b.spin(.025)
                self.assertEqual(phases, ["committed"])
                self.b.expect(pending + " && !(" + unknown + ")", "unreleased fault became an early failure")
            release.set()
            self.b.expect(unknown, "actual response fault was not reported")
            elapsed = monotonic() - start
            if not hold_past_gate:
                self.assertLessEqual(elapsed, 5)
            self.assertEqual(phases, ["committed", outcome])
            self.b.expect(source_ok + " && !document.querySelector('#newForm button').disabled && "
                          "[...document.querySelectorAll('#threads button')].filter(e=>"
                          "e.textContent==='Synthetic scoped A').length===2",
                          "same-title reconciliation changed the draft, selection or number of rows")
        rows = self.api.request(BASE)["threads"]
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual(self.api.request(BASE + "/threads/" + row["id"])["messages"], [])
        print(f"MANUAL_CREATE outcome={outcome} true_commits=1 rows=3 saved_messages=0 "
              f"same_source_draft=1 notice_elapsed_s={elapsed:.3f} deliberate_late={int(hold_past_gate)}",
              flush=True)

    def test_unavailable(self):
        self.check("unavailable")

    def test_malformed(self):
        self.check("malformed")

    def test_disconnect(self):
        self.check("disconnect")

    def test_old_row(self):
        self.check("old_row")

    def test_undelivered_fault_remains_pending_beyond_five_seconds(self):
        self.check("unavailable", hold_past_gate=True)


if __name__ == "__main__":
    private_display()
    suite = TestSuite(ManualCreateFault(name) for name in (
        "test_unavailable", "test_malformed", "test_disconnect", "test_old_row",
        "test_undelivered_fault_remains_pending_beyond_five_seconds"))
    raise SystemExit(not TextTestRunner(verbosity=2).run(suite).wasSuccessful())
