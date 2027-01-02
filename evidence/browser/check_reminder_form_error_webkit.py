"""An invalid one-off reminder is correctable at the form without creating it."""
import unittest
from unittest.mock import patch
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from server import Handler


class ReminderFormError(unittest.TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def test_correct_both_fields_in_place_then_submit_once(self):
        b = self.b
        b.act("""$('reminderPanel').open=true;
            window.formButton=$('remForm').querySelector('button[type=submit]');
            window.fill=(id,value)=>{const f=$(id);f.value=value;
              f.dispatchEvent(new Event('input',{bubbles:true}));};
            window.inView=node=>{const r=node.getBoundingClientRect();
              return !node.hidden&&r.bottom>0&&r.top<innerHeight;};
            fill('remText','   ');fill('remTime','2001-06-04T09:15');
            formButton.scrollIntoView({block:'center'});formButton.focus();""")
        b.expect("inView(formButton)&&!inView($('notice'))&&$('remForm').checkValidity()",
                 "ordinary non-empty inputs, form in view, global notice off-screen")
        posts=[]
        old=Handler.reply
        def observe(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST":
                posts.append((handler.path,status))
            return old(handler,status,body,html)
        with patch.object(Handler,"reply",observe):
            def invalid(field,word):
                b.act("formButton.focus();formButton.click()")
                b.expect(f"document.activeElement===$('{field}')&&$('{field}').getAttribute('aria-invalid')==='true'&&"
                         f"[...$('remForm').querySelectorAll('[role=status]')].some(n=>"
                         f"inView(n)&&n.textContent.includes('{word}')&&$('{field}').getAttribute('aria-describedby').split(' ').includes(n.id))",
                         "rejected draft has no in-view field-specific correction")
            invalid('remText','内容')
            b.expect("$('remText').value==='   '&&$('remTime').value==='2001-06-04T09:15'","invalid draft lost")
            self.assertEqual(posts,[]);self.assertEqual(self.srv.assistant.store.reminders(),[])
            b.act("fill('remText','合成提醒：核对表单')")
            invalid('remTime','未来')
            b.expect("$('remText').value==='合成提醒：核对表单'&&$('remTime').value==='2001-06-04T09:15'","draft lost after invalid date")
            b.act("fill('remTime','2099-06-04T09:15')")
            b.expect("!$('remForm').querySelector('[aria-invalid=true]')&&"
                     "![...$('remForm').querySelectorAll('[role=status]')].some(n=>inView(n)&&n.textContent.trim())",
                     "obsolete field error still present after correction")
            self.assertEqual(posts,[]);self.assertEqual(self.srv.assistant.store.reminders(),[])
            b.act("formButton.click()")
            b.expect("$('reminders').textContent.includes('合成提醒：核对表单')&&!formButton.disabled","explicit valid submission not confirmed")
            self.assertEqual(posts,[('/api/assistant/reminders',200)])
            row,=self.srv.assistant.store.reminders()
            self.assertEqual(row['text'],'合成提醒：核对表单')

    def test_invisible_body_is_correctable_before_any_create(self):
        b = self.b
        b.act("""$('reminderPanel').open=true;
            window.bodyField=$('remText');window.fromTime=$('remTime');
            window.sendOnce=$('remForm').querySelector('button[type=submit]');
            bodyField.value='\u200b\u2066\u2069';fromTime.value='2099-06-04T09:15';
            window.originalBody=bodyField.value;
            window.dueBefore=uniqueLocalReminderUTC(fromTime.value);""")
        posts=[]
        old=Handler.reply
        def observe(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=='POST':
                posts.append((handler.path,status))
            return old(handler,status,body,html)
        with patch.object(Handler,'reply',observe):
            b.act("sendOnce.click()")
            b.expect("""document.activeElement===bodyField&&
                bodyField.getAttribute('aria-invalid')==='true'&&
                !$('remTextError').hidden&&$('remTextError').textContent.includes('可见')&&
                bodyField.value===originalBody&&fromTime.value==='2099-06-04T09:15'""",
                'format-only body must stay editable without creating a blank reminder')
            self.assertEqual(posts,[]); self.assertEqual(self.srv.assistant.store.reminders(),[])
            b.act("""bodyField.value='跟进👩‍💻研讨';bodyField.dispatchEvent(new Event('input',{bubbles:true}));
                sendOnce.click();""")
            b.expect("""$('reminders').textContent.includes('跟进👩‍💻研讨')&&!sendOnce.disabled""",
                     'corrected visible reminder must be confirmed once')
            self.assertEqual(posts,[('/api/assistant/reminders',200)])
            row,=self.srv.assistant.store.reminders()
            self.assertEqual(row['text'],'跟进👩‍💻研讨')
            b.expect("dueBefore==="+repr(row['due_at']), 'due time must remain the selected time')


if __name__=='__main__':
    unittest.main()
