"""Actual recurring card of a committed-stop unknown receipt must be uncertain."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI as Service
from assistant_desktop import AssistantAPI
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_native_recurring_status_uncertain import ROUTE,RULE_IDS,TARGET,SIBLING,INACTIVE,prepare_rules


class RecurringStatusUncertain(unittest.TestCase):
    setUp=fixture.DashboardPollWebKit.setUp

    def test_committed_stop_lost_receipt_only_target_uncertain_then_exact_read(self):
        baseline=prepare_rules(self.api,AssistantAPI.request)
        writes=[];reads=[]
        original=Service.handle
        def trace(app,method,path,payload=None):
            if app is self.srv.assistant and path==ROUTE:
                if method=="POST":writes.append(payload.copy())
                if method=="GET":reads.append(path)
            return original(app,method,path,payload)
        reply=Handler.reply
        def drop(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ROUTE:
                assert status==200 and body["rule"]["id"]==TARGET and body["rule"]["active"] is False
                return reply(handler,503,{"error":"合成真实提交后丢失回执"},html)
            return reply(handler,status,body,html)
        def card(ident):return f"document.querySelector('[data-rc-id={json.dumps(ident)}]')?.closest('li')"
        with patch.object(Service,"handle",trace),patch.object(Handler,"reply",drop):
            self.b.act("$('recurringPanel').open=true")
            self.b.expect("$('rcRules').querySelectorAll('[data-rc-id]').length===12&&!$('rcCreate').disabled","actual twelve rules loaded")
            self.b.expect(f"{card(TARGET)}.querySelector('.rc-badge').textContent.includes('已启用')&&"
                          f"{card(INACTIVE)}.textContent.includes('未启用时不会触发')","active/inactive actual state")
            self.b.act(f"{card(TARGET)}.scrollIntoView();{card(TARGET)}.querySelector('[data-rc-id]').click()")
            self.b.expect("$('rcStatus').textContent.includes('未确认操作结果')&&!$('rcRefresh').disabled","lost real stop result")
            # Independent server read only verifies the test's actual commit.
            current=original(self.srv.assistant,"GET",ROUTE)
            self.assertFalse(next(r for r in current["rules"] if r["id"]==TARGET)["active"])
            self.assertEqual(len(writes),1)
            self.b.expect(f"{card(TARGET)}.querySelector('.rc-badge').textContent.includes('待核对')&&"
                          f"!{card(TARGET)}.querySelector('.rc-badge').classList.contains('active')",
                          "committed stop with lost reply still asserts enabled active badge")
            self.b.expect(f"{card(TARGET)}.textContent.includes('下次实际触发时刻未核对')&&"
                          f"{card(SIBLING)}.querySelector('.rc-badge').textContent.includes('已启用')&&"
                          f"{card(INACTIVE)}.textContent.includes('未启用时不会触发')",
                          "same-caption sibling or pending exact status inaccurate")
            self.b.expect(f"{card(TARGET)}.scrollWidth<={card(TARGET)}.clientWidth+1&&"
                          f"{card(TARGET)}.querySelector('[data-rc-id]').disabled",
                          "narrow status overflow or mutation enabled during receipt check")
            self.b.act(f"{card(TARGET)}.querySelector('[data-rc-id]').click()")
            self.b.expect("$('rcRefresh').textContent.includes('只读核对')","reconciliation action lost")
            self.assertEqual(len(writes),1)
            self.assertEqual(len(reads),1)
            self.b.act("$('rcRefresh').click()")
            self.b.expect(f"$('rcStatus').textContent.includes('已核对原规则')&&"
                          f"{card(TARGET)}.textContent.includes('未启用时不会触发')&&"
                          f"!{card(TARGET)}.textContent.includes('下次实际触发时刻未核对')",
                          "exact current inactive receipt not visible")
            self.assertEqual(len(writes),1);self.assertEqual(len(reads),2)
        final=self.api.request(ROUTE)["rules"]
        self.assertEqual([r for r in final if r["id"]!=TARGET],[r for r in baseline["rules"] if r["id"]!=TARGET])
        self.assertEqual(next(r["revision"] for r in final if r["id"]==TARGET),2)
        self.assertEqual(self.srv.assistant.store.reminders(),[])
        self.assertEqual(self.srv.assistant.store.alerts(),[])


if __name__=="__main__":
    private_display();unittest.main(verbosity=2)
