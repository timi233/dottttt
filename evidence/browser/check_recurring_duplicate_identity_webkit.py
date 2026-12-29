"""Identify identical local recurring plans from visible cards and accessible controls."""
import json
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as Harness
from evidence.browser.check_recurring_readability_webkit import RecurringReadability as Layout


class RecurringDuplicateIdentity(TestCase):
    setUp = Harness.setUp
    resize = Layout.resize
    observe = Layout.observe_title

    def test_readable_target_survives_cancel_and_only_explicit_delete_changes_it(self):
        route = BASE + "/recurring"
        epoch = self.api.request(route)["epoch"]
        prefix = uuid4().hex[:30]
        first, second, unique = [prefix + x for x in ("a1", "a2", "a3")]
        # Same prefix, label, state and time; third has a different weekday.
        for ident, weekday in ((first, 1), (second, 1), (unique, 2)):
            row = self.api.request(route, {"op":"create", "epoch":epoch, "id":ident,
                "text":"整理本周记录","zone":"UTC+08:00","minute":"08:35","weekday":weekday})["rule"]
            self.api.request(route, {"op":"stop","epoch":epoch,"id":ident,"revision":row["revision"]})
        original = AssistantAPI.handle
        writes = []
        def observe(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST":
                writes.append((path,payload.copy()))
            return original(api, method, path, payload)
        with patch.object(AssistantAPI,"handle",observe):
            self.resize(320,780)
            self.b.act("window.draftOwner=active;$('prompt').value='仍在原会话，不发送';$('prompt').dispatchEvent(new Event('input'));$('recurringPanel').open=true")
            self.b.expect("document.querySelectorAll('#rcRules .rc-rule').length===3&&!$('rcCreate').disabled","rules not displayed")
            cards = self.observe("({texts:[...document.querySelectorAll('#rcRules .rc-rule')].map(li=>li.innerText)})")["texts"]
            by_id = lambda rid: [s for s in cards if rid in s]
            self.assertEqual([len(by_id(ident)) for ident in (first,second,unique)], [1,1,0],
                             "identical plans are not distinguishable by the full visible rule identity")
            # Never locate the target using internal data-* IDs: the person can only see
            # card text and control names. Rendered exact IDs must survive shared prefixes.
            self.b.act("window.targetRule=id=>[...document.querySelectorAll('#rcRules .rc-rule')].find(li=>li.innerText.includes(id));"
                       "window.ruleButton=(card,text)=>[...card.querySelectorAll('button')].find(b=>b.textContent===text)")
            for ident in (first, second):
                card = "window.targetRule("+json.dumps(ident)+")"
                seen=self.observe("(()=>{const c="+card+";return {names:[...c.querySelectorAll('button')].map(b=>b.getAttribute('aria-label')||b.textContent),width:c.clientWidth,scroll:c.scrollWidth}})()")
                self.assertTrue(all(ident in name for name in seen["names"]), seen["names"])
                self.assertLessEqual(seen["scroll"],seen["width"]+1)
            target = "window.targetRule("+json.dumps(second)+")"
            def click(label):
                self.b.act(f"window.ruleButton({target},{json.dumps(label)}).click()")
            click("删除规则")
            self.b.expect(f"window.ruleButton({target},'保留规则')===document.activeElement","safe keep not focused")
            self.assertIn(second, self.observe("({label:document.activeElement.getAttribute('aria-label')||''})")["label"])
            click("保留规则")
            self.b.expect(f"document.activeElement===window.ruleButton({target},'删除规则')","did not return to original delete control")
            self.assertEqual(writes,[])
            click("删除规则")
            self.b.expect(f"!!window.ruleButton({target},'确认删除此规则')","no distinct explicit confirmation")
            click("确认删除此规则")
            self.b.expect("document.querySelectorAll('#rcRules .rc-rule').length===2&&!$('rcCreate').disabled&&active===window.draftOwner&&$('prompt').value==='仍在原会话，不发送'","delete receipt or original draft lost")
            self.assertEqual([(path,body['op'],body['id']) for path,body in writes],[(route,"delete",second)])
            self.assertEqual({(r["id"],r["active"],r["revision"]) for r in self.api.request(route)["rules"]},
                             {(first,False,2),(unique,False,2)})


if __name__ == "__main__":
    private_display()
    main(verbosity=2,defaultTest="RecurringDuplicateIdentity")
