"""A cancelled deletion cannot turn the next actual Enter into enabling a rule."""
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI as Service
from assistant_desktop import BASE
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture


class RecurringKeepFocus(unittest.TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def prepare(self):
        endpoint = BASE + "/recurring"
        epoch = self.api.request(endpoint)["epoch"]
        ids = [uuid4().hex for _ in range(2)]
        for ident in ids:
            row = self.api.request(endpoint, {"op":"create","epoch":epoch,"id":ident,"text":"同名合成提醒",
                "zone":"UTC+08:00","minute":"08:35","weekday":1})["rule"]
            self.api.request(endpoint, {"op":"stop","epoch":epoch,"id":ident,"revision":row["revision"]})
        self.b.act("$('recurringPanel').open=true")
        self.b.expect("$('rcRules').querySelectorAll('[data-rc-id]').length===2&&!$('rcCreate').disabled",
                      "both genuine stopped rules must be present")
        return endpoint, ids

    @staticmethod
    def button(ident, label):
        selector = f'#rcRules [data-rc-id="{ident}"]'
        return (f"[...(document.querySelector({json.dumps(selector)})?.closest('li')?.querySelectorAll('button')??[])]"
                f".find(b=>b.textContent==={json.dumps(label)})")

    def review(self, ident):
        remove = self.button(ident,"删除规则")
        self.b.act(f"{remove}.focus()")
        self.b.expect(f"document.activeElement==={remove}","original delete target focused")
        press_return(self.b.view)
        keep = self.button(ident,"保留规则")
        self.b.expect(f"document.activeElement==={keep}","safe cancel initially focused")

    def test_keep_then_enter_never_arms_or_deletes_either_rule(self):
        endpoint, (target, sibling) = self.prepare()
        writes = []
        original = Service.handle
        def record(api, method, path, payload=None):
            if api is self.srv.assistant and method=="POST" and path==endpoint:
                writes.append(payload.copy())
            return original(api,method,path,payload)
        with patch.object(Service,"handle",record):
            self.review(target)
            press_return(self.b.view)
            self.b.expect(f"!{self.button(target,'保留规则')}","keeping rule closes the review")
            press_return(self.b.view)
            self.b.expect(f"!!{self.button(target,'保留规则')}||"
                          f"!!{self.button(target,'停用')}&&!$('rcCreate').disabled",
                          "subsequent actual Enter delivered and settled")
            rows = self.api.request(endpoint)["rules"]
            self.assertEqual((writes, {r['id']:(r['active'],r['revision']) for r in rows}),
                             ([], {target:(False,2),sibling:(False,2)}),
                             "keep transferred Enter to start/changed a saved rule")
            # Escape the second review by its visible Keep button. The user can
            # still deliberately focus Enable to activate *only* the intended rule.
            self.b.act(f"{self.button(target,'保留规则')}.click()")
            self.b.act(f"{self.button(sibling,'启用')}.focus()")
            self.b.expect(f"document.activeElement==={self.button(sibling,'启用')}","sibling toggle explicitly focused")
            press_return(self.b.view)
            self.b.expect(f"!!{self.button(sibling,'停用')}&&!$('rcCreate').disabled","deliberate fresh activation")
            rows = self.api.request(endpoint)["rules"]
            self.assertEqual([(p["op"],p["id"]) for p in writes],[("start",sibling)])
            self.assertEqual({r["id"]:(r["active"],r["revision"]) for r in rows},
                             {target:(False,2),sibling:(True,3)})

    def test_original_delete_button_cannot_confirm_its_own_review(self):
        endpoint, (target, sibling) = self.prepare()
        self.b.act(f"window.beforeReview={self.button(target,'删除规则')}")
        self.review(target)
        self.b.act("window.beforeReview.click();window.clickedOldRemove=true")
        confirm = self.button(target, "确认删除此规则")
        self.b.expect(f"window.clickedOldRemove&&(!!{confirm}||$('rcStatus').textContent.includes('已删除'))"
                      "&&!$('rcCreate').disabled","old delete activation settled")
        self.assertEqual({r["id"] for r in self.api.request(endpoint)["rules"]},{target,sibling},
                         "retired first-stage button committed an unconfirmed deletion")
        self.b.act(f"{confirm}.focus()")
        self.b.expect(f"document.activeElement==={confirm}","distinct visible explicit confirmation focused")
        press_return(self.b.view)
        self.b.expect("$('rcStatus').textContent.includes('已删除')&&!$('rcCreate').disabled",
                      "fresh intentional delete acknowledged")
        self.assertEqual([(r["id"],r["active"]) for r in self.api.request(endpoint)["rules"]],[(sibling,False)])

    def test_detached_keep_from_other_rule_cannot_cancel_current_review(self):
        endpoint, (first, second) = self.prepare()
        self.review(first)
        self.b.act(f"window.oldKeep={self.button(first,'保留规则')};{self.button(second,'删除规则')}.click()")
        keep = self.button(second,'保留规则')
        self.b.expect(f"document.activeElement==={keep}&&!window.oldKeep.isConnected","second exact confirmation active")
        self.b.act("window.oldKeep.click();window.fixtureStaleSettled=true")
        self.b.expect(f"window.fixtureStaleSettled&&!!{keep}&&document.activeElement==={keep}",
                      "detached old Keep must not close or move the current review")
        self.assertEqual({r["id"]:(r["active"],r["revision"]) for r in self.api.request(endpoint)["rules"]},
                         {first:(False,2),second:(False,2)})


if __name__=="__main__":
    private_display()
    unittest.main(verbosity=2)
