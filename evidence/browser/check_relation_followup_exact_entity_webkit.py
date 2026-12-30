"""Pasting the next register ID cannot turn it into the real preceding alias.

Use a private X11 clipboard, three newly generated originals and the actual
ordinary Web service. No human clipboard, provider or installed application.
"""
from contextlib import closing
from ctypes import CDLL, c_char_p, c_int, c_void_p
from http.client import HTTPConnection
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_relation_followup_webkit import (
    RelationFollowupWebKit as Harness, OPEN, ENTITY, SEND, RESULT, QUERY, STATUS, ORIGINAL)
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_attachment_typed_field import book_xml, cols, src, txt
from test_word_table_offline_field import stock_table


def question(entity):
    return f"逐份比较这3份附件中「登记号」为「{entity}」的「架位」原文字面及原始类型"


class ExactEntityClipboard(TestCase):
    setUp = Harness.setUp
    choose = Harness.choose
    poll = Harness.poll
    observe = Harness.observe
    pick = Harness.pick
    assert_single_batch = Harness.assert_single_batch

    def test_explicit_followup_paste_compares_the_whole_identifier_or_none(self):
        private_display()
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline")))
        # A real and different register ID occupies the first 64 UTF-16 units.
        # The complete next ID is 64 Unicode characters, accepted by the existing reader.
        prefix = "档案𠮷-" + "0" * 59
        full = prefix + "乙"
        self.assertEqual((len(full), len(prefix.encode("utf-16-le")) // 2), (64, 64))
        original = "登记甲"
        headers = ("登记号", "架位")
        def rows(value):
            return (headers, (original, "原库位"), (prefix, "前缀库位"), (full, value))
        items = (txt("\r\n".join("\t".join(r) for r in rows("青架")), name="调拨表.txt"),
                 src("复核表.docx", stock_table(rows("松架"))),
                 book_xml("".join(cols(i, *r) for i,r in zip((1,6,9,14),rows("桐架")))))
        owner, sibling = [self.api.request(BASE+"/threads", {"title":"同名档案"})["id"] for _ in range(2)]
        self.poll(); self.choose(owner); self.pick(items)
        self.b.expect("$('chatFiles').children.length===3", "all originals staged")
        self.b.act("$('prompt').value="+json.dumps(question(original))+
                   ";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('send').click()")
        self.b.expect("!sending&&"+ORIGINAL+"?.textContent.includes('原库位')&&"+OPEN,
                      "initial complete register comparison unavailable")
        task, = [r["task_id"] for r in self.api.request(BASE+"/threads/"+owner+"/task-links")["tasks"]]
        path = "/api/tasks/"+task
        def export():
            with closing(HTTPConnection("127.0.0.1", self.api.port, timeout=5)) as c:
                c.request("GET", path+"/result.md")
                r=c.getresponse();self.assertEqual(r.status,200);return r.read()
        initial = export()
        self.assertIn("原库位".encode(),initial)
        with self.observe() as traffic:
            self.b.act(OPEN+".click();window.eid="+ENTITY+";window.pasteEvents=0;"
                       "eid.addEventListener('paste',()=>pasteEvents++);eid.focus()")
            gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
            atom=bind(gdk,"gdk_atom_intern_static_string",c_void_p,c_char_p)(b"CLIPBOARD")
            clip=bind(gtk,"gtk_clipboard_get",c_void_p,c_void_p)(atom)
            put=bind(gtk,"gtk_clipboard_set_text",None,c_void_p,c_char_p,c_int)
            command=bind(CDLL("libwebkit2gtk-4.1.so.0"),"webkit_web_view_execute_editing_command",
                         None,c_void_p,c_char_p)
            def paste(value,n):
                self.b.act("eid.focus();eid.select()")
                put(clip,value.encode(),-1);command(self.b.view,b"Paste")
                self.b.expect(f"pasteEvents==={n}", "actual native paste missing")
            paste(full,1)
            # Explicitly execute the offered query: before the fix this yielded a
            # *successful* verified comparison of the wrong, real prefix row.
            self.b.act(SEND+".click()")
            self.b.expect("!"+RESULT+".hidden", "initial explicit followup never returned")
            self.b.expect("eid.value==="+json.dumps(full)+"&&"+QUERY+".textContent==="+json.dumps(question(full))+
                          "&&"+RESULT+".textContent.includes('青架')&&"+RESULT+".textContent.includes('松架')&&"+
                          RESULT+".textContent.includes('桐架')&&!"+RESULT+".textContent.includes('前缀库位')",
                          "valid pasted entity was truncated to the other real register row")
            self.b.expect("['TXT 第 4 行','正文第 1 张表','实体第 4 行第 1 列','实体 A14 / 值 B14'].every(part=>"+
                          RESULT+".textContent.includes(part))","corrected comparison did not cite the three exact rows")
            # An overlong ordinary ASCII ID cannot be clipped to a valid ID either.
            paste("R"*65,2)
            self.b.expect("eid.value==="+json.dumps(full)+"&&"+SEND+".disabled&&"+QUERY+".textContent===''&&"+
                          RESULT+".hidden&&"+STATUS+".textContent.includes('64')",
                          "overlong identifier offered a comparison using the clipped prefix")
            self.b.act(SEND+".click()")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],
                             [(BASE+f"/threads/{owner}/tasks/{task}/relation-followup",200)])
            # A single-line field must not turn two pasted lines into a real key either.
            paste(prefix+"\n乙",3)
            self.b.expect("eid.value==="+json.dumps(full)+"&&"+SEND+".disabled&&"+STATUS+".textContent.includes('未粘贴')",
                          "multiline paste was converted to a different entity")
            # A fresh, explicit correction may really request the prefix record.
            paste(prefix,4)
            self.b.expect("eid.value==="+json.dumps(prefix)+"&&!"+SEND+".disabled", "valid correction rejected")
            self.b.act(SEND+".click()")
            self.b.expect("!"+RESULT+".hidden&&"+RESULT+".textContent.includes('前缀库位')&&!"+
                          RESULT+".textContent.includes('青架')", "corrected different ID not independent")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],
                             [(BASE+f"/threads/{owner}/tasks/{task}/relation-followup",200)]*2)
        self.assertEqual(export(),initial)
        self.assert_single_batch(owner,sibling,task,items)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__, defaultTest="ExactEntityClipboard",verbosity=2)
