"""Only new ordinary single-memory draft identity cases; no model or external traffic."""
import socket
import unittest
from unittest.mock import patch

from evidence.browser.check_memory_create_once_webkit import MemoryCreate, ONCE, ROUTE, TEXT, private_display
from server import Handler


class MemoryReconcileIdentity(MemoryCreate):
    def reconcile_note(self,mode):
        # Ordinary create commits to the private SQLite store, but its reply is
        # lost. Only the exact row GET may settle it; matching bytes alone do
        # not mean a new draft belongs to that old request.
        self.fill();posts=[];gets=[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.path==ONCE and handler.command=="POST" and status==200:
                posts.append(body);handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
            if handler.server is self.srv and handler.command=="GET" and handler.path.startswith(ROUTE+"/"):
                gets.append(handler.path)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('记忆保存未确认')&&"
                          "!document.querySelector('#memForm button').disabled","lost create not shown")
            [row]=posts
            if mode=="reloaded":
                self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
                self.b.expect("window.testPoll&&!document.querySelector('#memoryReviewPending').hidden",
                              "same-tab pending receipt not restored")
                self.fields("")
                self.fill()
            elif mode=="reentered":
                self.fill("");self.fill()
            if mode!="unchanged":
                self.b.act("document.querySelector('#memText').setSelectionRange(3,7,'backward')")
            self.check()
            self.b.expect("document.querySelector('#memoryReviewPending').hidden&&"
                          "document.querySelector('#notice').textContent.includes('已核对：原编号')",
                          "current original not verified")
            self.assertEqual(posts,[row]);self.assertEqual(gets,[ROUTE+"/"+row["id"]])
            self.assertEqual(self.srv.assistant.store.memory(),[row])
            self.fields("" if mode=="unchanged" else TEXT)
            if mode!="unchanged":
                self.b.expect("document.querySelector('#notice').textContent.includes('尚未保存')&&"
                              "document.querySelector('#memText').selectionStart===3&&"
                              "document.querySelector('#memText').selectionEnd===7&&"
                              "document.querySelector('#memText').selectionDirection==='backward'",
                              "new independent note or correction range not retained")

    def test_same_text_reentry_survives_old_receipt(self):
        self.reconcile_note("reentered")

    def test_same_text_new_page_survives_old_receipt(self):
        self.reconcile_note("reloaded")

    def test_unchanged_original_clears_on_exact_receipt(self):
        self.reconcile_note("unchanged")


if __name__=="__main__":
    private_display()
    names=("test_same_text_reentry_survives_old_receipt",
           "test_same_text_new_page_survives_old_receipt",
           "test_unchanged_original_clears_on_exact_receipt")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(MemoryReconcileIdentity(name) for name in names)).wasSuccessful())
