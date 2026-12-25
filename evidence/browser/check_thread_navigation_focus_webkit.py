"""Ordinary conversation keyboard navigation through genuine background GETs.

Private WebKitGTK/X11 + offline loopback/SQLite only. All records are fixtures;
no model, device, or network access outside the existing private runner.
"""
from ctypes import CDLL, c_int, c_void_p
from threading import Event
from unittest import main
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


class ThreadNavigationFocus(dashboard.DashboardPollWebKit):
    def conversations(self):
        store = self.srv.assistant.store
        # Same displayed names must not imply the same keyboard destination.
        a, b = [store.new_thread("合成同名会话")["id"] for _ in range(2)]
        store.append(a, "user", "甲会话的原文")
        store.append(b, "user", "乙会话的原文")
        self.poll_until(f"state.threads.length===2&&document.querySelector('#threads [data-thread-id=\"{a}\"]')")
        self.b.act(f"document.querySelector('#threads [data-thread-id=\"{a}\"]').click()")
        self.b.expect(f"active==='{a}'&&document.querySelector('#messages .human p')?.textContent==='甲会话的原文'&&"
                      "document.activeElement.id==='prompt'", "original exact conversation not selected")
        return a, b

    def poll_until(self, expression):
        self.b.act("window.testPoll()")
        self.b.expect(expression, "real overview did not arrive")

    def focus_thread(self, thread):
        self.b.act(f"window.keyboardTarget=document.querySelector('#threads [data-thread-id=\"{thread}\"]');"
                   "window.keyboardTarget.focus()")
        self.b.expect("document.activeElement===window.keyboardTarget", "exact keyboard target not focused")

    def assert_original_unchanged(self, a, b):
        self.assertEqual([r["text"] for r in self.srv.assistant.store.history(a)], ["甲会话的原文"])
        self.assertEqual([r["text"] for r in self.srv.assistant.store.history(b)], ["乙会话的原文"])
        self.assertEqual(self.turns, [])

    def test_new_thread_arrival_keeps_same_name_keyboard_target(self):
        # At the ordinary desktop grid (the neighboring case uses the actual
        # narrow default WebKit viewport), not just a detached DOM calculation.
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(window, 1160, 800)
        self.b.expect("innerWidth>1050", "ordinary desktop viewport not reached")
        a, b = self.conversations()
        self.focus_thread(b)
        c = self.srv.assistant.store.new_thread("合成同名会话")["id"]
        self.poll_until(f"state.threads.length===3&&document.querySelector('#threads button')?.dataset.threadId==='{c}'")
        self.b.expect(f"document.activeElement===window.keyboardTarget&&window.keyboardTarget.isConnected&&"
                      f"document.activeElement.dataset.threadId==='{b}'&&active==='{a}'",
                      "background insertion discarded or moved the keyboard conversation target")
        press_return(self.b.view)
        self.b.expect(f"active==='{b}'&&document.querySelector('#messages .human p')?.textContent==='乙会话的原文'&&"
                      "document.activeElement.id==='prompt'", "actual Enter did not select the exact intended thread")
        self.assert_original_unchanged(a, b)
        self.assertEqual(self.srv.assistant.store.history(c), [])

    def test_actual_service_epoch_change_does_not_transfer_old_keyboard_target(self):
        a, b = self.conversations()
        self.focus_thread(b)
        old = self.srv.assistant
        epoch = self.api.request(BASE)["memory_create_epoch"]
        self.srv.assistant = AssistantAPI(old.store, actions=old.actions, file_watch=old.file_watch)
        new_epoch = self.api.request(BASE)["memory_create_epoch"]
        self.assertNotEqual(epoch, new_epoch)
        self.poll_until(f"state.memory_create_epoch==='{new_epoch}'")
        self.b.expect("!window.keyboardTarget.isConnected&&document.activeElement.id==='sessions-title'&&"
                      f"!!document.querySelector('#threads [data-thread-id=\"{b}\"]')&&active==='{a}'",
                      "old keyboard target carried across real service change")
        # Enter on the section heading is not implicit selection of a copied ID.
        press_return(self.b.view)
        self.b.spin(.15)
        self.b.expect(f"active==='{a}'&&document.activeElement.id==='sessions-title'",
                      "old keyboard activation selected a conversation in the new epoch")
        self.assert_original_unchanged(a, b)

    def test_late_history_does_not_steal_focus_from_another_editor(self):
        a, b = self.conversations()
        self.focus_thread(b)
        entered, release = Event(), Event()
        original = Handler.reply

        def hold(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "GET" and handler.path == BASE + "/threads/" + b and status == 200:
                entered.set()
                if not release.wait(20):
                    raise AssertionError("held history not released")
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", hold):
            try:
                press_return(self.b.view)
                self.held(entered)
                self.b.expect(f"active==='{b}'&&document.querySelector('#messages').textContent.includes('读取历史记录')&&"
                              "document.activeElement.id==='prompt'", "explicit selection was not immediately focused while real history waited")
                self.b.act("document.querySelector('#title').focus();document.querySelector('#title').value='尚未提交的标题'")
                self.b.expect("document.activeElement.id==='title'", "user moved to separate new-thread editor")
                release.set()
                self.b.expect("document.querySelector('#messages .human p')?.textContent==='乙会话的原文'", "actual held history not rendered")
                self.b.expect("document.activeElement.id==='title'&&document.querySelector('#title').value==='尚未提交的标题'",
                              "late history stole keyboard focus from independent editor")
            finally:
                release.set()
        self.assert_original_unchanged(a, b)


if __name__ == "__main__":
    private_display()
    main()
