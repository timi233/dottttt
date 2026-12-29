"""Explicit, read-only return from a linked plan to the correct same-title item."""
from ctypes import CDLL, c_int, c_void_p
from unittest import TestCase, main

from evidence.browser import check_followup_linked_reminder_webkit as fixture
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class FollowupPlanRoundtrip(TestCase):
    setUp = fixture.LinkedReminderVisit.setUp
    poll = fixture.LinkedReminderVisit.poll

    def test_keyboard_round_trip_and_failed_read_no_stale_return(self):
        b, store = self.b, self.srv.assistant.store
        pairs = [store.new_followup("确认场地", "核对订位", f"2098-07-11T{hour}:00:00.000000+00:00")
                 for hour in ("09", "17")]
        plans = store.reminders()
        self.poll()
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        bind(gtk, "gtk_widget_grab_focus", None, c_void_p)(b.view)
        b.act("window.reads=[];const stock=window.fetch;window.fetch=(...a)=>{reads.push(a[0]);return stock(...a)};"
              "const draft=$('prompt');draft.value='这是合成草稿，还未发送';draft.dispatchEvent(new Event('input'));"
              "draft.setSelectionRange(2,5);$('followupPanel').open=true")
        for width, row in zip((320, 1160), reversed(pairs)):
            resize(window, width, 688)
            b.expect(f"innerWidth==={width}", "actual WebKit viewport")
            b.act(f"window.source=document.querySelector('[data-followup-id=\"{row['id']}\"]');"
                  f"window.plan=document.querySelector('[data-reminder-id=\"{row['reminder_id']}\"]');"
                  "window.forward=source.querySelector('[data-linked-reminder]');forward.focus()")
            b.expect("!forward.hidden&&source.innerText.includes('待触发')&&source.innerText.includes("
                     f"'{row['due_at'].replace('T', ' ')}')", "visible source status and own exact due instant")
            keypress(b, 0xff0d)
            b.expect("document.activeElement===plan&&plan.getBoundingClientRect().bottom>0&&"
                     "plan.getBoundingClientRect().top<innerHeight", "jump to the exact passive reminder")
            keypress(b, 0xff09)
            b.expect("plan.contains(document.activeElement)&&document.activeElement.textContent==='返回原跟进事项'&&"
                     "document.activeElement.getBoundingClientRect().bottom<=innerHeight&&"
                     "document.activeElement.getBoundingClientRect().top>=0",
                     "no keyboard return from reminder to source; next control can withdraw the plan")
            keypress(b, 0xff0d)
            b.expect("document.activeElement===forward&&forward.getBoundingClientRect().bottom<=innerHeight&&"
                     "forward.getBoundingClientRect().top>=0", "return did not focus the exact initiating link")
            b.act("$('followupBackToChat').click()")
            b.expect("document.activeElement===draft&&draft.value==='这是合成草稿，还未发送'&&"
                     "draft.selectionStart===2&&draft.selectionEnd===5&&reads.length===0",
                     "local round trip changed the draft/selection or requested network")
        # A retained return control must not jump into a previously verified record after an outage.
        b.act("forward.click();window.held=plan.querySelector('[data-followup-return]');"
              "draft.focus();$('followupPanel').open=false")
        self.drop.set()
        self.poll()
        b.act("held.click()")
        b.expect("!$('followupPanel').open&&document.activeElement===draft&&(held.hidden||!held.isConnected)",
                 "failed overview left a usable stale return to a task")
        self.assertEqual(store.threads(), [])
        self.assertEqual(plans, store.reminders())
        self.assertTrue(all(r['state']=='open' for r in store.followups()))


if __name__ == "__main__":
    private_display()
    main(verbosity=2)
