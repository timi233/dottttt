"""Return from a completed result to the same loaded history row without choosing another task."""
from ctypes import CDLL, c_int, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_docx_evidence import document, item
from test_word_check_reuse import wait_complete


class ResultReturn(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_reading_result_returns_to_exact_record_or_preserves_filter(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        port = self.srv.server_port
        api = LocalAPI(port)
        query = "逐份查 Word 原文字段：「交接人」"
        completed = []
        for suffix in ("甲", "乙"):
            key = api.create(query, 2)["batch_id"]
            for i in range(1, 3):
                file = item(f"巡检交接-{i}-{suffix}.docx", document("当班资料", "交接人：合成" + suffix + str(i)), i)
                api.request(api.path(key) + "/files", file)
            result = wait_complete(api, key)
            self.assertEqual(result["result"]["mode"], "literal-fields")
            self.assertIn("合成" + suffix + "2", result["result"]["text"])
            completed.append(key)
        older = completed[0]
        for _ in range(18):
            api.create(query, 2)
        before = api.tasks()
        b = self.b
        b.navigate(f"http://127.0.0.1:{port}/")
        b.expect("document.querySelectorAll('#list button').length===20", "records not loaded")
        b.act("""window.row=id=>el('list').querySelector('[data-task-id="'+id+'"] button');
             window.find=q=>{el('taskFind').value=q;el('taskFind').dispatchEvent(new Event('input'))};
             window.visible=e=>{if(!e)return false;const r=e.getBoundingClientRect();
               return r.width>0&&r.height>0&&r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth};
             el('prompt').value='明天继续核对交接表';el('prompt').setSelectionRange(2,4);""")
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        with self.observe() as traffic:
            for width in (320, 1160):
                resize(window, width, 620)
                b.expect(f"innerWidth==={width}", "viewport not applied")
                b.act(f"find('交接');row('{older}').click();el('jumpToResult').click();"
                      "el('result').focus();el('result').scrollIntoView({block:'center'});")
                b.expect(f"selected==='{older}'&&el('result').innerText.includes('合成甲2')", "wrong result")
                b.act(f"document.title=String(Math.round(row('{older}').getBoundingClientRect().top))")
                b.spin(.05)
                metric = b._title(b.view).decode()
                b.expect("el('returnResultRecord')&&!el('returnResultRecord').hidden",
                         f"no return from result to its exact record; row viewport offset {metric}px at {width}px")
                b.act("el('returnResultRecord').focus();el('returnResultRecord').scrollIntoView({block:'center'});")
                keypress(b, 0xff0d)
                b.expect(f"visible(row('{older}'))&&document.activeElement===row('{older}')&&selected==='{older}'&&"
                         "el('taskFind').value==='交接'&&el('prompt').value==='明天继续核对交接表'&&"
                         "el('prompt').selectionStart===2&&el('prompt').selectionEnd===4",
                         "return did not reveal precise loaded row or disturbed draft/filter")
                b.act("find('收集中');el('returnResultRecord').focus();")
                keypress(b, 0xff0d)
                b.expect(f"!row('{older}')&&selected==='{older}'&&el('taskFind').value==='收集中'&&"
                         "document.activeElement===el('taskFind')&&visible(el('taskFind'))&&"
                         "el('result').innerText.includes('合成甲2')",
                         "hidden record selected an unrelated row or silently changed the filter")
        self.assertTrue(all(m == "GET" and p == "/api/tasks" for m,p,_ in traffic), traffic)
        self.assertEqual(api.tasks(), before)
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="ResultReturn", verbosity=2)
