"""Real ordinary Web history reads and service lifecycle; no model or remote device."""

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class HistorySelectionEpoch(dashboard.DashboardPollWebKit):
    def poll(self):
        self.b.act("window.pollDone=false;window.testPoll().then(()=>window.pollDone=true)")
        self.b.expect("window.pollDone", "overview poll not settled")

    def seed(self):
        self.old = self.srv.assistant
        self.old_epoch = self.old._memory_create_epoch
        self.a, self.b_id = (self.api.request(BASE + "/threads", {"title": "合成同名项目"})["id"]
                              for _ in range(2))
        self.path = BASE + "/threads/" + self.a
        self.api.request(self.path, {"text": "原服务的合成历史"})
        self.api.request(BASE + "/threads/" + self.b_id, {"text": "另一会话的合成记录"})
        clone_path = Path(self.enterContext(TemporaryDirectory())) / "snapshot.sqlite"
        with self.old.store._lock, closing(sqlite3.connect(clone_path)) as copied:
            self.old.store._db.backup(copied)
        clone = AssistantStore(str(clone_path))
        self.addCleanup(clone.close)
        self.addCleanup(setattr, self.srv, "assistant", self.old)
        self.new = AssistantAPI(clone, actions=None, file_watch=None)
        self.assertNotEqual(self.old_epoch, self.new._memory_create_epoch)
        self.srv.assistant = self.new
        try:
            self.api.request(self.path, {"text": "仅当前副本的合成历史"})
        finally:
            self.srv.assistant = self.old
        self.old_rows = self.old.store.history(self.a)
        self.new_rows = self.new.store.history(self.a)
        self.poll()
        self.b.expect("state.threads.length===2", "same-title catalogue missing")
        self.b.act(self.button(self.b_id) + ".click()")
        self.b.expect("document.querySelector('#messages .human p')?.textContent==='另一会话的合成记录'",
                      "sibling not initially selected")
        self.b.act("window.selectDone=0;{const run=select;select=async(...args)=>{"
                   "try{return await run(...args)}finally{++window.selectDone}}}")

    def button(self, ident):
        return f"document.querySelector('#threads [data-thread-id=\"{ident}\"]')"

    @contextmanager
    def observe(self, hold_one=False):
        held, release = Event(), Event()
        hits = []
        original = Handler.reply

        def reply(handler, status, body, html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent", ""):
                hits.append((handler.command, handler.path))
                if hold_one and not held.is_set() and handler.command == "GET" and handler.path == self.path:
                    held.set()
                    if not release.wait(15):
                        raise AssertionError("old real history read was not released")
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", reply):
            try:
                yield held, release, hits
            finally:
                release.set()
        self.assertFalse([h for h in hits if h[0] == "POST"], "history navigation must not post")
        self.assertEqual(self.old.store.history(self.a), self.old_rows)
        self.assertEqual(self.new.store.history(self.a), self.new_rows)

    def enter_draft(self):
        self.b.act("const e=document.querySelector('#prompt');e.value='未发送的合成草稿';"
                   "e.dispatchEvent(new Event('input',{bubbles:true}));e.focus();e.setSelectionRange(3,3)")
        self.draft_intact()

    def draft_intact(self):
        self.b.expect("document.querySelector('#prompt').value==='未发送的合成草稿'&&"
                      "document.activeElement.id==='prompt'&&document.querySelector('#prompt').selectionStart===3",
                      "scope change lost draft, caret or focus")

    def change(self, service):
        self.srv.assistant = service
        self.poll()
        self.b.expect(f"state.memory_create_epoch==='{service._memory_create_epoch}'&&active==='{self.a}'",
                      "new real service not observed on same active ID")

    def no_automatic_history(self, hits):
        self.assertEqual([h for h in hits if h[0] == "GET" and h[1] == self.path],
                         [("GET", self.path)], "observed scope change must not automatically read private history")

    def stale_warning(self):
        self.b.expect("document.querySelector('#historySyncStatus').textContent.includes('重新选择')",
                      "no actionable history service-change warning")

    def late_selection(self, back_to_old):
        self.seed()
        with self.observe(hold_one=True) as (held, release, hits):
            self.b.act(self.button(self.a) + ".click()")
            self.held(held)
            self.enter_draft()
            self.change(self.new)
            if back_to_old:
                self.change(self.old)
            release.set()
            self.b.expect("window.selectDone===1", "old real selection read did not settle")
            self.draft_intact()
            self.no_automatic_history(hits)
            # Baseline actually draws the held older document under the newly
            # observed service (or after an observed A/B/A). Test the outcome,
            # not a timeout, before checking the recovery affordance.
            try:
                self.b.expect("document.querySelectorAll('#messages .bubble').length===0",
                              "retired initial history painted after a service lifetime change")
            except AssertionError:
                self.b.expect("document.querySelector('#messages .human p')?.textContent==='原服务的合成历史'",
                              "failure did not demonstrate the actual old history repaint")
                self.fail("retired initial service history was actually painted under the later lifetime")
            self.stale_warning()
            self.b.act("window.manualDone=false;refreshVisibleLists(true).then(()=>window.manualDone=true)")
            self.b.expect("window.manualDone", "explicit check did not settle")
            self.stale_warning()
            self.no_automatic_history(hits)
            # A new, explicit catalogue selection is allowed; the same page
            # draft must remain in the box, not be resent or rewritten.
            self.b.act(self.button(self.a) + ".click()")
            expected = 1 if back_to_old else 2
            self.b.expect(f"window.selectDone===2&&document.querySelectorAll('#messages .human').length==={expected}&&"
                          "!document.querySelector('#historySyncStatus').textContent",
                          "fresh explicit selection failed to reopen current history")
            self.draft_intact()
            self.assertEqual([h for h in hits if h[0] == "GET" and h[1] == self.path],
                             [("GET", self.path)] * 2)
            self.b.expect("document.querySelector('#messages .human p')?.textContent==='原服务的合成历史'",
                          "exact current selection did not open expected row")
            if not back_to_old:
                self.b.expect("document.querySelectorAll('#messages .human p')[1]?.textContent==='仅当前副本的合成历史'",
                              "new explicit current history not opened")

    def test_late_initial_history_rejected_after_new_service(self):
        self.late_selection(False)

    def test_late_initial_history_rejected_after_observed_epoch_aba(self):
        self.late_selection(True)

    def test_previously_displayed_history_remains_read_only_until_reselected_after_aba(self):
        self.seed()
        self.b.act(self.button(self.a) + ".click()")
        self.b.expect("window.selectDone===1&&document.querySelectorAll('#messages .human').length===1",
                      "initial exact history missing")
        self.enter_draft()
        self.b.act("window.oldBubble=document.querySelector('#messages .human')")
        with self.observe() as (_, _, hits):
            self.change(self.new)
            self.change(self.old)
            self.b.expect("window.oldBubble.isConnected", "already displayed old history should remain readable")
            self.draft_intact()
            # The original service is back; a fresh append is available. An
            # old observation is not a new history authority merely because
            # the epoch value coincides with its old value again.
            self.api.request(self.path, {"text": "原服务返回后的合成新增"})
            self.old_rows = self.old.store.history(self.a)
            self.poll()
            try:
                self.b.expect("document.querySelectorAll('#messages .human').length===1&&window.oldBubble.isConnected",
                              "old history observation revived after ABA")
            except AssertionError:
                self.b.expect("document.querySelectorAll('#messages .human p')[1]?.textContent==='原服务返回后的合成新增'",
                              "failure did not demonstrate the old observation actually revived")
                self.fail("old view actually read and appended a new message after observed ABA")
            self.stale_warning()
            self.assertFalse([h for h in hits if h[0] == "GET" and h[1] in
                              (self.path, self.path + "/history-head")])
            self.draft_intact()
            self.b.act(self.button(self.a) + ".click()")
            self.b.expect("window.selectDone===2&&document.querySelectorAll('#messages .human').length===2&&"
                          "document.querySelectorAll('#messages .human p')[1]?.textContent==='原服务返回后的合成新增'",
                          "explicit fresh selection did not restore current history")
            self.draft_intact()


if __name__ == "__main__":
    private_display()
    cases = [name for name in HistorySelectionEpoch.__dict__ if name.startswith("test_")]
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite(HistorySelectionEpoch(n) for n in cases)).wasSuccessful())
