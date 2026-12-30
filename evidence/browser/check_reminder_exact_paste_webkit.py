"""Ordinary one-off reminder: real paste, exact receipt, and once-only notice after reopening."""
from contextlib import closing, nullcontext
from ctypes import CDLL, c_char_p, c_int, c_void_p
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
import json

from assistant_store import AssistantStore
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


class ReminderExactPaste(TestCase):
    def test_multiline_checklist_roundtrip_from_clipboard_to_notice(self):
        private_display()
        fixture.DashboardPollWebKit.setUp(self)
        b,store=self.b,self.srv.assistant.store
        original="会前清单：\n✓ 带上第二版\n\n不要发送第一版。"
        b.act("window.checklist="+json.dumps(original)+";$('reminderPanel').open=true;"
              "$('remTime').value='2099-05-04T09:15';window.plan=$('remText');"
              "window.pasted=false;plan.addEventListener('paste',()=>pasted=true);"
              "$('prompt').value='尚未发送的消息';plan.focus()")
        gtk,gdk=CDLL('libgtk-3.so.0'),CDLL('libgdk-3.so.0')
        atom=bind(gdk,'gdk_atom_intern_static_string',c_void_p,c_char_p)(b'CLIPBOARD')
        clip=bind(gtk,'gtk_clipboard_get',c_void_p,c_void_p)(atom)
        put=bind(gtk,'gtk_clipboard_set_text',None,c_void_p,c_char_p,c_int)
        edit=bind(CDLL('libwebkit2gtk-4.1.so.0'),'webkit_web_view_execute_editing_command',None,c_void_p,c_char_p)
        posts=[]
        real=Handler.reply
        def watch(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=='POST':
                posts.append((handler.path,status))
            return real(handler,status,body,html)
        with patch.object(Handler,'reply',watch):
            put(clip,original.encode(),-1);edit(b.view,b'Paste')
            b.expect("pasted&&plan.value.startsWith('会前清单')","real WebKit clipboard paste missing")
            self.assertEqual(store.reminders(),[])
            self.assertEqual(posts,[])
            b.act("$('remForm').querySelector('[type=submit]').click()")
            b.expect("!reminderPointer&&!pending.has(reminderLock)&&state.reminders.length===1",
                     "one explicit plan receipt")
            plan,=store.reminders()
            self.assertEqual(plan['text'],original,"valid multiline plan silently rewritten on save")
            self.assertEqual(posts,[('/api/assistant/reminders',200)])
            b.expect("document.querySelector('#reminders li p').textContent===checklist","saved plan lost its line breaks")
            alert,=store.tick('2100-01-01T00:00:00+00:00')
            self.assertEqual((alert['reminder_id'],alert['text'],alert['due_at']),
                             (plan['id'],original,plan['due_at']))
            b.act("window.done=false;testPoll().then(()=>done=true)")
            b.expect("done&&$('alerts').children.length===1","fired notice missing")
            b.expect("document.querySelector('#alerts li p').textContent===checklist","fired notice lost its line breaks")
            b.act("$('alertPanel').open=true;window.link=[...$('alerts').querySelectorAll('button')]"
                  ".find(b=>b.textContent==='查看提醒计划');link.focus();link.click()")
            b.expect("document.activeElement.dataset.reminderId==="+json.dumps(plan['id'])+
                     "&&document.activeElement.querySelector('p').textContent===checklist",
                     "did not reach the exact unchanged checklist")
            b.act("document.activeElement.querySelector('[data-alert-return]').click()")
            b.expect("document.activeElement===link&&$('prompt').value==='尚未发送的消息'",
                     "return lost notice or separate draft")
            self.assertEqual(posts,[('/api/assistant/reminders',200)])
            self.assertEqual(store.alerts(),[alert])
            self.assertEqual(store.tick('2100-01-02T00:00:00+00:00'),[])
            self.assertFalse(self.turns)

    def test_no_clipped_plan_or_duplicate_notice(self):
        private_display()
        with TemporaryDirectory() as folder:
            with patch.object(fixture, "TemporaryDirectory", return_value=nullcontext(folder)):
                fixture.DashboardPollWebKit.setUp(self)
            b = self.b
            b.act("""$('reminderPanel').open=true;window.input=$('remText');
                window.button=$('remForm').querySelector('button[type=submit]');
                $('remTime').value='2099-05-04T09:15';window.pastes=0;
                input.addEventListener('paste',()=>pastes++);input.focus();""")
            gtk,gdk=CDLL('libgtk-3.so.0'),CDLL('libgdk-3.so.0')
            atom=bind(gdk,'gdk_atom_intern_static_string',c_void_p,c_char_p)(b'CLIPBOARD')
            clip=bind(gtk,'gtk_clipboard_get',c_void_p,c_void_p)(atom)
            put=bind(gtk,'gtk_clipboard_set_text',None,c_void_p,c_char_p,c_int)
            edit=bind(CDLL('libwebkit2gtk-4.1.so.0'),'webkit_web_view_execute_editing_command',None,c_void_p,c_char_p)
            def paste(value,count):
                b.act('input.focus();input.select()')
                put(clip,value.encode(),-1);edit(b.view,b'Paste')
                b.expect(f'pastes==={count}', 'real paste event missing')
            posts=[]
            original=Handler.reply
            def observe(handler,status,body,html=False):
                if handler.server is self.srv and handler.command=='POST':
                    posts.append((handler.path,status))
                return original(handler,status,body,html)
            # The last character carries the opposite action. A valid prefix is not the plan.
            over='核'*997+'检查取消'
            exact='核'*997+'𠮷乙停'
            self.assertEqual((len(over),len(exact)),(1001,1000))
            with patch.object(Handler,'reply',observe):
                paste(over,1)
                b.expect('input.value==='+json.dumps(over), 'clipped the action-changing trailing character')
                b.act('button.click()')
                b.expect("document.activeElement===input&&input.getAttribute('aria-invalid')==='true'&&"
                         "$('remTime').value==='2099-05-04T09:15'","invalid paste was submitted or cleared")
                self.assertEqual(posts,[])
                self.assertEqual(self.srv.assistant.store.reminders(),[])
                paste(exact,2)
                b.expect('input.value==='+json.dumps(exact), 'valid 1000-code-point plan changed')
                b.act('button.click()')
                b.expect("!reminderPointer&&!pending.has(reminderLock)&&"
                         "state.reminders.filter(r=>r.text==="+json.dumps(exact)+").length===1",
                         'ordinary editor did not verify the complete receipt')
                self.assertEqual(posts,[('/api/assistant/reminders',200)])
            row,=self.srv.assistant.store.reminders()
            self.assertEqual((row['text'],row['state']),(exact,'scheduled'))
            self.doCleanups()
            db=Path(folder)/'assistant.sqlite'
            with closing(AssistantStore(db)) as first:
                self.assertEqual(first.reminders(),[row])
                alert,=first.tick('2100-01-01T00:00:00+00:00')
                self.assertEqual((alert['reminder_id'],alert['text'],alert['due_at']),
                                 (row['id'],exact,row['due_at']))
            with closing(AssistantStore(db)) as second:
                self.assertEqual(second.tick('2100-01-02T00:00:00+00:00'),[])
                self.assertEqual(second.alerts(),[alert])


if __name__=='__main__':
    main(verbosity=2)
