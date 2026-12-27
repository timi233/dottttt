"""Exact reminder-source navigation during a real delayed read (WebKit/SQLite).

All records and clocks are synthetic. The existing private runner isolates
the actual browser, keyboard display and loopback HTTP stack.
"""
from datetime import datetime, timezone
import json
from threading import Event
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import utc
from evidence.browser.check_direct_chat_receipt_webkit import type_keys
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from server import Handler
from test_thread_reminder_alerts import approve, DUE


class AlertConversationIntent(unittest.TestCase):
    setUp = dashboard.DashboardPollWebKit.setUp
    held = dashboard.DashboardPollWebKit.held

    def seed(self):
        store = self.srv.assistant.store
        earlier = datetime(2020, 1, 1, tzinfo=timezone.utc)
        with patch("assistant_store.utc", side_effect=lambda v=None: utc(earlier if v is None else v)):
            a, b = (store.new_thread("合成同名会话")["id"] for _ in range(2))
            first, sibling = (approve(self.srv.assistant, thread) for thread in (a, b))
            store.append(a, "assistant", "Synthetic history A only")
            store.append(b, "assistant", "Synthetic history B only")
            store.tick(DUE)
        alerts = store.alerts()
        self.assertEqual(len(alerts), 2)
        self.assertEqual(len({row["text"] for row in alerts}), 1)
        target, = [row for row in alerts if row["thread_id"] == a]
        self.assertEqual(target["message_id"], first["message_id"])
        self.assertNotEqual(first["receipt"]["reminder_id"], sibling["receipt"]["reminder_id"])
        self.b.act("window.testPoll()")
        self.b.expect("state.alerts.length===2&&state.threads.length===2", "actual same-name due notices not loaded")
        self.b.act(f'document.querySelector(\'#threads button[data-thread-id="{b}"]\').click()')
        self.b.expect(f"active==='{b}'&&document.querySelector('#messages').textContent.includes('Synthetic history B only')",
                      "exact sibling conversation not selected")
        self.b.act("const p=document.querySelector('#prompt');p.value='Synthetic unsent B';"
                   "p.dispatchEvent(new Event('input',{bubbles:true}));"
                   "document.querySelector('#alertPanel').open=true;"
                   # Only instrument completion of the actual UI method. No
                   # replacement of its GET, state checks, or navigation.
                   "window.jumpSettled=0;const actualJump=openAlertConversation;"
                   "openAlertConversation=async t=>{try{await actualJump(t)}finally{++window.jumpSettled}};")
        self.b.expect("document.querySelectorAll('#alerts li.record').length===2",
                      "both real identical-caption reminder cards must exist")
        self.a, self.b_thread, self.source = a, b, first
        self.before = (store.history(a), store.history(b), store.alerts(), store.reminders(), store.memory())
        self.alert_button = ("Array.from(document.querySelectorAll('#alerts li.record'))"
                             f"[{alerts.index(target)}].querySelector('button')")
        self.history_path, self.binding_path = BASE + "/threads/" + a, BASE + "/threads/" + a + "/alerts"

    def activate(self):
        self.b.act("window.chosenNotice=" + self.alert_button + ";window.chosenNotice.focus()")
        self.b.expect("document.activeElement===window.chosenNotice&&window.chosenNotice.textContent==='回到原对话'",
                      "exact reminder button not selected for actual Enter")
        press_return(self.b.view)

    def sibling_unchanged(self):
        self.b.expect(f"active==='{self.b_thread}'&&document.querySelector('#messages').textContent.includes('Synthetic history B only')&&"
                      "!document.querySelector('#messages').textContent.includes('Synthetic history A only')&&"
                      "document.querySelector('#prompt').value==='Synthetic unsent B'",
                      "delayed notice moved to the old conversation or displaced the exact unsent draft")

    def durable_unchanged(self):
        store=self.srv.assistant.store
        self.assertEqual((store.history(self.a), store.history(self.b_thread),
                          store.alerts(), store.reminders(), store.memory()), self.before)
        self.assertEqual(self.turns, [])
        self.assertEqual(self.posts, [])

    def monitor(self, held_path=None):
        self.posts, self.reads = [], []
        self.entered, self.release_read = Event(), Event()
        original = Handler.reply

        def reply(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.command == "POST":
                    self.posts.append(handler.path)
                elif handler.command == "GET" and handler.path in (self.history_path, self.binding_path):
                    self.reads.append((handler.path, status))
                    if handler.path == held_path:
                        self.entered.set()
                        if not self.release_read.wait(16):
                            raise AssertionError("held actual reminder source response not released")
            return original(handler, status, body, html)

        return patch.object(Handler, "reply", reply)

    def settle(self):
        self.release_read.set()
        self.b.expect("window.jumpSettled===1", "actual asynchronous notice navigation did not settle")

    def test_late_history_does_not_start_binding_after_move_to_memory(self):
        self.seed()
        with self.monitor(self.history_path):
            try:
                self.activate()
                self.held(self.entered)
                self.b.act("document.querySelector('#memPanel').open=true;document.querySelector('#memText').focus()")
                self.b.expect("document.activeElement.id==='memText'", "memory editor not deliberately focused")
                type_keys((0x61,))
                self.b.expect("document.querySelector('#memText').value==='a'", "actual memory edit while history held")
                self.settle()
                self.sibling_unchanged()
                self.b.expect("document.activeElement.id==='memText'", "late source stole memory editor focus")
                type_keys((0x62,))
                self.b.expect("document.querySelector('#memText').value==='ab'", "next actual key lost from memory editor")
            finally:
                self.release_read.set()
        self.assertEqual(self.reads, [(self.history_path,200)])
        self.durable_unchanged()

    def test_late_binding_does_not_reclaim_focus_after_draft_edit_and_return(self):
        self.seed()
        with self.monitor(self.binding_path):
            try:
                self.activate()
                self.held(self.entered)
                self.b.act("{const p=document.querySelector('#prompt');p.focus();"
                           "p.setSelectionRange(p.value.length,p.value.length)}")
                self.b.expect("document.activeElement.id==='prompt'", "conversation editor not deliberately focused")
                type_keys((0x78,))
                self.b.expect("document.querySelector('#prompt').value==='Synthetic unsent Bx'", "actual draft edit not applied")
                type_keys((0xff08,))
                self.b.expect("document.querySelector('#prompt').value==='Synthetic unsent B'", "actual draft edit not restored")
                self.b.act("window.chosenNotice.focus()")
                self.b.expect("document.activeElement===window.chosenNotice", "focus returned to original notice")
                self.settle()
                self.sibling_unchanged()
                self.b.expect("document.activeElement===window.chosenNotice", "old delayed jump overrode newer edit intent")
            finally:
                self.release_read.set()
        self.assertEqual(self.reads, [(self.history_path,200),(self.binding_path,200)])
        self.durable_unchanged()

    def test_real_new_service_epoch_rejects_old_exact_binding(self):
        self.seed()
        with self.monitor(self.binding_path):
            try:
                self.activate()
                self.held(self.entered)
                old = self.srv.assistant
                previous = self.api.request(BASE)["memory_create_epoch"]
                self.srv.assistant = AssistantAPI(old.store, actions=old.actions, file_watch=old.file_watch)
                new = self.api.request(BASE)["memory_create_epoch"]
                self.assertNotEqual(previous, new)
                self.b.act("window.testPoll()")
                self.b.expect(f"state.memory_create_epoch==='{new}'&&state.alerts.length===2",
                              "new actual service instance did not publish its epoch")
                self.settle()
                self.sibling_unchanged()
            finally:
                self.release_read.set()
        self.assertEqual(self.reads, [(self.history_path,200),(self.binding_path,200)])
        self.durable_unchanged()

    def test_unchanged_intent_opens_exact_source_then_restores_sibling_draft(self):
        self.seed()
        with self.monitor():
            self.activate()
            self.b.expect("window.jumpSettled===1", "undelayed exact jump not settled")
            ident=self.source["message_id"]
            self.b.expect(f"active==='{self.a}'&&document.activeElement.dataset.messageId==='{ident}'&&"
                          "document.querySelector('#messages').textContent.includes('Synthetic history A only')&&"
                          "!document.querySelector('#messages').textContent.includes('Synthetic history B only')&&"
                          "document.querySelector('#notice').textContent==='已回到原对话。通知仍未读。'",
                          "unchanged explicit Enter no longer opened the exact unread source")
            self.b.act(f'document.querySelector(\'#threads button[data-thread-id="{self.b_thread}"]\').click()')
            self.sibling_unchanged()
        self.assertEqual(self.reads, [(self.history_path,200),(self.binding_path,200)])
        self.durable_unchanged()


if __name__ == "__main__":
    private_display()
    unittest.main()
