"""Find an unanswered Word batch among finished and collecting records, without opening originals."""
from ctypes import CDLL, c_int, c_void_p
from hashlib import sha256
import json
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_docx_evidence import document, item
from test_word_check_reuse import wait_complete


class UnansweredHistory(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_loaded_records_distinguish_a_finished_read_from_an_answer_to_the_question(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        port = self.srv.server_port
        api = LocalAPI(port)
        files = [item(f"样本{i}.docx", document("收件说明", "负责人：" + name), i)
                 for i, name in enumerate(("杉林", "山茶"), 1)]
        ids = []
        for question, mode in (("哪些档案更合适？", "attachment-withheld"),
                               ("逐份查 Word 原文字段：「负责人」", "literal-fields")):
            key = api.create(question, 2)["batch_id"]
            for file in files:
                api.request(api.path(key) + "/files", file)
            saved = wait_complete(api, key)
            self.assertEqual((saved["state"], saved["result"]["mode"]), ("complete", mode))
            ids.append(key)
        held, answered = ids
        for n in range(12):
            api.create(f"另待文件的记录 {n}", 2)
        baseline = api.tasks()
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        self.b.navigate(f"http://127.0.0.1:{port}/")
        self.b.expect("document.querySelectorAll('#list [data-task-id]').length===14", "mixed history was not loaded")
        self.b.act("""window.row=id=>el('list').querySelector('[data-task-id="'+id+'"] button');
            window.find=q=>{let f=el('taskFind');f.focus();f.value=q;f.dispatchEvent(new Event('input'))};
            el('new').click();el('prompt').value='继续编辑的新任务';el('prompt').dispatchEvent(new Event('input'));
            el('prompt').setSelectionRange(1,4);""")
        with self.observe() as traffic:
            for width in (320, 1160):
                resize(window, width, 680)
                self.b.expect(f"innerWidth==={width}", "viewport not applied")
                self.b.act(f"find('');row('{answered}').click()")
                self.b.expect(f"row('{held}').innerText.startsWith('未给出结论 · ')&&"
                              f"row('{answered}').innerText.startsWith('已完成 · ')&&el('state').textContent==='已完成'",
                              "unanswered Word batch appears as an answered result before opening")
                self.b.act("find('未给出结论')")
                self.b.expect(f"el('list').querySelectorAll('button').length===1&&row('{held}')&&selected==='{answered}'&&"
                              "el('prompt').value==='继续编辑的新任务'&&el('prompt').selectionStart===1&&"
                              "el('prompt').selectionEnd===4&&document.activeElement===el('taskFind')",
                              "result-status search cannot isolate the unanswered batch without selecting it")
                self.b.act(f"row('{held}').click()")
                self.b.expect(f"selected==='{held}'&&!el('withheldNote').hidden&&el('result').hidden&&"
                              "!el('wordWithheldNextStep').hidden&&el('sourcePreview').hidden",
                              "selecting the recorded withheld outcome did not open the existing explanation")
                self.b.expect("el('state').textContent==='未给出结论'",
                              "opened Word record contradicts the unanswered history row")
                self.b.act("find('已完成')")
                self.b.expect(f"el('list').querySelectorAll('button').length===1&&row('{answered}')&&selected==='{held}'",
                              "withheld result is still listed as an answered task")
        self.assertTrue(all(m == "GET" and p == "/api/tasks" for m,p,_ in traffic), traffic)
        self.assertEqual(api.tasks(), baseline)
        model.assert_not_called()

    def test_direct_result_link_for_two_formats_matches_markdown_disposition(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        port = self.srv.server_port
        api = LocalAPI(port)
        original = [("清单.txt", b"Code: PRIVATE-FIXTURE-TXT"),
                    ("清单.docx", document("负责人：PRIVATE-FIXTURE-DOCX"))]
        task = api.create("对这两份清单作综合判断，哪份更适合？", 2)["batch_id"]
        path = api.path(task)
        for i, (name, raw) in enumerate(original, 1):
            api.request(path + "/files", item(name, raw, i))
        saved = wait_complete(api, task)
        self.assertEqual((saved["state"], saved["result"]["mode"]), ("complete", "attachment-withheld"))
        with self.observe() as traffic:
            self.b.navigate(f"http://127.0.0.1:{port}/#task={task}")
            self.b.expect(f"selected==='{task}'&&el('state').textContent==='未给出结论'&&"
                          "el('hint').textContent==='附件问答 · 未给出结论'&&"
                          "el('mixedWithheldNextStep').hidden&&el('wordCheck').hidden&&el('sourcePreview').hidden&&"
                          f"el('downloadResult').getAttribute('href')==='{path}/result.md'",
                          "reopened mixed pair has conflicting status or a suggestion for a different file set")
            # Follow the exact exposed report URL without triggering a system download dialog.
            self.b.act("(async()=>{const r=await fetch(el('downloadResult').href);"
                       "window.fixtureMarkdown=r.ok?await r.text():null})()")
            content = [saved["result"]["text"], *[sha256(raw).hexdigest() for _, raw in original]]
            self.b.expect("typeof window.fixtureMarkdown==='string'&&" + json.dumps(content) +
                          ".every(v=>window.fixtureMarkdown.includes(v))&&!window.fixtureMarkdown.includes('PRIVATE-FIXTURE')",
                          "read-only artifact lost disposition or original provenance")
        self.assertTrue(all(m == "GET" and p in ("/", "/api/config", "/api/tasks", path + "/result.md")
                            for m,p,_ in traffic), traffic)
        self.assertEqual(api.request(path), saved)
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="UnansweredHistory", verbosity=2)
