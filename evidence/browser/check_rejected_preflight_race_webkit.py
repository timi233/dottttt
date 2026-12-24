"""Synthetic stale-dashboard + slow create + fast preflight rejection.

Run: bash evidence/mobile/run_webkit_relay_draft.sh rejected-preview-race
No real model, user window or Windows timing claim. Uses the existing private
WebKitGTK fixture and the actual Ctrl+Enter path/app HTTP server.
"""
from contextlib import contextmanager
from threading import Event, local
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI, ROOT
from assistant_store import AssistantStore
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler


MESSAGE = "Synthetic preflight rejected"
PROMPT = "Rejected before chat submission"


class SlowRejectedPreview(DashboardPollWebKit):
    def test_old_dashboard_cannot_erase_exact_rejection_after_slow_create(self):
        original_handle, original_tx, original_reply = AssistantAPI.handle, AssistantStore._tx, Handler.reply
        thread = local()
        old_armed, old_held, release_old = Event(), Event(), Event()
        posts, old_snapshots = [], []

        def handle(api, method, path, payload=None):
            ours = api is self.srv.assistant and method == "POST"
            thread.create = ours and path == ROOT + "/threads"
            if ours:
                posts.append((path, payload))
            try:
                if ours and path.endswith("/proposals"):
                    raise ValueError(MESSAGE)
                return original_handle(api, method, path, payload)
            finally:
                thread.create = False

        @contextmanager
        def delayed(store, write=False):
            with original_tx(store, write):
                yield
                if write and getattr(thread, "create", False):
                    # Delay immediately before genuine commit, not product
                    # timeout, browser dispatch or a fake thread receipt.
                    sleep(4.6)

        def hold_old(handler, status, body, html=False):
            if (handler.server is self.srv and handler.command == "GET" and handler.path == ROOT
                    and old_armed.is_set()):
                old_armed.clear()
                old_snapshots.append((status, tuple(body["threads"])))
                old_held.set()
                if not release_old.wait(20):
                    raise AssertionError("old dashboard control not released")
            return original_reply(handler, status, body, html)

        with (patch.object(AssistantAPI, "handle", handle),
              patch.object(AssistantStore, "_tx", delayed),
              patch.object(Handler, "reply", hold_old)):
            old_armed.set()
            self.b.act("window.testPoll().then(()=>window.fixtureOldFinished=true)")
            try:
                self.held(old_held)
                self.assertEqual(old_snapshots, [(200, ())])
                self.b.act("""
                    (()=>{
                      const stamp=window.fixturePreview={start:null,rejected:null};
                      document.addEventListener('keydown', ev=>{
                        if(ev.ctrlKey&&ev.key==='Enter'&&ev.target.id==='prompt')stamp.start=performance.now();
                      },true);
                      const notice=document.querySelector('#proposalNotice');
                      new MutationObserver(()=>{
                        if(stamp.start!==null&&stamp.rejected===null&&notice.textContent.includes('Synthetic preflight rejected'))
                         stamp.rejected=performance.now()-stamp.start;
                      }).observe(notice,{childList:true,characterData:true,subtree:true});
                      const p=document.querySelector('#prompt');p.value='Rejected before chat submission';p.focus();
                    })();
                """)
                self.b.expect("document.activeElement.id==='prompt'&&window.fixturePreview", "stock composer focus")
                started = monotonic()
                ctrl_enter(self.b.view)
                # Exact visible outcome and safety invariants. Retain 5s from
                # actual keyboard event to rejection DOM, regardless of probe
                # polling granularity.
                condition = (
                    "document.querySelector('#proposalNotice').textContent.includes('Synthetic preflight rejected')"
                    " && !document.querySelector('#proposalHelp').hidden"
                    " && !document.querySelector('#send').disabled"
                    " && document.querySelector('#prompt').value==='Rejected before chat submission'"
                    " && document.querySelector('#chatTitle').textContent==='Rejected before chat submission'"
                    " && document.querySelector('#messages').textContent.trim()==='会话已就绪。发送第一条消息即可开始。'"
                )
                self.b.expect(condition, "no rejected preflight or draft changed")
                elapsed = monotonic() - started
                self.b.expect("window.fixturePreview.rejected!==null&&window.fixturePreview.rejected<=5000",
                              "DOM rejection too late at original 5s gate")
                self.assertEqual(len(posts), 2)
                [thread_row] = self.api.request(ROOT)["threads"]
                self.assertRegex(thread_row["id"], r"^[a-f0-9]{32}$")
                condition += (" && document.querySelector('#threads button[aria-current=true]')?.dataset.threadId==='"
                              + thread_row["id"] + "'")
                self.b.expect(condition, "new composer is not bound to the actual created thread")
                self.b.expect("!window.fixtureOldFinished", "old dashboard unexpectedly released")
                release_old.set()
                self.b.expect("window.fixtureOldFinished===true && (" + condition + ")",
                              "old dashboard overwrote exact rejection or composer")
                # A new successful read must likewise not clear rejection.
                self.b.act("window.testPoll().then(()=>window.fixtureFreshFinished=true)")
                self.b.expect("window.fixtureFreshFinished===true && (" + condition + ")",
                              "fresh dashboard overwrote exact rejection or composer")
            finally:
                release_old.set()
        [created, rejected] = posts
        self.assertEqual(created, (ROOT + "/threads", {"title": PROMPT}))
        [row] = self.api.request(ROOT)["threads"]
        path = ROOT + "/threads/" + row["id"]
        self.assertEqual(rejected[0], path + "/proposals")
        self.assertEqual(rejected[1]["text"], PROMPT)
        self.assertEqual(self.api.request(path)["messages"], [])
        self.assertEqual(self.api.request(path + "/proposals")["proposals"], [])
        self.assertFalse(self.turns)
        print(f"Linux synthetic 4.6s create COMMIT: correct rejection after {elapsed:.3f}s; "
              "old/fresh dashboards preserve it, exactly 1 create + 1 rejected proposal, 0 chat writes.")


if __name__ == "__main__":
    private_display()
    suite = unittest.TestSuite([SlowRejectedPreview("test_old_dashboard_cannot_erase_exact_rejection_after_slow_create")])
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
