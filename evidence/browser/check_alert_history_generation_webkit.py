"""Real ordinary Web alert source read after observed service A/B/A."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from evidence.browser.check_alert_conversation_intent_webkit import AlertConversationIntent as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display


class AlertHistoryGeneration(unittest.TestCase):
    setUp = fixture.setUp
    held = fixture.held
    seed = fixture.seed
    monitor = fixture.monitor
    settle = fixture.settle
    sibling_unchanged = fixture.sibling_unchanged
    durable_unchanged = fixture.durable_unchanged

    def clone_service(self):
        self.old = self.srv.assistant
        path = Path(self.enterContext(TemporaryDirectory())) / "copied-alerts.sqlite"
        with self.old.store._lock, closing(sqlite3.connect(path)) as copied:
            self.old.store._db.backup(copied)
        clone = AssistantStore(str(path))
        self.addCleanup(clone.close)
        self.addCleanup(setattr, self.srv, "assistant", self.old)
        self.new = AssistantAPI(clone, actions=None, file_watch=None)
        self.assertNotEqual(self.old._memory_create_epoch, self.new._memory_create_epoch)

    def poll_service(self, service):
        self.srv.assistant = service
        self.b.act("window.epochChecked=false;window.testPoll().then(()=>window.epochChecked=true)")
        self.b.expect(f"window.epochChecked&&state.memory_create_epoch==='{service._memory_create_epoch}'&&"
                      f"active==='{self.b_thread}'&&state.alerts.length===2",
                      "new actual service not observed")
        # Activation without focus transfer, as a touch-style activation
        # can do. The real HTML button and async handler are invoked, rather
        # than calling the function with a fabricated record.
        self.b.expect("document.activeElement.id==='prompt'&&document.querySelector('#prompt').selectionStart===4",
                      "background scope change moved the reader's current editor")

    def activate_kept_focus(self):
        self.b.act("{const ed=document.querySelector('#prompt');ed.focus();ed.setSelectionRange(4,4);"
                   "window.sourceButton=" + self.alert_button + ";window.sourceButton.click()}")
        self.b.expect("document.activeElement.id==='prompt'&&"
                      "window.sourceButton.textContent==='回到原对话'",
                      "explicit source activation did not retain the editor focus")

    def run_case(self, binding):
        self.seed()
        self.clone_service()
        with self.monitor(self.binding_path if binding else self.history_path):
            try:
                self.activate_kept_focus()
                self.held(self.entered)
                self.poll_service(self.new)
                self.b.expect("!window.sourceButton.isConnected", "old exact alert card not retired")
                self.poll_service(self.old)
                self.settle()
                try:
                    self.sibling_unchanged()
                except AssertionError:
                    # Distinguish actual source receipt resurrection from a
                    # generic timeout or lost focus.
                    self.b.expect(f"active==='{self.a}'&&"
                                  "document.querySelector('#messages').textContent.includes('Synthetic history A only')&&"
                                  "document.querySelector('#notice').textContent==='已回到原对话。通知仍未读。'",
                                  "failure did not prove stale old source was actually opened")
                    self.fail("old alert source navigation was actually revived after observed A/B/A")
                self.b.expect("document.activeElement.id==='prompt'&&document.querySelector('#prompt').selectionStart===4",
                              "retired source stole the editor caret/focus")
                expected = [(self.history_path, 200)]
                if binding:
                    expected.append((self.binding_path, 200))
                self.assertEqual(self.reads, expected, "retired source continued an additional read")
                self.durable_unchanged()
                # A fresh explicit current button may still open its exact
                # unread source, using the existing two reads, no writes.
                self.b.act(self.alert_button + ".click()")
                ident = self.source["message_id"]
                self.b.expect(f"window.jumpSettled===2&&active==='{self.a}'&&"
                              f"document.activeElement.dataset.messageId==='{ident}'&&"
                              "document.querySelector('#notice').textContent==='已回到原对话。通知仍未读。'",
                              "new same-service explicit alert source did not open")
                self.assertEqual(self.reads, expected + [(self.history_path,200), (self.binding_path,200)])
                self.b.act(f"document.querySelector('#threads button[data-thread-id=\"{self.b_thread}\"]').click()")
                self.sibling_unchanged()
            finally:
                self.release_read.set()
        self.durable_unchanged()

    def test_retired_history_reply_cannot_restart_alert_binding_after_aba(self):
        self.run_case(False)

    def test_retired_binding_reply_cannot_open_source_after_aba(self):
        self.run_case(True)


if __name__ == "__main__":
    private_display()
    cases = [name for name in AlertHistoryGeneration.__dict__ if name.startswith("test_")]
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(AlertHistoryGeneration(n) for n in cases)).wasSuccessful())
