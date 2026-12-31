"""A batch cannot silently start with only the files received before the last selection."""
from base64 import b64encode
from contextlib import closing
import json
import sqlite3
from unittest import TestCase, main
from unittest.mock import patch

from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.check_task_link_receipt_webkit import press_return
from server import Handler


class UnaddedPick(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def scenario(self, discard=False, lost=False):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        key = self.api.request("/api/tasks", {"instruction": "查原文字段：标记", "expected": None})["batch_id"]
        path = "/api/tasks/"+key
        first, second = "标记：甲".encode(), "标记：乙".encode()
        self.api.request(path+"/files", {"filename":"原件.txt", "event_id":"first-synthetic",
                                         "data":b64encode(first).decode()})
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={key}")
        self.b.expect("el('counts').textContent==='已就绪 1 / 手动收齐'&&!el('start').disabled", "first original not ready")
        with self.observe() as traffic:
            self.b.act("""const transfer=new DataTransfer();transfer.items.add(new File(['标记：乙'],'原件.txt'));
                window.reads=0;const read=File.prototype.arrayBuffer;
                File.prototype.arrayBuffer=function(){++window.reads;return read.call(this)};
                el('picker').files=transfer.files;el('picker').dispatchEvent(new Event('change'));el('start').click()""")
            self.b.expect("!busy", "attempted start did not settle")
            self.assertEqual(self.api.request(path)["state"], "collecting",
                             "start sealed the task with only the previously received original")
            self.b.expect("el('start').disabled&&!el('pickBeforeStart').hidden&&window.reads===0",
                          "pending file is not identified before processing")
            self.assertEqual([url for method,url,_ in traffic if method=="POST"], [])
            if discard:
                self.b.act("el('dropUnadded').click()")
                self.b.expect("!el('picker').files.length&&!el('start').disabled&&window.reads===0&&"
                              "document.activeElement===el('picker')", "local clear did not return to the chooser")
            else:
                if lost:
                    original = Handler.reply

                    def lose_receipt(handler, status, body, *args, **kwargs):
                        if (handler.server is self.srv and handler.command == "POST"
                                and handler.path == path+"/files" and status == 200):
                            return original(handler, 503, {"error": "本次回执不可用。"}, *args, **kwargs)
                        return original(handler, status, body, *args, **kwargs)

                    with patch.object(Handler, "reply", lose_receipt):
                        self.b.act("el('upload').click()")
                        self.b.expect("!busy&&el('upload').textContent==='核对并补齐所选文件'&&"
                                      "el('start').disabled&&el('dropUnadded').hidden&&"
                                      "el('pickBeforeStart').textContent.includes('收件状态还没核对')",
                                      "ambiguous write incorrectly offered a local discard or start")
                    self.b.act("el('start').click();el('upload').click()")
                else:
                    self.b.act("el('upload').click()")
                self.b.expect("!busy&&!el('start').disabled&&window.reads===1&&"
                              "el('counts').textContent==='已就绪 2 / 手动收齐'", "second file not acknowledged")
            self.b.act("el('start').click()")
            self.b.expect("!busy&&el('state').textContent==='已完成'", "explicit start did not finish")
            self.assertEqual([url for method,url,_ in traffic if method=="POST"],
                             [path+"/start"] if discard else [path+"/files",path+"/start"])
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT content FROM files WHERE batch_id=? ORDER BY seq",(key,)).fetchall(),
                             [(first,)] if discard else [(first,),(second,)])
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE batch_id=?", (key,)).fetchone(), (1,))
        model.assert_not_called()

    def interrupted_selection(self, switch):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        def create():
            return self.api.request("/api/tasks", {"instruction":"查原文字段：标记","expected":None})["batch_id"]
        key, sibling = create(), create()
        path = "/api/tasks/"+key
        labels = ["标记：甲", "标记：乙", "标记：丙"]
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={key}")
        self.b.expect("el('counts').textContent==='已就绪 0 / 手动收齐'&&el('list').children.length===2",
                      "two same-title tasks were not ready")
        with self.observe() as traffic:
            # The user's second file committed, but its response was lost; the
            # third original has not even been read. Keep all three names equal.
            original = Handler.reply
            def lose_second(handler, status, body, *args, **kwargs):
                if (handler.server is self.srv and handler.command=="POST" and handler.path==path+"/files"
                        and status==200 and body.get("ready")==2):
                    return original(handler,503,{"error":"第二份回执暂不可用。"},*args,**kwargs)
                return original(handler,status,body,*args,**kwargs)
            with patch.object(Handler,"reply",lose_second):
                self.b.act("window.row=id=>document.querySelector('[data-task-id=\"'+id+'\"] button');"
                           "window.reads=0;const read=File.prototype.arrayBuffer;File.prototype.arrayBuffer=function(){"
                           "++reads;return read.call(this)};const dt=new DataTransfer();for(const data of "+
                           json.dumps(labels)+")dt.items.add(new File([data],'同名.txt'));el('picker').files=dt.files;"
                           "el('picker').dispatchEvent(new Event('change'));el('upload').click()")
                self.b.expect("!busy&&reads===2&&el('notice').textContent.includes('暂不可用')&&"
                              "el('start').disabled&&el('upload').textContent==='核对并补齐所选文件'",
                              "lost receipt did not leave an interrupted manual batch")
            self.assertEqual(self.api.request(path)["ready"],2)
            self.b.act("const button=row("+json.dumps(sibling if switch else key)+");"
                       "button.addEventListener('click',()=>window.recordOpened=true,{once:true});button.focus()")
            press_return(self.b.view)
            self.b.expect("window.recordOpened===true","record was not activated with the keyboard")
            if switch:
                self.b.expect("selected==="+json.dumps(sibling)+"&&!el('picker').files.length&&"
                              "el('upload').textContent==='添加所选文件'&&el('start').disabled&&reads===2",
                              "a different task inherited the interrupted picker")
                self.b.act("row("+json.dumps(key)+").click()")
                self.b.expect("!el('picker').files.length&&el('upload').textContent==='添加所选文件'",
                              "switching back silently restored another page-local selection")
                self.assertEqual([url for method,url,_ in traffic if method=="POST"],[path+"/files"]*2)
                self.assertEqual(self.api.request(path)["state"],"collecting")
                self.assertEqual(self.api.request("/api/tasks/"+sibling)["files"],[])
            else:
                # Exercise the normal Start button: merely going back to current
                # details must not silently reopen the gate on a partial input set.
                self.b.act("el('start').click()")
                self.b.expect("!busy","start attempt did not settle")
                self.assertEqual(self.api.request(path)["state"],"collecting",
                                 "reopening current record sealed just two of three selected originals")
                self.b.expect("el('picker').files.length===3&&el('start').disabled&&"
                              "el('upload').textContent==='核对并补齐所选文件'&&reads===2",
                              "same-task activation lost original selection or receipt")
                self.assertEqual([url for method,url,_ in traffic if method=="POST"],[path+"/files"]*2)
                self.b.act("el('upload').click()")
                self.b.expect("!busy&&!el('start').disabled&&reads===3&&el('counts').textContent==='已就绪 3 / 手动收齐'",
                              "readback did not resume with only the third original")
                self.b.act("el('start').click()")
                self.b.expect("!busy&&el('state').textContent==='已完成'","full explicit batch did not finish")
                self.assertEqual([url for method,url,_ in traffic if method=="POST"],[path+"/files"]*3+[path+"/start"])
                with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
                    self.assertEqual(db.execute("SELECT content FROM files WHERE batch_id=? ORDER BY seq",(key,)).fetchall(),
                                     [(text.encode(),) for text in labels])
                    self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE batch_id=?", (key,)).fetchone(), (1,))
        model.assert_not_called()

    def test_reopening_current_record_keeps_incomplete_batch_and_receipt(self):
        self.interrupted_selection(False)

    def test_opening_different_same_title_record_clears_incomplete_batch(self):
        self.interrupted_selection(True)

    def test_add_the_same_name_second_file_before_processing(self):
        self.scenario(False)

    def test_lost_receipt_demands_readback_not_discard_or_early_start(self):
        self.scenario(lost=True)

    def test_explicitly_clear_unadded_pick_and_process_only_received_file(self):
        self.scenario(True)


if __name__ == "__main__":
    private_display()
    main(defaultTest="UnaddedPick", verbosity=2)
