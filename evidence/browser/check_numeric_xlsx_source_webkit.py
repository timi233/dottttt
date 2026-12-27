"""Real private WebKit: click only the numeric report's exact cited workbook value."""
from base64 import b64encode
from contextlib import closing
import json
import sqlite3
from time import monotonic,sleep
from unittest import TestCase,main
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_mixed_numeric_xlsx_source import COUNT,QUOTE,material


class NumericXlsxBrowser(TestCase):
    setUp=dashboard.DashboardPollWebKit.setUp

    def make(self,q,field,typed=False):
        rows,value=material(field,typed=typed)
        thread=self.api.request(BASE+"/threads",{"title":"同名计价任务"})["id"]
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

    def test_one_explicit_cell_exact_value_and_mismatched_response_rejected(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("local only")))
        cases=[self.make(COUNT,"设备数量",True),self.make(QUOTE,"报价")]
        seen=[];bad=False
        original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and h.command=="POST" and "WebKit" in h.headers.get("User-Agent",""):
                seen.append((h.path,status))
                if bad and status==200 and body.get("kind")=="xlsx-cell":
                    body={**body,"value":"UNRELATED-RAW"}
            return original(h,status,body,html)
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            before=db.execute("SELECT * FROM workbench_tasks ORDER BY id").fetchall()
            files=db.execute("SELECT * FROM files ORDER BY seq").fetchall()
        with patch.object(Handler,"reply",reply):
            for i,(task,value,_) in enumerate(cases):
                if i==0:
                    self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={task}")
                else:
                    self.b.act("document.querySelector("+json.dumps(f'#list [data-task-id="{task}"] button')+").click()")
                self.b.expect(f"selected==='{task}'&&!el('result').hidden&&document.querySelectorAll('#sources li').length===3&&"+
                              "el('sources').querySelector('[aria-label=\"核对引用值：附件 3 · 记录!B13\"]')",
                              "exact value action missing")
                self.b.act("el('hashes').open=true;window.cellTrigger=el('sources').querySelector('[aria-label=\"核对引用值：附件 3 · 记录!B13\"]');cellTrigger.focus()")
                self.assertEqual(len(seen),i*2)
                press_return(self.b.view)
                self.b.expect("!el('sourceBody').hidden&&el('sourceBody').textContent==="+json.dumps(value)+
                              "&&el('sourceStatus').textContent.includes('记录!B13')&&document.activeElement.id==='sourceBody'",
                              "physical cited cell not shown")
                keypress(self.b,0xff1b)
                self.b.expect("el('sourcePreview').hidden&&el('sourceBody').textContent===''&&document.activeElement===cellTrigger",
                              "closing cited value left stale text or focus")
                bad=True
                press_return(self.b.view)
                self.b.expect("el('sourceBody').hidden&&el('sourceStatus').textContent.includes('无法核对')",
                              "different value at same cell escaped exact correlation")
                bad=False
            self.assertEqual(seen,[(f"/api/tasks/{case[0]}/sources/2/cell",200) for case in cases for _ in range(2)])
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT * FROM workbench_tasks ORDER BY id").fetchall(),before)
            self.assertEqual(db.execute("SELECT * FROM files ORDER BY seq").fetchall(),files)
        model.assert_not_called()


    def test_visible_cell_retires_on_real_nonselected_original_damage(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("local only")))
        task,value,rows=self.make(COUNT,"设备数量",True)
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={task}")
        self.b.expect(f"selected==='{task}'&&!el('result').hidden&&"+
                      "el('sources').querySelector('[aria-label=\"核对引用值：附件 3 · 记录!B13\"]')",
                      "exact count source affordance missing")
        self.b.act("el('hashes').open=true;el('sources').querySelector('[aria-label=\"核对引用值：附件 3 · 记录!B13\"]').focus()")
        press_return(self.b.view)
        self.b.expect("!el('sourceBody').hidden&&el('sourceBody').textContent==="+json.dumps(value),
                      "fresh exact value missing")
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                       (b"damaged synthetic txt",task,rows[0][0]))
            db.commit()
        # Actual periodic task refresh (2.5 s), no forced API re-read or mocked result.
        self.b.expect("el('sourcePreview').hidden&&el('sourceBody').textContent===''&&"+
                      "!el('sources').querySelector('[aria-label=\"核对引用值：附件 3 · 记录!B13\"]')",
                      "stale value/action survived failed whole-batch proof")
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(defaultTest="NumericXlsxBrowser")
