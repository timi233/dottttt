"""A batch cannot silently start with only the files received before the last selection."""
from base64 import b64encode
from contextlib import closing
import sqlite3
from unittest import TestCase, main
from unittest.mock import patch

from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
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

    def test_add_the_same_name_second_file_before_processing(self):
        self.scenario(False)

    def test_lost_receipt_demands_readback_not_discard_or_early_start(self):
        self.scenario(lost=True)

    def test_explicitly_clear_unadded_pick_and_process_only_received_file(self):
        self.scenario(True)


if __name__ == "__main__":
    private_display()
    main(defaultTest="UnaddedPick", verbosity=2)
