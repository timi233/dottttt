"""Correct a follow-up in the editor without creating a stray plan or retrying."""
import unittest
from unittest.mock import patch
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from server import Handler


class FollowupFormError(unittest.TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def test_fix_the_three_fields_then_record_without_a_reminder(self):
        b = self.b
        b.act("""$('followupPanel').open=true;
            window.submitFollow=$('followupForm').querySelector('button[type=submit]');
            window.fill=(id,value)=>{const f=$(id);f.value=value;
              f.dispatchEvent(new Event('input',{bubbles:true}));};
            window.inView=node=>{const r=node.getBoundingClientRect();
              return !node.hidden&&r.bottom>0&&r.top<innerHeight;};
            fill('followText','   ');fill('followStep','   ');fill('followTime','2001-06-04T09:15');
            submitFollow.scrollIntoView({block:'center'});submitFollow.focus();""")
        b.expect("innerWidth<=400&&inView(submitFollow)&&!inView($('notice'))&&$('followupForm').checkValidity()",
                 "narrow editor visible; native non-empty checks pass")
        posts=[]
        old=Handler.reply
        def observe(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST":
                posts.append((handler.path,status))
            return old(handler,status,body,html)
        with patch.object(Handler,"reply",observe):
            for field,word,replacement in (('followText','事项','合成事项'),('followStep','下一步','核对样稿'),
                                           ('followTime','未来','')):
                b.act("submitFollow.focus();submitFollow.click()")
                b.expect(f"document.activeElement===$('{field}')&&$('{field}').getAttribute('aria-invalid')==='true'&&"
                         f"[...$('followupForm').querySelectorAll('[role=status]')].some(n=>"
                         f"inView(n)&&n.textContent.includes('{word}')&&$('{field}').getAttribute('aria-describedby').split(' ').includes(n.id))",
                         f"no visible correction at rejected field {field}")
                self.assertEqual(posts,[])
                self.assertEqual(self.srv.assistant.store.followups(),[])
                self.assertEqual(self.srv.assistant.store.reminders(),[])
                if field=='followTime':
                    # Emptying just the serialized value is not enough on
                    # segmented WebKit date widgets. This click is always local.
                    b.act("fill('followTime','')")
                    b.act("$('followNoTime').focus();$('followNoTime').click()")
                else:
                    b.act(f"fill('{field}','{replacement}')")
                b.expect("!$('followupForm').querySelector('[aria-invalid=true]')&&"
                         "![...$('followupForm').querySelectorAll('[role=status]')].some(n=>inView(n)&&n.textContent.trim())",
                         "stale field error after correction")
            b.expect("$('followText').value==='合成事项'&&$('followStep').value==='核对样稿'&&$('followTime').value===''",
                     "correcting one field disturbed another")
            self.assertEqual(posts,[])
            b.act("submitFollow.focus();submitFollow.click()")
            b.expect("$('followups').textContent.includes('核对样稿')&&!submitFollow.disabled","explicit submit not confirmed")
            self.assertEqual(posts,[('/api/assistant/followups',200)])
            row,=self.srv.assistant.store.followups()
            self.assertEqual((row['text'],row['next_step'],row['due_at']),('合成事项','核对样稿',None))
            self.assertEqual(self.srv.assistant.store.reminders(),[])

            b.act("fill('followText','合成计划');fill('followStep','复核明细');fill('followTime','2099-05-04T09:15')")
            b.expect("$('followupForm').checkValidity()","cannot enter a later date after clearing")
            self.assertEqual(len(posts),1)
            b.act("submitFollow.focus();submitFollow.click()")
            b.expect("$('followups').textContent.includes('复核明细')&&!submitFollow.disabled",
                     "explicit timed follow-up not confirmed")
            self.assertEqual(posts,[('/api/assistant/followups',200)]*2)
            timed,=[r for r in self.srv.assistant.store.followups() if r['text']=='合成计划']
            plan,=self.srv.assistant.store.reminders()
            self.assertEqual((timed['reminder_id'],timed['due_at']),(plan['id'],plan['due_at']))
            self.assertEqual(plan['state'],'scheduled')


if __name__=='__main__':
    unittest.main()
