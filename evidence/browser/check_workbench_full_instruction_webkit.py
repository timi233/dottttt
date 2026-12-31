"""An attachment batch must persist the entire instruction, including its final exception."""
from contextlib import closing
from ctypes import CDLL, c_char_p, c_int, c_void_p
import json
import sqlite3
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class WorkbenchFullInstruction(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_pasted_appendix_keeps_final_exception_or_creates_nothing(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.srv.server_port)
        base = f"http://127.0.0.1:{self.srv.server_port}/"
        header = "核对两份清单中的资料，按下列目录整理：\n"
        line = "𠮷田 / 已确认的展品说明。\n"
        appendix = (line * 600)[:8192 - len(header) - len("只归档，不发送。")]
        full = header + appendix + "只归档，不发送。"
        self.assertEqual(len(full), 8192)
        self.b.navigate(base)
        self.b.expect("!el('compose').hidden&&!el('create').disabled", "ordinary task editor not ready")
        self.b.act("window.editCount=0;el('prompt').addEventListener('input',()=>++window.editCount);el('count').value='2'")
        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        atom = bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD")
        clip = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(atom)
        put = bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)
        edit = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
                    None, c_void_p, c_char_p)

        def paste(value, count):
            self.b.act("el('prompt').focus();el('prompt').select()")
            self.b.expect("document.activeElement===el('prompt')", "task composer not focused")
            put(clip, value.encode(), -1)
            edit(self.b.view, b"Paste")
            self.b.expect(f"window.editCount==={count}", "real paste did not edit the field")

        with self.observe() as traffic:
            paste(full, 1)
            self.b.act("el('create').click()")
            self.b.expect("selected&&!el('detail').hidden&&!busy", "explicit create not acknowledged")
            tasks = api.tasks()
            self.assertEqual(len(tasks), 1)
            tid = tasks[0]["batch_id"]
            task = api.task(tid)
            self.assertTrue(task["instruction"] == full,
                            f"stored {len(task['instruction'])} of 8192 code points; final exception lost")
            self.assertEqual((task["expected"], task["state"], task["files"]), (2, "collecting", []))
            self.b.act("el('new').click()")
            paste(full+"续", 2)
            self.b.expect("el('create').disabled&&el('prompt').value.endsWith('只归档，不发送。续')"
                          "&&Array.from(el('prompt').value).length===8193&&el('prompt').getAttribute('aria-invalid')==='true'",
                          "overlong draft must stay intact without a second durable task")
            self.b.act("el('create').click()")
            self.b.expect("!busy&&selected===null", "over-limit create changed selection")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"], [("/api/tasks",201)])
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT id, instruction,expected FROM batches").fetchall(), [(tid,full,2)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM files").fetchone(), (0,))
        self.b.navigate("about:blank")
        self.b.expect("location.href==='about:blank'", "original document not closed")
        self.b.navigate(base+"#task="+tid)
        self.b.expect("selected==="+json.dumps(tid)+"&&!el('detail').hidden&&el('detail').innerText.includes('只归档，不发送。')",
                      "fresh task view lacks final exception")
        model.assert_not_called()


if __name__ == '__main__':
    private_display()
    main(defaultTest="WorkbenchFullInstruction", verbosity=2)
