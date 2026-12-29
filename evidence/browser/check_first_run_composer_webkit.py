"""Blank workspace should show the ordinary composer without scrolling a short phone viewport.

Run first-run-composer. Actual isolated Linux WebKit/HTTP/SQLite, not a physical phone.
"""
from ctypes import CDLL, c_int, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class BlankComposer(TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def test_blank_field_visible_at_rest_without_compacting_populated_history(self):
        b = self.b
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        with patch.object(AssistantAPI, "_model_response", side_effect=AssertionError("no inference")):
            self.assertEqual(self.api.request(BASE)["threads"], [])
            b.act("window.auditPosts=0;const realFetch=window.fetch;window.fetch=(url,opts)=>{"
                  "if(opts?.method==='POST')auditPosts++;return realFetch(url,opts)}")
            for width, height in ((320, 568), (390, 664)):
                resize(window, width, height)
                b.expect(f"innerWidth==={width}&&innerHeight==={height}&&scrollY===0", "fresh viewport")
                b.expect("document.activeElement===document.body&&!active&&"
                         "$('messages').querySelector('[data-empty-history]')", "new workspace empty entry")
                b.expect("$('prompt').getBoundingClientRect().top>=0&&"
                         "$('prompt').getBoundingClientRect().bottom<=innerHeight&&"
                         "$('prompt').getBoundingClientRect().height>=44&&"
                         "document.documentElement.scrollWidth<=innerWidth",
                         f"first-run message field clipped on {width}×{height} without scrolling")
            # The existing keyboard shortcut remains an explicit local jump, not a send.
            bind(gtk, "gtk_widget_grab_focus", None, c_void_p)(b.view)
            b.act("document.querySelector('.skip').focus()")
            keypress(b, 0xff0d)
            b.expect("document.activeElement===$('prompt')&&auditPosts===0&&!active",
                     "skip link did not focus the unsent new conversation")
            # Exercise local edit state independently of the GTK input-method backend.
            b.act("document.activeElement.value='合成未发草稿';"
                  "document.activeElement.dispatchEvent(new Event('input',{bubbles:true}))")
            b.expect("$('prompt').value==='合成未发草稿'&&auditPosts===0", "edit changed the workspace")
            self.assertEqual(self.api.request(BASE)["threads"], [])

            # Deliberately add one synthetic stored conversation for the nonempty control.
            thread = self.api.request(BASE+"/threads", {"title":"已保存的合成会话"})["id"]
            self.srv.assistant.store.append(thread, "user", "合成历史正文")
            b.act("window.testPoll()")
            button = f"document.querySelector('[data-thread-id=\"{thread}\"]')"
            b.expect(button, "saved conversation absent")
            b.act(button+".click()")
            b.expect("$('messages').querySelector('.bubble.human p')?.textContent==='合成历史正文'&&"
                     "!$('messages').querySelector('[data-empty-history]')&&"
                     "$('messages').getBoundingClientRect().height>=innerHeight*.31-1&&auditPosts===0",
                     "populated chat lost its reading space or browsed with a write")
            self.assertEqual(len(self.srv.assistant.store.history(thread)), 1)


if __name__ == "__main__":
    private_display()
    main(verbosity=2)
