"""Collapsed ordinary follow-up count across a lost completion and list outages."""
import json
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_followup_completion_pending_webkit import PendingCompletion
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class FollowupCountRecovery(PendingCompletion):
    def count_is(self, text):
        self.b.expect(f"document.querySelector('#followupCount').textContent==={json.dumps(text)}",
                      f"wrong collapsed follow-up count: expected {text}")

    def test_committed_lost_completion_and_dashboard_outage_never_claim_a_current_count(self):
        first, second = self.setup_cards()
        complete = self.button("followup", first["id"], "标为完成")
        verify = self.button("followup", first["id"], "核对完成状态")
        self.count_is("(2 待跟进)")
        with self.observed(first) as (_, __, finished, posts, reads):
            self.b.act(f"{complete}.click();$('followupPanel').open=false")
            self.held(finished)
            self.b.expect(f"!!{verify}", "committed completion receipt was dropped")
            self.assertEqual([r["id"] for r in self.srv.assistant.store.followups() if r["state"]=="open"], [second["id"]])
            self.count_is("(数量待核对)")
            self.poll()  # A passive DONE is not a replacement for its exact receipt.
            self.count_is("(数量待核对)")
            self.b.act(f"$('followupPanel').open=true;{verify}.click()")
            self.b.expect("$('notice').textContent.includes('已核对：跟进已完成')", "explicit read did not settle")
            self.count_is("(1 待跟进)")
            self.drop.set()
            self.poll()
            self.count_is("(数量待核对)")
            self.drop.clear()
            self.poll()
            self.count_is("(1 待跟进)")
            self.assertEqual(posts, [first["id"]])
            self.assertEqual(len(reads), 4)

    def test_incomplete_or_duplicate_overview_is_not_zero_or_a_second_new_item(self):
        self.setup_cards()
        self.count_is("(2 待跟进)")
        self.b.act("$('followText').value='未提交的事项';$('followText').focus()")
        original = Handler.reply
        for fault in ("missing", "duplicate"):
            def reply(handler, status, body, html=False):
                if handler.server is self.srv and handler.command == "GET" and handler.path == BASE:
                    body = dict(body)
                    if fault == "missing":
                        del body["followups"]
                    else:
                        body["followups"] = body["followups"] + body["followups"][:1]
                return original(handler, status, body, html)
            with patch.object(Handler, "reply", reply):
                self.poll()
                self.count_is("(数量待核对)")
                if fault == "missing":
                    self.b.expect("$('followups').textContent.includes('暂未核对到完整的跟进列表。')",
                                  "incomplete wire overview presented as an empty account")
            self.poll()
            self.count_is("(2 待跟进)")
        self.b.expect("$('followText').value==='未提交的事项'&&document.activeElement===$('followText')",
                      "read-only recovery touched the unsaved editor")


if __name__ == "__main__":
    private_display()
    suite = TestSuite(FollowupCountRecovery(n) for n in FollowupCountRecovery.__dict__ if n.startswith("test_"))
    raise SystemExit(not TextTestRunner(verbosity=2).run(suite).wasSuccessful())
