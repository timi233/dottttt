"""A same-tab task link must not leave the preceding batch as the upload destination."""
from contextlib import closing
import json
import sqlite3
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from server import Handler
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display


class WorkbenchFragmentDestination(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_same_tab_link_and_back_never_move_an_original_to_its_sibling(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.srv.server_port)
        a,b = [api.create("核对交接文件", 3)["batch_id"] for _ in range(2)]
        base = f"http://127.0.0.1:{self.srv.server_port}/"
        self.b.navigate(base+"#task="+a)
        self.b.expect(f"selected==='{a}'&&items.length===2&&!el('add').hidden", "first batch unavailable")

        def pick(name, content):
            self.b.act("(()=>{const d=new DataTransfer();d.items.add(new File(["+json.dumps(content)+"],"
                       +json.dumps(name)+"));el('picker').files=d.files;el('picker').dispatchEvent(new Event('change'));})()")

        with self.observe() as traffic:
            pick("草稿.txt","A 的文件，尚未发送")
            # Follow another normal task URL in this same tab. Native fragment navigation does
            # not reload the HTML; the first activation may also be reachable using browser Back.
            self.b.act("window.seenHash=0;window.addEventListener('hashchange',()=>window.seenHash++);"
                       "location.assign("+json.dumps(base+"#task="+b)+")")
            self.b.expect("window.seenHash===1&&location.hash==='#task="+b+"'", "fragment not traversed")
            self.b.act("window.oldPickerCleared=el('picker').files.length===0")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            pick("验收.txt","只交给 B")
            self.b.act("el('upload').click()")
            self.b.expect("!busy&&el('notice').textContent.includes('附件已添加')", "explicit upload did not settle")
            with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
                self.assertEqual(db.execute("SELECT batch_id,filename,content FROM files").fetchall(),
                                 [(b,"验收.txt","只交给 B".encode())], "file committed to the previous task")
            self.b.expect("window.oldPickerCleared", "previous task's unsent selection crossed the navigation")
            self.b.act("history.back()")
            self.b.expect("window.seenHash===2&&location.hash==='#task="+a+"'&&selected==='"+a+"'"
                          "&&el('counts').textContent==='已就绪 0 / 3'", "Back did not restore the empty first batch")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],[("/api/tasks/"+b+"/files",200)])
        self.assertEqual(api.task(a)["files"],[])
        self.assertEqual(api.task(b)["files"][0]["filename"],"验收.txt")
        model.assert_not_called()

    def test_pending_upload_keeps_its_address_and_single_receipt(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.srv.server_port)
        a,b = [api.create("核对交接文件", 3)["batch_id"] for _ in range(2)]
        base = f"http://127.0.0.1:{self.srv.server_port}/"
        self.b.navigate(base+"#task="+a)
        self.b.expect("!el('detail').hidden&&!el('add').hidden&&items.length===2", "source missing")
        held, release = Event(), Event()
        original = Handler.reply

        def after_commit(handler, status, body, html=False):
            if (handler.server is self.srv and handler.path=="/api/tasks/"+a+"/files"
                    and handler.command=="POST" and status==200):
                held.set()
                if not release.wait(15):
                    raise AssertionError("held write receipt was not released")
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", after_commit), self.observe() as traffic:
            try:
                self.b.act("const f=new DataTransfer();f.items.add(new File(['A'],'收件.txt'));"
                           "el('picker').files=f.files;el('upload').click()")
                Harness.held(self,held)
                self.b.act("window.routeSettled=false;addEventListener('hashchange',()=>window.routeSettled=true);"
                           "location.assign("+json.dumps(base+"#task="+b)+")")
                self.b.expect("window.routeSettled&&busy&&location.hash==='#task="+a+"'&&selected==='"+a+"'"
                              "&&el('notice').textContent.includes('未切换任务')",
                              "in-flight receipt lost its actual destination")
            finally:
                release.set()
            self.b.expect("!busy&&el('counts').textContent==='已就绪 1 / 3'", "receipt did not settle on original")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],[("/api/tasks/"+a+"/files",200)])
        self.assertEqual(api.task(b)["files"],[])
        self.assertEqual(api.task(a)["files"][0]["filename"],"收件.txt")
        model.assert_not_called()

    def test_unloaded_record_is_verified_and_missing_link_retires_old_receiver(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.srv.server_port)
        old = api.create("较早的收件目标", 3)["batch_id"]
        for _ in range(100):
            recent = api.create("交接记录", 3)["batch_id"]
        base = f"http://127.0.0.1:{self.srv.server_port}/"
        self.b.navigate(base+"#task="+recent)
        self.b.expect("items.length===100&&!el('detail').hidden&&!items.some(t=>t.batch_id==='"+old+"')",
                      "oldest task was not outside window")
        missing = "f"*32
        with self.observe() as traffic:
            self.b.act("location.assign("+json.dumps(base+"#task="+old)+")")
            self.b.expect("!busy&&selected==='"+old+"'&&!el('detail').hidden"
                          "&&el('instruction').textContent==='较早的收件目标'", "exact old target not verified")
            self.b.act("location.assign("+json.dumps(base+"#task="+missing)+")")
            self.b.expect("!busy&&!selected&&!location.hash&&el('detail').hidden"
                          "&&el('notice').textContent.includes('找不到')", "missing link left the old receiver live")
            self.assertIn(("GET","/api/tasks/"+old,200),traffic)
            self.assertIn(("GET","/api/tasks/"+missing,404),traffic)
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM files").fetchone(),(0,))
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="WorkbenchFragmentDestination", verbosity=2)
