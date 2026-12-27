"""Same response-fault fixture on real private WebKit/SQLite, not Edge proof."""
import json
from threading import Event
from time import monotonic
from unittest import TestCase, TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser.reconciled_turn_fault_wire import reconciled_turn_fault
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as Harness
from server import Handler


class ReconciledWireWebKit(TestCase):
    setUp = Harness.setUp
    held = Harness.held

    def choose(self, key):
        self.b.act(f"document.querySelector('#threads [data-thread-id=\"{key}\"]').click()")
        self.b.expect(f"active==='{key}'&&document.activeElement.id==='prompt'","exact conversation did not open")

    def seed(self):
        a,b=[self.api.request(BASE+"/threads", {"title": "同名回执会话"})["id"] for _ in range(2)]
        self.b.act("window.testPoll()")
        self.b.expect("state.threads.length===2","real conversation list missing")
        self.choose(a)
        # The common test fixture, not the general harness, owns POST loss.
        self.release.set()
        return a,b

    def expect_under_five(self, expr, label):
        since=monotonic()
        self.b.expect(expr,label)
        self.assertLess(monotonic()-since,5,"existing first receipt gate exceeded")

    def test_explicit_read_recovers_real_written_turn_after_outage_mismatch_and_switch(self):
        a,b=self.seed()
        original, later = "原来的合成消息", "保留的新草稿"
        path=BASE+"/threads/"+a
        with reconciled_turn_fault(self.srv,a,explicit=True) as wire:
            self.b.act("$('prompt').value="+json.dumps(original)+";$('prompt').focus()")
            self.b.expect("document.activeElement.id==='prompt'","composer focus")
            ctrl_enter(self.b.view)
            self.expect_under_five("$('notice').textContent.includes('不要重复发送')&&!$('checkTurnReceipt').disabled&&"
                                   "!$('checkTurnReceiptRow').hidden&&$('prompt').value==="+json.dumps(original),
                                   "lost response failed honest unknown stage")
            self.b.act("$('checkTurnReceipt').click()")
            self.expect_under_five("$('notice').textContent.includes('还不能确认这条消息是否已保存')&&"
                                   "!$('checkTurnReceipt').disabled&&$('prompt').value==="+json.dumps(original),
                                   "wrong-operation receipt accepted or cleared draft")
            self.b.act("$('checkTurnReceipt').click()")
            self.held(wire.held)
            self.b.expect("$('checkTurnReceipt').getAttribute('aria-disabled')==='true'","original status read not disabled")
            self.choose(b)
            self.b.expect("$('checkTurnReceiptRow').hidden&&$('prompt').value===''", "other conversation inherited original draft")
            self.choose(a)
            # Original 3000ms switch-return budget, new explicit check while
            # third real GET response remains held at the same server.
            since=monotonic()
            self.b.expect("!$('checkTurnReceiptRow').hidden&&!$('checkTurnReceipt').disabled",
                          "return did not allow new read")
            self.assertLess(monotonic()-since,3)
            self.b.act("$('prompt').value="+json.dumps(later)+";$('checkTurnReceipt').click()")
            self.expect_under_five("$('notice').textContent==='已核对：这条消息已经保存，无需重发。'&&"
                                   "$('checkTurnReceiptRow').hidden&&$('prompt').value==="+json.dumps(later)+"&&"
                                   "document.querySelectorAll('#messages .human p').length===1&&"
                                   "document.querySelector('#messages .human p').textContent==="+json.dumps(original),
                                   "exact committed receipt failed to reconcile or consumed newer draft")
            self.assertEqual(len(wire.posts),1)
            op=wire.posts[0]["id"]
            self.assertEqual(wire.checks,[path+"/turns/"+op]*4)
            rows=self.api.request(path)["messages"]
            user,=[row for row in rows if row["role"]=="user"]
            self.assertEqual(user["text"],original)
            self.assertEqual(wire.receipts,[{"id":op,"message_id":user["id"]}])
            wire.release.set()

    def secondary(self, stale):
        a,_=self.seed()
        path=BASE+"/threads/"+a
        self.srv.assistant.store.append(a,"user","较早的原文")
        self.choose(a)
        self.b.expect("document.querySelector('#messages .human p')?.textContent==='较早的原文'","older message missing")
        old_history=self.api.request(path)
        hold,release=Event(),Event()
        old_reply=Handler.reply
        def hold_history(handler,status,body,html=False):
            if (handler.server is self.srv and handler.command=="GET" and handler.path==path
                    and "WebKit" in handler.headers.get("User-Agent","") and not hold.is_set()):
                hold.set()
                if not release.wait(12):
                    raise AssertionError("secondary history fixture never released")
                if stale:
                    body=old_history
            return old_reply(handler,status,body,html)
        with patch.object(Handler,"reply",hold_history), reconciled_turn_fault(self.srv,a) as wire:
            try:
                self.b.act("$('prompt').value='已保存但回执丢失';$('prompt').focus()")
                ctrl_enter(self.b.view)
                self.held(hold)
                self.expect_under_five("$('notice').textContent==='已核对：这条消息已经保存，无需重发。'&&"
                                       "!$('send').disabled&&$('prompt').value===''&&"
                                       "document.querySelectorAll('#messages .human p').length===2&&"
                                       "Array.from(document.querySelectorAll('#messages .human p')).at(-1).textContent==='已保存但回执丢失'",
                                       "saved first message hidden by held secondary history response")
                self.assertEqual(len(wire.posts),1)
                self.assertEqual(wire.checks,[path+"/turns/"+wire.posts[0]["id"]])
                rows=self.api.request(path)["messages"]
                users=[r for r in rows if r["role"]=="user"]
                self.assertEqual([r["text"] for r in users],["较早的原文","已保存但回执丢失"])
                self.assertEqual(wire.receipts,[{"id":wire.posts[0]["id"],"message_id":users[-1]["id"]}])
                release.set();self.b.spin(.3)
                self.b.expect("document.querySelectorAll('#messages .human p').length===2&&"
                              "Array.from(document.querySelectorAll('#messages .human p')).at(-1).textContent==='已保存但回执丢失'",
                              "stale secondary history restored an older display")
            finally:
                release.set()

    def test_real_commit_and_lagging_current_secondary_history(self):
        self.secondary(False)

    def test_real_commit_and_stale_secondary_history(self):
        self.secondary(True)


if __name__=="__main__":
    private_display()
    suite=TestSuite(ReconciledWireWebKit(n) for n in ReconciledWireWebKit.__dict__ if n.startswith("test_"))
    raise SystemExit(not TextTestRunner(verbosity=2).run(suite).wasSuccessful())
