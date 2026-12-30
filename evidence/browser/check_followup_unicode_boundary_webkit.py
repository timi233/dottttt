"""A timed follow-up's Unicode limits match the desktop service and its own receipt."""
import json
import unittest
from unittest.mock import patch

from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler


class FollowupUnicodeBoundary(unittest.TestCase):
    setUp = DashboardPollWebKit.setUp

    def test_correct_only_excess_then_create_exact_linked_plan_once(self):
        b, store = self.b, self.srv.assistant.store
        title = '核' * 158 + '𠮷馆'
        step = '请' * 2043 + '\n联系𠮷馆'
        self.assertEqual((len(title), len(step)), (160, 2048))
        posts, original = [], Handler.reply
        def observe(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == 'POST':
                posts.append((handler.path, status))
            return original(handler, status, body, html)
        with patch.object(Handler, 'reply', observe):
            b.act("""$('followupPanel').open=true;
              window.put=(id,v)=>{let f=$(id);f.value=v;f.dispatchEvent(new Event('input',{bubbles:true}))};
              window.saveFollow=()=>$('followupForm').querySelector('[type=submit]').click();
              put('prompt','另一条未发送的消息');put('followTime','2099-07-03T09:13');""")
            b.act(f"put('followText',{json.dumps(title+'外')});put('followStep',{json.dumps(step+'外')});saveFollow()")
            b.expect("document.activeElement===$('followText')&&!$('followTextError').hidden", '161 characters refused at title')
            b.act(f"put('followText',{json.dumps(title)});saveFollow()")
            b.expect("document.activeElement===$('followStep')&&!$('followStepError').hidden",
                     'legitimate 160-character title rejected before the oversized next step can be corrected')
            b.expect(f"$('followStep').value==={json.dumps(step+'外')}&&$('followText').value==={json.dumps(title)}",
                     'rejection must preserve both complete originals')
            self.assertEqual((posts,store.followups(),store.reminders()), ([],[],[]))
            b.act(f"put('followStep',{json.dumps(step)})")
            self.assertFalse(posts)
            b.act("saveFollow()")
            b.expect("!$('followupForm').querySelector('[type=submit]').disabled&&$('followText').value===''&&"
                     "!$('followups').querySelector('[data-linked-reminder]').hidden&&"
                     "$('followups').innerText.includes('关联提醒：待触发')&&$('prompt').value==='另一条未发送的消息'",
                     'exact legal body, durable acknowledgement and verified associated plan')
            row, = store.followups()
            plan, = store.reminders()
            self.assertEqual((row['text'],row['next_step'],row['reminder_id']), (title,step,plan['id']))
            self.assertEqual((plan['text'], plan['due_at'], plan['state']), ('跟进：'+title+' · '+step,row['due_at'],'scheduled'))
            b.act("$('followups').querySelector('[data-linked-reminder]').click()")
            b.expect(f"document.activeElement?.dataset.reminderId==={json.dumps(plan['id'])}", 'correct passive plan reached')
            self.assertEqual(posts, [('/api/assistant/followups',200)])
            self.assertEqual((store.followups(),store.reminders()), ([row],[plan]))
            self.assertFalse(self.turns)


if __name__=='__main__':
    unittest.main(defaultTest='FollowupUnicodeBoundary', verbosity=2)
