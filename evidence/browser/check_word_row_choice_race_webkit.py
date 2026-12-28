"""Independent ordinary WebKit coverage for switching between mixed source types.

Run in the existing private WebKit fixture only. Its Word original is generated
by the installed pinned stock writer; no downloaded documents or model.
"""
from base64 import b64encode
from contextlib import closing
import json
import sqlite3
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_attachment_typed_field import txt, src, book, cols
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table

Q = "逐份列出这三份附件中「箱号」、「库位」和「签收」的原文值"
GROUPS = ((("字段", "值"), ("旧箱号", "WD-592"), ("箱号", "WD-592"),
           ("库位", "内仓"), ("签收", "甲"), ("签收", "乙")),)
DRAFT = "没发的另一条\n继续写"
WORD = "document.querySelector('#linkedTaskList [data-inline-word-open]')"
EXCEL = "document.querySelector('#linkedTaskList [data-inline-xlsx-open]')"
VALUE = "document.querySelector('#linkedTaskList .inline-xlsx-value')"
STATUS = "document.querySelector('#linkedTaskList .inline-xlsx-status')"
PANEL = "document.querySelector('#linkedTaskList .inline-xlsx-preview')"


class CrossFormatRowChoice(TestCase):
    setUp = Harness.setUp
    choose = Harness.choose
    poll = Harness.poll
    held = Harness.held

    def test_late_word_after_excel_then_failed_row_then_sibling_changed(self):
        self.assertTrue(DOCX_AVAILABLE, "private fixture requires already-installed python-docx 1.2.0")
        word = stock_table(*GROUPS)
        items = (txt("箱号：TX-345\n库位：前台\n签收：丙", name="独立归档.txt"),
                 src("现场清点.docx", word),
                 book(cols(4, "箱号", "XL-213"), cols(12, "库位", "东侧"), cols(14, "签收", "丁")))
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        thread = self.api.request(BASE+"/threads", {"title": "收货复核"})["id"]
        self.poll(); self.choose(thread)
        originals = [[name,b64encode(data).decode()] for name,data,_ in items]
        self.b.act("(()=>{const transfer=new DataTransfer();for(const [n,s] of "+json.dumps(originals)+
            "){transfer.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
            "$('prompt').value="+json.dumps(Q)+";filePickerThread=active;"
            "$('chatFilePicker').files=transfer.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","stock source files not staged as one task")
        self.b.act("$('send').click()")
        self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('完整字段 2/3')","fresh partial fixture report not available")
        t, = self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"]
        task = t["task_id"]; row = "/api/tasks/"+task+"/sources/1/row"; cell = "/api/tasks/"+task+"/sources/2/cell"
        self.b.expect(WORD+"?.textContent.includes('箱号')&&"+EXCEL+"?.textContent.includes('B4')",
                      "genuine Web report has no paired Word row and spreadsheet choice")
        held, release, sent = Event(), Event(), Event()
        mode = "slow"; seen = []
        original = Handler.reply
        def observe(h, code, body, html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                seen.append((h.path,code))
                if h.path == row and code==200:
                    if mode=="slow":
                        held.set()
                        if not release.wait(12): raise AssertionError("source not released")
                        try: return original(h,code,body,html)
                        finally: sent.set()
                    if mode=="wrong-row":
                        body = {**body,"word_table_locator":{**body["word_table_locator"],"row":2}}
            return original(h,code,body,html)
        with patch.object(Handler,"reply",observe):
            try:
                self.b.act("$('prompt').value="+json.dumps(DRAFT)+";$('prompt').setSelectionRange(3,3);"+WORD+".focus()")
                keypress(self.b,0xff0d); self.held(held)
                self.b.act(EXCEL+".focus()"); keypress(self.b,0xff0d)
                self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent==='XL-213'&&document.activeElement==="+VALUE,"newer spreadsheet choice did not win")
                release.set(); self.held(sent)
                self.b.spin(.12)
                self.b.expect(VALUE+".textContent==='XL-213'&&document.activeElement==="+VALUE+
                              "&&"+WORD+".getAttribute('aria-expanded')==='false'&&"+EXCEL+".getAttribute('aria-expanded')==='true'",
                              "late abandoned Word original overrode active spreadsheet cell")
                keypress(self.b,0xff1b)
                self.b.expect(PANEL+".hidden&&"+VALUE+".textContent===''&&document.activeElement==="+EXCEL+
                              "&&$('prompt').value==="+json.dumps(DRAFT)+"&&$('prompt').selectionStart===3",
                              "Escape lost the selected spreadsheet button, draft or caret")
                mode="wrong-row"
                self.b.act(WORD+".focus()"); keypress(self.b,0xff0d)
                self.b.expect(VALUE+".hidden&&"+VALUE+".textContent===''&&"+STATUS+".textContent.includes('无法核对')",
                              "different physical Word row with the same displayed value was accepted")
                mode="normal"
                keypress(self.b,0xff0d)
                self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent.includes('字段：箱号')&&"+
                              VALUE+".textContent.includes('值：WD-592')&&document.activeElement==="+VALUE,
                              "explicit recovery of the exact Word row did not work")
                keypress(self.b,0xff1b)
                self.b.expect(PANEL+".hidden&&document.activeElement==="+WORD,"Word Escape did not restore this exact field button")
                with closing(sqlite3.connect(self.srv.workbench.db_path)) as db, db:
                    db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?", (b"synthetic damaged sibling",task,items[0][0]))
                keypress(self.b,0xff0d)
                self.b.expect(VALUE+".hidden&&"+VALUE+".textContent===''&&"+STATUS+".textContent.includes('无法核对')",
                              "unchanged Word original was displayed after unrelated TXT evidence changed")
                self.b.act("$('prompt').focus();$('prompt').setSelectionRange(3,3)")
                self.poll()
                self.b.expect("!"+WORD+"&&!"+PANEL+"&&document.activeElement===$('prompt')&&$('prompt').value==="+
                              json.dumps(DRAFT)+"&&$('prompt').selectionStart===3","revalidation recreated stale controls or stole current draft")
            finally: release.set()
        self.assertEqual(seen,[(row,200),(cell,200),(row,200),(row,200),(row,409)])
        self.assertEqual(self.srv.assistant.store.history(thread),[])
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="CrossFormatRowChoice")
