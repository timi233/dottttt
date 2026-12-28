"""Integration witness (not run in R104): two independent reminder panels.

A lost *committed* activation must not leave a current "won't trigger" claim
in the collapsed recurring aggregate while its exact card is uncertain.
Ordinary one-off cancellation in that same page must remain independent.
All setup and clicks affect disposable loopback synthetic records only.
"""
from datetime import datetime, timezone
import json
import unittest
from threading import Event
from unittest.mock import patch

from assistant_api import AssistantAPI as Service
from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler

RULE = BASE + "/recurring"
ONCE = BASE + "/reminders"
IDENT = "c" * 32
FIRST_DUE = "2098-04-20T08:30:00.000000+00:00"
SECOND_DUE = "2099-04-20T08:30:00.000000+00:00"


class CombinedReminderIndependence(unittest.TestCase):
    setUp = fixture.DashboardPollWebKit.setUp
    held = fixture.DashboardPollWebKit.held

    def test_lost_activation_then_explicit_one_off_cancel_then_rule_read(self):
        epoch = self.api.request(RULE)["epoch"]
        # Avoid an occurrence anywhere near the actual fixture lifespan.
        weekday = (datetime.now(timezone.utc).weekday() + 2) % 7
        created = self.api.request(RULE, dict(op="create", id=IDENT, epoch=epoch,
            text="合成同名计划", zone="UTC", minute="08:30", weekday=weekday))["rule"]
        self.api.request(RULE, dict(op="stop", id=IDENT, epoch=epoch, revision=created["revision"]))
        first, second = [self.api.request(ONCE, {"text": "合成同名计划", "due_at": due})
                         for due in (FIRST_DUE, SECOND_DUE)]
        main_epoch = self.api.request(BASE)["memory_create_epoch"]
        self.b.act("window.testPoll().then(()=>window.combinedInitial=true)")
        self.b.expect("window.combinedInitial&&$('rcOverview').textContent.includes('1 条未启用')&&"
                      "$('reminderCount').textContent.includes('2 待触发')",
                      "two genuine pending one-offs and one genuine inert recurring plan")
        self.b.act("$('recurringPanel').open=true;$('reminderPanel').open=true")
        card = f"document.querySelector('[data-rc-id={json.dumps(IDENT)}]')?.closest('li')"
        self.b.expect(f"{card}?.textContent.includes('未启用时不会触发')&&!$('rcCreate').disabled&&"
                      "$('reminderOverview').textContent.includes('待触发 2 条')",
                      "both actual rule and one-off panels are open and ready")
        writes, recurring_reads = [], []
        real = Service.handle
        def trace(api, method, route, payload=None):
            if api is self.srv.assistant:
                if method == "POST" and route in (RULE, ONCE):
                    writes.append((route, payload.copy()))
                elif method == "GET" and route == RULE:
                    recurring_reads.append(route)
            return real(api, method, route, payload)
        reply = Handler.reply
        def drop(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST" and handler.path == RULE:
                assert status == 200 and body["rule"]["id"] == IDENT and body["rule"]["active"] is True
                return reply(handler, 503, {"error": "合成真实提交后丢失启用回执"}, html)
            return reply(handler, status, body, html)
        with patch.object(Service, "handle", trace), patch.object(Handler, "reply", drop):
            self.b.act(f"{card}.querySelector('[data-rc-id]').click()")
            self.b.expect("$('rcStatus').textContent.includes('未确认操作结果')&&!$('rcRefresh').disabled&&"
                          f"{card}.querySelector('.rc-badge').textContent.includes('待核对')&&"
                          f"!{card}.querySelector('.rc-badge').classList.contains('active')",
                          "exact lost-activation rule card must remain uncertain")
            actual, = real(self.srv.assistant, "GET", RULE)["rules"]
            self.assertEqual((actual["id"], actual["active"], actual["revision"]), (IDENT, True, 3))
            self.assertEqual(writes, [(RULE, dict(op="start", id=IDENT, epoch=epoch, revision=2))])
            # Capture the visible contradiction before another ordinary poll
            # or the independent one-off mutation can hide it. Clearly
            # qualified historical status or unknown is acceptable, but the
            # old unqualified "will not trigger" is not.
            self.b.act("(()=>{const text=$('rcOverview').textContent;"
                       "window.combinedAggregateTruthful=!text.includes('1 条未启用')||"
                       "text.includes('待核对')||text.includes('上次');window.combinedAggregateCaptured=true})()")
            self.b.expect("window.combinedAggregateCaptured&&$('reminderCount').textContent.includes('2 待触发')",
                          "the unchanged one-off summary must stay independently available")
            button = (f"[...document.querySelector('[data-reminder-id={json.dumps(second['id'])}]')"
                      ".querySelectorAll('button')].find(b=>b.textContent==='撤回提醒')")
            self.b.act(f"window.confirm=()=>true;{button}.click()")
            self.b.expect("$('notice').textContent.includes('提醒已撤回')&&"
                          "$('reminderCount').textContent.includes('1 待触发')&&"
                          f"$('reminderOverview').textContent.includes(localPlanClock({json.dumps(FIRST_DUE)}))",
                          "separate exact one-off receipt refreshed only its correct next state")
            self.b.expect(f"{card}.querySelector('.rc-badge').textContent.includes('待核对')&&"
                          "$('rcRefresh').textContent.includes('只读核对')",
                          "ordinary one-off result/overview must not settle the original rule pointer")
            self.b.expect("$('rcOverview').textContent.includes('待核对')",
                          "ordinary overview while the recurring write is unresolved must not claim a current count")
            self.b.act("$('rcRefresh').click()")
            self.b.expect("$('rcStatus').textContent.includes('已核对原规则')&&"
                          f"{card}.querySelector('.rc-badge').classList.contains('active')&&"
                          "$('reminderCount').textContent.includes('1 待触发')&&"
                          "!$('rcOverview').textContent.includes('1 条未启用')",
                          "exact read-only rule reconciliation leaves independent one-off intact")
            self.assertEqual(writes, [
                (RULE, dict(op="start", id=IDENT, epoch=epoch, revision=2)),
                (ONCE, dict(id=second["id"], cancel=True, epoch=main_epoch))])
            self.assertEqual(recurring_reads, [RULE])
            self.b.expect("$('rcOverview').textContent.includes('待核对')",
                          "exact rule receipt alone must not manufacture the aggregate")
            self.b.act("window.testPoll().then(()=>window.combinedFresh=true)")
            self.b.expect("window.combinedFresh&&$('rcOverview').textContent===''&&"
                          "$('reminderCount').textContent.includes('1 待触发')",
                          "fresh existing dashboard read restores zero inactive and the unchanged one-off count")
            self.assertEqual(len(writes), 2)
            self.assertEqual(recurring_reads, [RULE])
            # All other assertions run before this particular red so we
            # distinguish a stale aggregate from a broader cross-action fault.
            self.b.expect("window.combinedAggregateTruthful===true",
                          "committed activation still had an unqualified inactive/won't-trigger aggregate beside uncertain card")
        rows = self.api.request(BASE)["reminders"]
        self.assertEqual([(r["id"], r["due_at"], r["state"]) for r in rows],
                         [(first["id"], FIRST_DUE, "scheduled"), (second["id"], SECOND_DUE, "cancelled")])
        self.assertEqual(self.srv.assistant.store.alerts(), [])


    def test_old_real_dashboard_read_cannot_revive_aggregate_after_exact_rule_read(self):
        epoch = self.api.request(RULE)["epoch"]
        weekday = (datetime.now(timezone.utc).weekday() + 2) % 7
        self.api.request(RULE, dict(op="create", id=IDENT, epoch=epoch,
            text="合成时序规则", zone="UTC", minute="08:30", weekday=weekday))
        self.api.request(RULE, dict(op="stop", id=IDENT, epoch=epoch, revision=1))
        row = self.api.request(ONCE, {"text": "合成独立提醒", "due_at": FIRST_DUE})
        self.b.act("window.testPoll().then(()=>window.revisionInitial=true)")
        self.b.expect("window.revisionInitial&&$('rcOverview').textContent.includes('1 条未启用')&&"
                      "$('reminderCount').textContent.includes('1 待触发')",
                      "initial genuine inactive and unrelated pending reminder")
        self.b.act("$('recurringPanel').open=true")
        card = f"document.querySelector('[data-rc-id={json.dumps(IDENT)}]')?.closest('li')"
        self.b.expect(f"{card}?.textContent.includes('未启用时不会触发')&&!$('rcCreate').disabled",
                      "exact dormant rule loaded")
        arrive, release = Event(), Event()
        stale, writes = [], []
        reply = Handler.reply
        real = Service.handle
        def trace(api, method, route, payload=None):
            if api is self.srv.assistant and method == "POST":
                writes.append((route, payload.copy()))
            return real(api, method, route, payload)
        def hold(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.command == "GET" and handler.path == BASE and not arrive.is_set():
                    # The genuine earlier SQLite read has already completed.
                    stale.append(body["recurring_status"])
                    arrive.set()
                    if not release.wait(15):
                        raise AssertionError("held earlier aggregate reply not released")
                elif handler.command == "POST" and handler.path == RULE:
                    assert status == 200 and body["rule"]["active"] is True
                    return reply(handler, 503, {"error": "合成真实提交后丢失启用回执"}, html)
            return reply(handler, status, body, html)
        with patch.object(Service, "handle", trace), patch.object(Handler, "reply", hold):
            try:
                self.b.act("window.testPoll().then(()=>window.revisionOldDone=true)")
                self.held(arrive)
                self.assertEqual(stale, [{"active": 0, "inactive": 1}])
                self.b.act(f"{card}.querySelector('[data-rc-id]').click()")
                self.b.expect("$('rcStatus').textContent.includes('未确认操作结果')&&!$('rcRefresh').disabled",
                              "actual lost activation before earlier aggregate response")
                self.b.act("$('rcRefresh').click()")
                self.b.expect("$('rcStatus').textContent.includes('已核对原规则')&&"
                              f"{card}.querySelector('.rc-badge').classList.contains('active')&&"
                              "$('rcOverview').textContent.includes('待核对')",
                              "actual exact rule receipt must wait for current full overview")
                current, = real(self.srv.assistant, "GET", RULE)["rules"]
                self.assertEqual((current["id"], current["revision"], current["active"]), (IDENT, 3, True))
            finally:
                release.set()
            self.b.expect("window.revisionOldDone&&$('rcOverview').textContent.includes('待核对')&&"
                          "$('reminderCount').textContent.includes('1 待触发')",
                          "earlier complete dashboard response revived a stale inactive aggregate")
            self.b.act("window.testPoll().then(()=>window.revisionFresh=true)")
            self.b.expect("window.revisionFresh&&$('rcOverview').textContent===''&&"
                          "$('reminderCount').textContent.includes('1 待触发')",
                          "fresh current complete response did not release display uncertainty")
            self.assertEqual(writes, [(RULE, dict(op="start", id=IDENT, epoch=epoch, revision=2))])
        current, = self.api.request(BASE)["reminders"]
        self.assertEqual((current["id"], current["state"], current["due_at"]), (row["id"], "scheduled", FIRST_DUE))
        self.assertEqual(self.srv.assistant.store.alerts(), [])


if __name__ == "__main__":
    private_display()
    unittest.main(verbosity=2)
