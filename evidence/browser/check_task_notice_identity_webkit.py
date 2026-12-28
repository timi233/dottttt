"""Exact task identity cues on real same-caption workbench notifications."""
from ctypes import CDLL, c_int, c_void_p
import json
import unittest
from unittest.mock import patch
from uuid import UUID

from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler
import test_task_alerts as task_fixture


class TaskNoticeIdentity(unittest.TestCase):
    setUp = dashboard.DashboardPollWebKit.setUp

    def task(self, ident):
        fixture = task_fixture.TaskAlertsTests()
        with patch("inbox.uuid4", return_value=UUID(ident)):
            task = fixture.new_task(self.srv.server_port, label="核对同名合成资料")
        self.assertEqual(task, ident)
        fixture.upload(self.srv.server_port, task)
        fixture.outcome(self.srv.server_port, task, "complete")
        return task

    def test_same_caption_exact_code_collision_and_keyboard(self):
        a = self.task("12345678" + "a"*24)
        b = self.task("89abcdef" + "b"*24)
        self.b.act("window.testPoll()")
        self.b.expect("state.alerts.length===2","real completed task notices loaded")
        rows=self.api.request(BASE)["alerts"]
        self.assertEqual(len({row["text"] for row in rows}),1)
        self.b.act("document.querySelector('#alertPanel').open=true;"
                   "window.card=id=>document.querySelector('#alerts a[href=\"/#task='+id+'\"]').closest('li');"
                   "$('prompt').value='保留未发送合成草稿';$('prompt').dispatchEvent(new Event('input'))")
        gtk=CDLL("libgtk-3.so.0")
        win=bind(gtk,"gtk_widget_get_toplevel",c_void_p,c_void_p)(self.b.view)
        resize=bind(gtk,"gtk_window_resize",None,c_void_p,c_int,c_int)
        for width in (320,390,1160):
            resize(win,width,740)
            self.b.expect(f"innerWidth==={width}","ordinary Web viewport")
            for ident in (a,b):
                card=f"card({json.dumps(ident)})"
                self.b.act(f"{card}.scrollIntoView({{block:'start'}})")
                # The Edge crash/reopen fixture also locates the original
                # caption independently of the two new passive identity rows.
                caption = f"{card}.querySelectorAll('p:not(.task-notice-cue):not(.task-notice-full)')"
                self.b.expect(f"{caption}.length===1&&{caption}[0].textContent==={json.dumps(rows[0]['text'])}&&"
                              f"{card}.querySelectorAll('p.task-notice-cue').length===1&&"
                              f"{card}.querySelectorAll('p.task-notice-full').length===1&&"
                              f"{card}.querySelector('a').getAttribute('href')==='/#task={ident}'",
                              "exact caption, distinct passive identity and original task link")
                self.b.expect(f"{card}.firstElementChild.textContent==='任务 {ident[:8]}'&&"
                              f"{card}.querySelector('.task-notice-full').textContent==='完整编号：{ident}'&&"
                              f"{card}.innerText.includes('核对同名合成资料')&&"
                              f"{card}.querySelector('a').target==='_blank'&&"
                              f"{card}.querySelector('a').rel==='noopener'&&"
                              f"{card}.scrollWidth<={card}.clientWidth+1&&document.documentElement.scrollWidth<=innerWidth",
                              f"{width}px task identity is missing, clipped or ambiguous")
        # Introduce a real colliding short ID while the existing operation is
        # focused. Display-only re-labeling must not recreate that control.
        self.b.act(f"window.originalCard=card('{a}');window.originalLink=originalCard.querySelector('a');originalLink.focus()")
        c = self.task("12345678" + "c"*24)
        self.b.act("window.testPoll()")
        self.b.expect("state.alerts.length===3","actual third notice arrived")
        self.b.expect(f"originalCard===card('{a}')&&document.activeElement===originalLink&&"
                      f"card('{a}').firstElementChild.textContent==='任务 {a}'&&"
                      f"card('{b}').firstElementChild.textContent==='任务 {b[:8]}'&&"
                      f"card('{c}').firstElementChild.textContent==='任务 {c}'",
                      "colliding task IDs not expanded in place")
        before=self.api.request(BASE)["alerts"]
        posts=[]
        original=Handler.reply
        def trace(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST":
                posts.append((handler.path,status))
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",trace):
            self.b.act(f"card('{c}').querySelector('button').focus()")
            self.b.expect(f"document.activeElement===card('{c}').querySelector('button')&&"
                          "document.activeElement.textContent==='标为已读'","exact collision card action selected")
            press_return(self.b.view)
            self.b.expect("state.alerts.length===2","one real keyboard dismissal finished")
            self.b.expect(f"card('{a}').firstElementChild.textContent==='任务 {a[:8]}'&&"
                          f"card('{b}').firstElementChild.textContent==='任务 {b[:8]}'&&"
                          "$('prompt').value==='保留未发送合成草稿'",
                          "remaining exact notices or draft changed")
            self.assertEqual(posts,[(BASE+"/alerts",200)])
        self.assertEqual(self.api.request(BASE)["alerts"],[r for r in before if r["task_id"]!=c])
        self.assertFalse(self.turns)


if __name__=="__main__":
    private_display()
    unittest.main(defaultTest="TaskNoticeIdentity", verbosity=2)
