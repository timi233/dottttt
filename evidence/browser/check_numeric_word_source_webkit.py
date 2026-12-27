"""Actual selected numeric Word table source, no implicit read or guessed row."""
from contextlib import closing
from base64 import b64encode
import json
import sqlite3
from time import monotonic,sleep
from unittest import TestCase,main,skipUnless
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_mixed_numeric_word_source import COUNT,QUOTE,material,NAME
from test_word_table_offline_field import DOCX_AVAILABLE


@skipUnless(DOCX_AVAILABLE,"stock Word writer unavailable")
class NumericWordBrowser(TestCase):
    setUp=dashboard.DashboardPollWebKit.setUp

    def make(self,q,field):
        rows,value=material(field)
        thread=self.api.request(BASE+"/threads",{"title":"同名数字任务"})["id"]
        rid=uuid4().hex
        files=[{"filename":n,"sha256":d} for n,_,d in rows]
        task=self.api.request(BASE+"/threads/"+thread+"/attachment-batches",{"request_id":rid,
                "instruction":q,"files":files,"expected":len(rows)},source_preview=True)["batch_id"]
        path="/api/tasks/"+task
        for i,(n,raw,_) in enumerate(rows):
            self.api.request(path+"/files",{"event_id":f"{rid}:{i}","filename":n,
                             "data":b64encode(raw).decode()},source_preview=True)
        deadline=monotonic()+5
        while monotonic()<deadline:
            result=self.api.request(path)
            if result["state"] in ("complete","failed"):
                break
            sleep(.02)
        self.assertEqual((result["state"],result["result"]["mode"]),("complete","literal-fields"))
        return task,value,rows

    def test_numeric_table_selection_exact_and_wrong_location_not_rendered(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("local only")))
        cases=[self.make(q,f) for q,f in ((COUNT,"设备数量"),(QUOTE,"报价"))]
        records=[];bad=False
        original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                records.append((h.path,status))
                if bad and status==200 and body.get("kind")=="word_table":
                    loc={**body["word_table_locator"],"row":2}
                    # Deliberately keep one same-value row but different
                    # physical source; schema alone cannot detect this.
                    body={**body,"word_table_locator":loc,
                          "text":body["text"].replace("第 3 行","第 2 行")}
            return original(h,status,body,html)
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            before=db.execute("SELECT * FROM workbench_tasks ORDER BY id").fetchall()
            original_rows=db.execute("SELECT * FROM files ORDER BY seq").fetchall()
        with patch.object(Handler,"reply",reply):
            for (task,value,_),field in zip(cases,("设备数量","报价")):
                if field=="设备数量":
                    self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={task}")
                else:
                    self.b.act("document.querySelector("+json.dumps(f'#list [data-task-id="{task}"] button')+").click()")
                self.b.expect(f"selected==='{task}'&&!el('result').hidden&&document.querySelectorAll('#sources button').length===3",
                              "exact result unavailable")
                self.b.act("el('hashes').open=true;window.wordTrigger=el('sources').querySelectorAll('button')[1];wordTrigger.focus()")
                self.assertEqual(len(records),2*int(field=="报价"))
                press_return(self.b.view)
                expected=f"正文第 2 张表，第 3 行（字段第 1 列 / 值第 2 列）\n字段：{field}\n值：{value}"
                self.b.expect("!el('sourceBody').hidden&&el('sourceBody').textContent==="+json.dumps(expected)+
                              "&&document.activeElement.id==='sourceBody'&&el('sourceFindForm').hidden&&"
                              "!el('sourcePreview').textContent.includes('NEVER-SHOW')","exact word table row not visible")
                keypress(self.b,0xff1b)
                self.b.expect("el('sourcePreview').hidden&&el('sourceBody').textContent===''&&document.activeElement===wordTrigger",
                              "source close lost focus or exposed stale row")
                bad=True
                press_return(self.b.view)
                self.b.expect("el('sourceBody').hidden&&el('sourceStatus').textContent.includes('无法核对')",
                              "same field/value at wrong row escaped correlation")
                bad=False
        self.assertEqual(records,[(f"/api/tasks/{c[0]}/sources/1",200) for c in cases for _ in range(2)])
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT * FROM workbench_tasks ORDER BY id").fetchall(),before)
            self.assertEqual(db.execute("SELECT * FROM files ORDER BY seq").fetchall(),original_rows)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(defaultTest="NumericWordBrowser")
