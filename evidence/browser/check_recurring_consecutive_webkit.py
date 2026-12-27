"""Real isolated WebKit/HTTP/SQLite: consecutive reviews and exact receipt recovery."""
from contextlib import contextmanager
import json
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as harness
from server import Handler

FIRST="每周五15:30提醒我核对清单"
SECOND="每天08:15提醒我阅读"
ENGLISH="Please remind me every Monday at 7 AM to read a chapter."


class ConsecutiveRecurring(unittest.TestCase):
    setUp=harness.DashboardPollWebKit.setUp

    def thread(self):
        tid=self.srv.assistant.store.new_thread("合成周期提醒")["id"]
        self.b.act("window.testPoll()")
        self.b.expect("state.threads.length===1","actual thread listed")
        self.b.act(f"document.querySelector('#threads [data-thread-id=\"{tid}\"]').click();"
                   "$('proposalOffset').value='+08:00';$('applyOffset').click()")
        self.b.expect(f"active==='{tid}'&&!sending","exact selected conversation")
        return tid

    @contextmanager
    def traffic(self,*,drop=False):
        original=Handler.reply
        writes,proposals=[],[]
        def inspect(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST":
                if handler.path==BASE+"/recurring":
                    writes.append(status)
                    if drop and len(writes)==1 and status==200:
                        return original(handler,503,{"error":"synthetic lost post-commit receipt"})
                elif handler.path.endswith('/proposals'):
                    proposals.append(status)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",inspect):
            yield writes,proposals

    def preview(self,raw):
        self.b.act(f"$('prompt').value={json.dumps(raw)};$('prompt').dispatchEvent(new Event('input',{{bubbles:true}}));$('send').click()")
        self.b.expect("!sending&&!$('recurringPrefill').hidden&&!$('recurringPrefill').disabled&&"
                      "$('proposalNotice').textContent.includes('未安排')","real read-only conversational preview")

    def prefill(self,raw,task,minute,day):
        self.preview(raw)
        self.b.act("$('recurringPrefill').click()")
        self.b.expect("$('recurringPanel').open&&!$('rcCreate').disabled&&$('rcText').value==="+json.dumps(task)+
                      "&&$('rcTime').value==="+json.dumps(minute)+"&&$('rcRepeat').value==="+json.dumps(day)+
                      "&&$('rcZone').value==='UTC+08:00'&&$('proposalNotice').textContent.includes('尚未启用')",
                      "current verified preview must fill the usable empty form")

    def exact_rules(self,expected):
        rows=self.api.request(BASE+"/recurring")["rules"]
        self.assertEqual(sorted((r["text"],r["minute"],r["weekday"] if r["weekday"] is not None else -1,r["zone"],r["active"])
                                for r in rows),sorted(expected))

    def test_consecutive_prefill_after_verified_save(self):
        tid=self.thread()
        with self.traffic() as (writes,proposals):
            self.prefill(FIRST,"核对清单","15:30","4")
            self.assertEqual((writes,proposals),([],[200]))
            self.b.act("$('rcCreate').click()")
            self.b.expect("$('rcStatus').textContent.includes('规则已保存并启用')&&!$('rcCreate').disabled","first receipt settled")
            self.exact_rules([("核对清单","15:30",4,"UTC+08:00",True)])
            # Previously the saved rule left its minute, weekday, and edited
            # zone, so this exact explicit tap was refused as an old draft.
            self.prefill(SECOND,"阅读","08:15","")
            self.assertEqual((writes,proposals),([200],[200,200]))
            self.exact_rules([("核对清单","15:30",4,"UTC+08:00",True)])
            self.b.act("$('rcCreate').click()")
            self.b.expect("$('rcRules').textContent.includes('每天 08:15')&&!$('rcCreate').disabled","new explicit save")
            self.exact_rules([("核对清单","15:30",4,"UTC+08:00",True),("阅读","08:15",-1,"UTC+08:00",True)])
            self.assertEqual((writes,proposals),([200,200],[200,200]))
            self.assertEqual(self.srv.assistant.store.history(tid),[])
            self.assertEqual(self.turns,[])

    def test_lost_receipt_reconciles_once_then_english_prefill(self):
        tid=self.thread()
        with self.traffic(drop=True) as (writes,proposals):
            self.prefill(FIRST,"核对清单","15:30","4")
            self.b.act("$('rcCreate').click()")
            self.b.expect("$('rcStatus').textContent.includes('未确认')&&$('rcCreate').disabled&&$('rcText').value==='核对清单'",
                          "uncertain create retains unsent form and prevents resend")
            self.exact_rules([("核对清单","15:30",4,"UTC+08:00",True)])
            self.b.act("$('rcRefresh').click()")
            self.b.expect("$('rcStatus').textContent.includes('已核对原规则')&&!$('rcCreate').disabled","only exact read-only reconciliation")
            self.prefill(ENGLISH,"read a chapter","07:00","0")
            self.assertEqual((writes,proposals),([200],[200,200]))
            self.exact_rules([("核对清单","15:30",4,"UTC+08:00",True)])
            self.assertEqual(self.srv.assistant.store.history(tid),[])
            self.assertEqual(self.turns,[])

    def test_same_looking_edited_form_not_cleared_by_old_receipt(self):
        self.thread()
        with self.traffic(drop=True) as (writes,proposals):
            self.prefill(FIRST,"核对清单","15:30","4")
            self.b.act("$('rcCreate').click()")
            self.b.expect("$('rcStatus').textContent.includes('未确认')&&$('rcCreate').disabled","lost receipt held")
            # A user's later edit-and-return is not the old form generation.
            self.b.act("$('rcText').value='我的新草稿';$('rcText').dispatchEvent(new Event('input',{bubbles:true}));"
                       "$('rcText').value='核对清单';$('rcText').dispatchEvent(new Event('input',{bubbles:true}))")
            self.b.act("$('rcRefresh').click()")
            self.b.expect("$('rcStatus').textContent.includes('已核对原规则')&&!$('rcCreate').disabled&&"
                          "$('rcText').value==='核对清单'&&$('rcTime').value==='15:30'&&$('rcRepeat').value==='4'&&$('rcZone').value==='UTC+08:00'",
                          "late receipt must not erase a newer user form, even if restored")
            self.assertEqual((writes,proposals),([200],[200]))
            self.exact_rules([("核对清单","15:30",4,"UTC+08:00",True)])

if __name__=="__main__":
    from evidence.browser.measure_offline_first_turn_webkit import private_display
    private_display()
    unittest.main(verbosity=2)
