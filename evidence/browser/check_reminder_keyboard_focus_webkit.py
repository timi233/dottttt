"""Real reminder list navigation through ordinary background snapshots."""
from ctypes import CDLL, c_int, c_void_p
import json
from unittest.mock import patch
import unittest

from assistant_api import AssistantAPI
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind


class ReminderKeyboardFocus(unittest.TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def test_narrow_background_insertion_keeps_exact_visible_control(self):
        self.exercise_insertion(False)

    def test_desktop_background_insertion_keeps_exact_visible_control(self):
        self.exercise_insertion(True)

    def test_copy_selection_survives_other_plan_arrival_not_own_retirement(self):
        b, store = self.b, self.srv.assistant.store
        text = "先核对合成清单，再带上第二版文件，不要带第一版。"
        target = store.schedule(text, "2099-08-24T10:30:00+00:00")
        sibling = store.schedule(text, "2099-08-24T11:30:00+00:00")
        posts = []
        handle = AssistantAPI.handle

        def record(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST":
                posts.append(path)
            return handle(api, method, path, payload)

        def poll():
            b.act("window.gotOverview=false;testPoll().then(()=>window.gotOverview=true)")
            b.expect("window.gotOverview", "ordinary overview arrived")

        with patch.object(AssistantAPI, "handle", record):
            poll()
            b.act(f"window.originalId={json.dumps(target['id'])};"
                  "window.card=()=>document.getElementById('reminder-record-'+originalId);"
                  "$('reminderPanel').open=true;$('remText').value='未提交草稿';"
                  "card().scrollIntoView({block:'center'});window.bodyText=card().querySelector('p').firstChild;"
                  "getSelection().setBaseAndExtent(bodyText,16,bodyText,9)")
            selection = ("getSelection().anchorNode===bodyText&&getSelection().focusNode===bodyText&&"
                         "getSelection().anchorOffset===16&&getSelection().focusOffset===9&&"
                         "getSelection().toString()===" + json.dumps(text[9:16]))
            b.expect(selection, "backward selection is in the intended same-title reminder")
            earlier = store.schedule("临时增加的合成计划", "2099-07-01T03:00:00+00:00")
            poll()
            b.expect(f"!!document.getElementById('reminder-record-{earlier['id']}')&&" + selection,
                     "unrelated earlier arrival discarded the original text selected for copying")
            self.assertEqual(store.cancel_reminder(target["id"])["state"], "cancelled")
            poll()
            b.expect("!bodyText.isConnected&&getSelection().toString()===''&&"
                     "$('remText').value==='未提交草稿'&&!card().querySelector('button')",
                     "discard changed record selection rather than transfer to its same-title sibling")
            self.assertEqual(next(r for r in store.reminders() if r["id"] == sibling["id"])["state"], "scheduled")
        self.assertEqual(posts, [])

    def exercise_insertion(self, desktop):
        b, store = self.b, self.srv.assistant.store
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        if desktop:
            resize(window, 1160, 800)
            b.expect("innerWidth>1050", "desktop width reached")
        records = [store.schedule("相同名称的合成提醒", f"2099-12-{i+12:02d}T12:00:00+00:00") for i in range(14)]
        target, sibling = records[9], records[10]
        selector = f"document.querySelector('#reminders [data-reminder-id=\"{target['id']}\"]')"
        posts = []
        real = AssistantAPI.handle

        def record(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST":
                posts.append((path, payload))
            return real(api, method, path, payload)

        visible = """(()=>{const r=document.activeElement.getBoundingClientRect(),l=$('reminders').getBoundingClientRect();
                    return r.bottom>Math.max(0,l.top)&&r.top<Math.min(innerHeight,l.bottom)})()"""
        with patch.object(AssistantAPI, "handle", record):
            b.act("window.testPoll()")
            b.expect("state.reminders.length===14", "real reminder list arrived")
            b.act("$('reminderPanel').open=true;$('remText').value='尚未保存的提醒';"
                  f"window.targetCard={selector};window.targetAction=targetCard.querySelector('button');"
                  "targetAction.focus();targetAction.scrollIntoView({block:'end'});")
            b.expect(("innerWidth>1050" if desktop else "innerWidth<=400")+"&&document.activeElement===targetAction&&"
                     "$('reminders').scrollTop>0&&"+visible, "actual target action visible")
            for i in range(8):
                store.schedule("合成早期计划 " + str(i), f"2099-11-{i+1:02d}T12:00:00+00:00")
            b.act("window.testPoll()")
            b.expect("state.reminders.length===22", "new earlier reminders arrived")
            b.expect(f"document.activeElement===targetAction&&targetAction.isConnected&&targetCard==={selector}&&"
                     "$('remText').value==='尚未保存的提醒'&&"+visible,
                     "exact focused reminder action moved outside visible list after earlier arrivals")
            # A real cancellation from another local client must retire the
            # old button rather than focusing an unrelated actionable sibling.
            store.cancel_reminder(target["id"])
            b.act("window.testPoll()")
            b.expect(f"state.reminders.find(r=>r.id==='{target['id']}').state==='cancelled'&&"
                     f"!targetAction.isConnected&&document.activeElement==={selector}&&"
                     f"!{selector}.querySelector('button')&&state.reminders.find(r=>r.id==='{sibling['id']}').state==='scheduled'&&"+
                     visible, "changed reminder must focus only its visible passive card")
            # Refresh while the user is editing the unsaved form, not
            # navigating a record; keep its focus at either actual width.
            b.act("$('remText').focus()")
            store.schedule("桌面期间的新计划", "2099-10-01T12:00:00+00:00")
            b.act("window.testPoll()")
            b.expect("state.reminders.length===23&&document.activeElement===$('remText')&&"
                     "$('remText').value==='尚未保存的提醒'",
                     "passive refresh stole focus from independent reminder draft")
        self.assertEqual(posts, [])
        rows = store.reminders()
        self.assertEqual(len(rows), 23)
        self.assertEqual([r["id"] for r in rows if r["state"] == "cancelled"], [target["id"]])


if __name__ == "__main__":
    unittest.main()
