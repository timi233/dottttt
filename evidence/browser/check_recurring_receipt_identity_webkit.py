"""The receipt for a changed recurring plan remains identifiable after its card moves or disappears."""
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler

ROUTE = BASE + "/recurring"


class RecurringReceipt(unittest.TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def twins(self):
        epoch = self.api.request(ROUTE)["epoch"]
        first, second = [uuid4().hex for _ in range(2)]
        for ident in (first, second):
            self.api.request(ROUTE, {"op":"create", "id":ident, "epoch":epoch, "text":"把第二天的接送时间发给家人",
                "minute":"18:25", "weekday":2, "zone":"UTC+08:00"})
        self.b.act("$('recurringPanel').open=true;$('prompt').value='周末的安排还没写完';"
                   "window.card=id=>[...$('rcRules').children].find(li=>li.innerText.includes(id));"
                   "window.pick=(card,text)=>[...card.querySelectorAll('button')].find(btn=>btn.textContent===text)")
        self.b.expect("!$('rcCreate').disabled && !!card("+json.dumps(second)+")", "both real active rules visible")
        return first, second

    def activate(self, expression):
        self.b.act(expression + ".focus()")
        self.b.expect("document.activeElement===" + expression, "explicit intended visible control focused")
        press_return(self.b.view)

    def receipt(self, action, ident):
        self.b.expect("!$('rcCreate').disabled && $('rcStatus').textContent.includes("+json.dumps(action)+")",
                      "service result received")
        self.b.expect("['把第二天的接送时间发给家人','每周三 18:25','UTC+08:00'].every(s=>$('rcStatus').innerText.includes(s))",
                      "receipt names neither the changed reminder nor its rule-local plan")
        self.b.expect("!$('rcReceiptDetails').hidden&&!$('rcReceiptDetails').open",
                      "receipt does not offer a compact exact reference")
        self.activate("$('rcReceiptDetails').querySelector('summary')")
        self.b.expect("$('rcReceiptDetails').open && $('rcReceiptId').innerText==="+json.dumps(ident),
                      "incorrect or missing full identity for identical plans")

    def test_stop_then_delete_returns_named_receipt_for_only_selected_twin(self):
        first, second = self.twins()
        card = "card("+json.dumps(second)+")"
        writes = []
        original = AssistantAPI.handle
        def observe(api, method, path, payload=None):
            if api is self.srv.assistant and method=="POST": writes.append((path, payload.copy()))
            return original(api, method, path, payload)
        with patch.object(AssistantAPI, "handle", observe):
            self.activate(f"pick({card},'停用')")
            self.receipt("已停用", second)
            self.activate(f"pick({card},'删除规则')")
            self.b.expect(f"!!pick({card},'确认删除此规则') && document.activeElement===pick({card},'保留规则')",
                          "delete review opened on passive keep choice")
            self.activate(f"pick({card},'确认删除此规则')")
            self.receipt("已删除", second)
            self.activate("$('rcRefresh')")
            self.b.expect("!$('rcCreate').disabled && $('rcStatus').textContent.includes('共 1 条') && "
                          "$('rcReceiptDetails').hidden && !$('rcReceiptDetails').open && !$('rcReceiptId').textContent && "
                          "$('prompt').value==='周末的安排还没写完'", "refresh leaves a stale or mismatched receipt or changes draft")
        self.assertEqual([(path,p["op"],p["id"]) for path,p in writes],
                         [(ROUTE,"stop",second),(ROUTE,"delete",second)])
        rows = self.api.request(ROUTE)["rules"]
        self.assertEqual([(r["id"],r["active"],r["revision"]) for r in rows],[(first, True, 1)])
        self.assertFalse(self.turns)

    def test_lost_stop_only_names_a_rule_after_read_only_matching_receipt(self):
        first, second = self.twins()
        reply = Handler.reply
        writes = []
        def lose(handler, status, body, html=False):
            if handler.server is self.srv and handler.path==ROUTE and handler.command=="POST":
                writes.append(body["rule"]["id"])
                return reply(handler,503,{"error":"合成回执丢失"},html)
            return reply(handler,status,body,html)
        with patch.object(Handler,"reply",lose):
            self.activate("pick(card("+json.dumps(second)+"),'停用')")
            self.b.expect("!$('rcRefresh').disabled && $('rcStatus').innerText.includes('未确认操作结果')",
                          "lost response shown as success")
            self.b.expect("!$('rcReceiptDetails') || $('rcReceiptDetails').hidden", "unknown result has a success receipt")
            self.activate("$('rcRefresh')")
            self.receipt("已核对原规则", second)
        self.assertEqual(writes,[second])
        self.assertEqual({r["id"]:(r["active"],r["revision"]) for r in self.api.request(ROUTE)["rules"]},
                         {first:(True,1),second:(False,2)})
        self.assertFalse(self.turns)


if __name__ == "__main__":
    private_display()
    unittest.main(verbosity=2)
