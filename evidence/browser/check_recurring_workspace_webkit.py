"""Ordinary browser recurring reminders: explicit writes and read-only reconciliation."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError

from assistant_desktop import BASE
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Harness
from server import Handler


class RecurringWorkspaceWebKit(TestCase):
    setUp = _Harness.setUp
    held = _Harness.held

    @contextmanager
    def traffic(self, *, drop=None):
        old = Handler.reply
        writes, reads = [], []
        def filter_reply(handler, status, body, html=False):
            if handler.server is self.srv and handler.path==BASE+"/recurring":
                if handler.command=="POST":
                    writes.append(status)
                    if drop and len(writes)==drop and status==200:
                        return old(handler, 503, {"error":"synthetic dropped recurring receipt"})
                elif handler.command=="GET":
                    reads.append(status)
            return old(handler, status, body, html)
        with patch.object(Handler, "reply", filter_reply):
            self.b.act("$('recurringPanel').open=true")
            self.b.expect("!$('rcCreate').disabled&&$('rcRules').textContent.includes('还没有')",
                          "opening the real workspace did not read empty rules")
            yield writes, reads

    def fill(self, *, week=""):
        fields=dict(rcText="合成周期工作", rcZone="UTC", rcTime="00:00", rcRepeat=week)
        self.b.act(";".join(f"$('{k}').value={json.dumps(v)}" for k,v in fields.items()))
        self.b.act("$('rcCreate').click()")

    def test_create_stop_start_notifications_in_ordinary_workspace(self):
        store=self.srv.assistant.store
        with self.traffic() as (posts, gets):
            self.assertEqual((posts, gets), ([], [200]))
            self.fill()
            self.b.expect("$('rcStatus').textContent.includes('保存并启用')&&$('rcRules').textContent.includes('每天 00:00 · UTC')&&"
                          "!!document.querySelector('#rcRules button[aria-label^=停用]:not(:disabled)')", "rule creation not acknowledged")
            (rule,)=self.api.request(BASE+'/recurring')["rules"]
            self.assertTrue(rule["active"])
            self.assertEqual((rule["text"],rule["weekday"],rule["zone"],rule["minute"]),("合成周期工作",None,"UTC","00:00"))
            self.b.act("$('rcRules').querySelector('button').click()")
            self.b.expect("!!document.querySelector('#rcRules button[aria-label^=启用]:not(:disabled)')", "stop failed")
            tomorrow=datetime.now(timezone.utc)+timedelta(days=1)
            self.assertEqual(store.tick(tomorrow), [])
            self.b.act("$('rcRules').querySelector('button').click()")
            self.b.expect("!!document.querySelector('#rcRules button[aria-label^=停用]:not(:disabled)')", "explicit restart failed")
            alerts=store.tick(tomorrow)
            self.assertEqual(len(alerts), 1)
            self.assertEqual(store.tick(tomorrow), [])
            self.b.act("window.testPoll()")
            self.b.expect("$('alerts').textContent.includes('合成周期工作')", "real ordinary notification missing")
            self.assertEqual(posts,[200,200,200])

    def test_lost_create_reload_only_reads_exact_weekly_rule(self):
        with self.traffic(drop=1) as (posts, _):
            self.fill(week="0")
            self.b.expect("$('rcStatus').textContent.includes('未确认')&&$('rcCreate').disabled", "no uncertain-write protection")
            self.b.expect("!sessionStorage.getItem('dottttt.recurring-review.v1').includes('合成周期工作')", "raw content persisted")
            self.b.act("window.__oldRecurringPage=true")
            self.b.expect("window.__oldRecurringPage", "original page marker")
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            self.b.expect("!window.__oldRecurringPage&&!!$('rcRefresh')&&state.ready", "page failed to reload")
            self.b.act("$('recurringPanel').open=true")
            self.b.expect("$('rcStatus').textContent.includes('已核对原规则')&&$('rcRules').textContent.includes('每周一')&&"
                          "!$('rcCreate').disabled", "read-only reconciliation did not settle")
            rules=self.api.request(BASE+'/recurring')["rules"]
            self.assertEqual([(r["weekday"], r["active"]) for r in rules],[(0,True)])
            self.assertEqual(posts,[200])

    def test_invalid_timezone_rejection_preserves_form_and_can_refresh(self):
        with self.traffic() as (posts, _):
            self.b.act("$('rcText').value='合成时区';$('rcTime').value='09:00';$('rcZone').value='Invalid/Nowhere';$('rcCreate').click()")
            self.b.expect("$('rcStatus').textContent.includes('未执行')&&$('rcForget').hidden&&$('rcText').value==='合成时区'",
                          "definite invalid-zone response treated as success or left uncertain")
            self.b.act("$('rcRefresh').click()")
            self.b.expect("!$('rcCreate').disabled&&$('rcRules').textContent.includes('还没有')", "rejected form not recoverable")
            self.assertEqual(posts,[400])

    def test_explicit_fixed_offset_after_unavailable_region(self):
        with self.traffic() as (posts, _), patch("assistant_store.ZoneInfo", side_effect=ZoneInfoNotFoundError("fixture")):
            self.b.expect("$('rcZone').getAttribute('aria-describedby')==='rcZoneHelp'&&"
                          "$('rcZoneHelp').textContent.includes('不随夏令时变化')", "no fixed-offset explanation")
            self.b.act("$('rcText').value='晨间阅读';$('rcTime').value='08:30';"
                       "$('rcZone').value='Asia/Shanghai';$('rcCreate').click()")
            self.b.expect("$('rcStatus').textContent.includes('UTC+08:00')&&$('rcZone').value==='Asia/Shanghai'",
                          "unavailable region was changed or usable alternatives hidden")
            self.assertEqual(self.api.request(BASE+'/recurring')["rules"], [])
            self.b.act("$('rcRefresh').click()")
            self.b.expect("!$('rcCreate').disabled&&$('rcText').value==='晨间阅读'", "draft not preserved")
            self.assertEqual(posts,[400])
            self.b.act("$('rcZone').value='UTC+05:45';$('rcCreate').click()")
            self.b.expect("$('rcRules').textContent.includes('每天 08:30 · UTC+05:45')", "explicit rule not shown")
            rule,=self.api.request(BASE+'/recurring')["rules"]
            self.assertEqual((rule["zone"],rule["text"],rule["active"]),("UTC+05:45","晨间阅读",True))
            self.assertEqual(posts,[400,200])

    def test_delete_only_stopped_rule_after_second_confirmation(self):
        with self.traffic() as (posts, _):
            self.fill()
            self.b.expect("!!document.querySelector('#rcRules button[aria-label^=停用]:not(:disabled)')", "active rule not available")
            self.b.expect("!$('rcRules').textContent.includes('删除规则')", "active rule offered deletion")
            self.b.act("$('rcRules').querySelector('button').click()")
            self.b.expect("$('rcRules').textContent.includes('删除规则')&&!$('rcRefresh').disabled", "stopped rule not deletable")
            self.b.act("$('rcRules').querySelector('button.danger').click()")
            self.b.expect("document.activeElement.hasAttribute('data-rc-cancel')", "destructive confirmation lacks safe focus")
            self.b.act("$('rcRules').querySelector('[data-rc-cancel]').click()")
            self.b.expect("!$('rcRules').textContent.includes('确认删除此规则')", "cancel did not close decision")
            self.assertEqual(posts, [200,200], "opening confirmation or keeping rule sent a POST")
            self.b.act("$('rcRules').querySelector('button.danger').click()")
            self.b.expect("$('rcRules').textContent.includes('确认删除此规则')", "second review absent")
            self.b.act("$('rcRules').querySelector('button.danger').click()")
            self.b.expect("$('rcStatus').textContent.includes('已删除')&&$('rcRules').textContent.includes('还没有')",
                          "deletion receipt did not remove exact row")
            self.assertEqual(self.api.request(BASE+'/recurring')["rules"],[])
            self.assertEqual(posts,[200,200,200])
