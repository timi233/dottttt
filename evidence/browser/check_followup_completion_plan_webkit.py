"""Real WebKitGTK: a pending/uncertain completion must not rearm its old plan.

The actual ordinary service commits before a synthetic held/lost HTTP response;
same-caption sibling and standalone plans stay independently actionable.
"""
from datetime import datetime, timedelta, timezone
import json
import socket
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from server import Handler

FOLLOWUPS, REMINDERS = BASE+"/followups", BASE+"/reminders"


class FollowupCompletionPlan(fixture.DashboardPollWebKit):
    def button(self, area, ident, label):
        card = self.card(area, ident)
        return (f"[...({card}?.querySelectorAll('button')??[])]"
                f".find(b=>b.textContent==={json.dumps(label)})")

    @staticmethod
    def card(area, ident):
        return f"document.querySelector('#{area}s li[data-{area}-id={json.dumps(ident)}]')"

    def poll(self):
        self.b.act("window.followPollDone=false;Promise.resolve(window.testPoll()).then(()=>window.followPollDone=true)")
        self.b.expect("window.followPollDone===true","ordinary overview did not finish")

    def check_flow(self, mode):
        due = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        target,sibling = [self.api.request(FOLLOWUPS, {"text":"同名合成跟进","next_step":"检查记录","due_at":due})
                          for _ in range(2)]
        original_plan = target["reminder_id"]
        sibling_plan = sibling["reminder_id"]
        independent = self.api.request(REMINDERS,{"text":"跟进：同名合成跟进 · 检查记录","due_at":due})
        self.poll()
        self.b.act("document.querySelector('#followupPanel').open=true;"
                   "document.querySelector('#reminderPanel').open=true;"
                   "window.fixtureConfirms=[];window.confirm=label=>{window.fixtureConfirms.push(label);return true}")
        old_cancel = self.button("reminder",original_plan,"撤回提醒")
        complete = self.button("followup",target["id"],"标为完成")
        other_cancel = self.button("reminder",sibling_plan,"撤回提醒")
        independent_cancel = self.button("reminder",independent["id"],"撤回提醒")
        plan = self.card("reminder",original_plan)
        followup_card=self.card("followup",target["id"])
        sibling_card=self.card("followup",sibling["id"])
        self.b.expect(f"{followup_card}?.textContent.includes('关联提醒：待触发')&&"
                      f"{sibling_card}?.textContent.includes('关联提醒：待触发')", "current exact pair observation")
        self.b.expect(f"!!{complete}&&!!{old_cancel}&&!!{other_cancel}&&!!{independent_cancel}",
                      "all separate genuine open plans initially actionable")
        entered,release,second=Event(),Event(),Event()
        mutations=[]
        original=Handler.reply
        def intercept(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST":
                if handler.path==FOLLOWUPS and "completed_at" in body:
                    mutations.append(("complete",body))
                    entered.set()
                    if not release.wait(12):
                        raise AssertionError("fixture never released actual completion")
                    if mode != "ack":
                        handler.connection.shutdown(socket.SHUT_RDWR)
                        handler.close_connection=True
                        return
                elif handler.path==REMINDERS:
                    mutations.append(("cancel",body))
                    second.set()
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",intercept):
            try:
                self.drop.set() # No successful overview may hide a stale actionable plan.
                self.b.act(f"window.originalCancel={old_cancel};{complete}.click()")
                self.held(entered)
                committed=self.srv.assistant.store.followup_receipt(target["id"])
                self.assertEqual((committed["followup"]["state"],committed["reminder"]["state"]),("done","cancelled"))
                if mode == "pending":
                    self.b.expect(f"{followup_card}?.textContent.includes('关联提醒：状态待核对')&&"
                                  f"{sibling_card}?.textContent.includes('关联提醒：待触发')",
                                  "in-flight completion must not claim its plan will still trigger")
                    self.b.expect(f"{plan}?.textContent.includes('跟进完成处理中')&&!{old_cancel}&&"
                                  f"!!{other_cancel}&&!!{independent_cancel}",
                                  "in-flight completion still offered cancellation against the linked old plan")
                    self.b.act("window.originalCancel.click()")
                    self.b.expect("window.fixtureConfirms.length===1",
                                  "captured pre-completion button could submit during the pending request")
                    self.assertFalse(second.is_set())
                release.set()
                if mode=="ack":
                    self.b.expect("document.querySelector('#notice').textContent.includes('跟进已完成。')",
                                  "actual confirmation not shown")
                    phrase="跟进已完成"
                else:
                    self.b.expect("document.querySelector('#notice').textContent.includes('跟进完成未确认')",
                                  "lost exact receipt not flagged")
                    phrase="跟进完成未确认"
                # Exercise the actual pre-refresh captured button even if the
                # current UI removes it. A stale callback cannot reissue a POST.
                self.b.act("window.originalCancel.click()")
                self.b.spin(.2)
                self.b.expect("window.fixtureConfirms.length===1",
                              "stale linked cancellation illegally asked for a second confirmation")
                self.assertFalse(second.is_set())
                self.b.expect(f"{plan}?.textContent.includes({json.dumps(phrase)})&&!{old_cancel}&&"
                              f"!!{other_cancel}&&!!{independent_cancel}",
                              "confirmed/unknown follow-up incorrectly leaves a linked cancel control")
                if mode != "ack":
                    # A failed explicit read must not reopen either mutation.
                    check=self.button("followup",target["id"],"核对完成状态")
                    self.b.act(f"window.failedCheckSettled=false;checkFollowupCompletion(state.followups.find(r=>r.id==={json.dumps(target['id'])})).then(()=>window.failedCheckSettled=true)")
                    self.b.expect("window.failedCheckSettled===true","failed readback did not return")
                    self.b.expect(f"!!{check}&&!{old_cancel}&&{plan}?.textContent.includes('跟进完成未确认')",
                                  "unavailable current read unlocked stale actions")
                self.drop.clear()
                if mode=="ack":
                    self.poll()
                else:
                    check=self.button("followup",target["id"],"核对完成状态")
                    self.b.act(f"{check}.click()")
                self.b.expect(f"{plan}?.textContent.includes('已取消')&&!{old_cancel}",
                              "read-only reconciliation did not show the authoritative cancellation")
                self.b.expect(f"{followup_card}?.textContent.includes('关联提醒：已撤回')&&"
                              f"{sibling_card}?.textContent.includes('关联提醒：待触发')",
                              "exact current terminal plan observation after receipt reconciliation")
                self.assertEqual(len(mutations),1)
                # A separate same-name plan may still be cancelled when, and
                # only when, the owner explicitly clicks and confirms it.
                self.b.act(f"{independent_cancel}.click()")
                self.held(second)
                self.b.expect(f"{self.card('reminder',independent['id'])}?.textContent.includes('已取消')",
                              "unrelated standalone cancellation did not work")
            finally:
                release.set();self.drop.clear()
        self.assertEqual([verb for verb,_ in mutations],["complete","cancel"])
        self.assertEqual(mutations[0][1]["id"],target["id"])
        self.assertEqual(mutations[1][1]["id"],independent["id"])
        saved=self.api.request(BASE)
        self.assertEqual({r["id"]:r["state"] for r in saved["followups"]},{target["id"]:"done",sibling["id"]:"open"})
        self.assertEqual({r["id"]:r["state"] for r in saved["reminders"]},
                         {original_plan:"cancelled",sibling_plan:"scheduled",independent["id"]:"cancelled"})
        self.assertEqual(saved["alerts"],[])
        with self.srv.assistant.store._tx():
            self.assertEqual(self.srv.assistant.store._db.execute("SELECT count(*) FROM assistant_reminder_cancellations").fetchone()[0],2)
            self.assertEqual(self.srv.assistant.store._db.execute("SELECT count(*) FROM assistant_messages").fetchone()[0],0)

    def test_pending_completion_hides_only_its_exact_link(self):
        self.check_flow("pending")

    def test_lost_completion_withholds_stale_cancellation_until_current_read(self):
        self.check_flow("lost")

    def test_confirmed_completion_removes_stale_cancellation_callback(self):
        self.check_flow("ack")


if __name__=="__main__":
    private_display()
    names=("test_pending_completion_hides_only_its_exact_link",
           "test_lost_completion_withholds_stale_cancellation_until_current_read",
           "test_confirmed_completion_removes_stale_cancellation_callback")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(FollowupCompletionPlan(n) for n in names)).wasSuccessful())
