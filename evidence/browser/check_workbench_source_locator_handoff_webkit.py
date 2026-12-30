"""Switch between numerical location and literal find in the verified original."""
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


class LocatorHandoff(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_one_active_location_in_log_and_word(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        api = LocalAPI(self.srv.server_port)
        key = api.create("请核对交接过程并给出建议。", 2)["batch_id"]
        rows = ["合成记录" + str(i) for i in range(1, 29)]
        for index in (1, 17):
            rows[index] += " 交接"
        for i, (name, data) in enumerate([
                ("同名记录.log", "\r\n".join(rows).encode()),
                ("同名记录.docx", document(*rows))], 1):
            api.request(api.path(key) + "/files", item(name, data, i))
        original = wait_complete(api, key)
        b = self.b
        window = bind(CDLL("libgtk-3.so.0"), "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
        resize = bind(CDLL("libgtk-3.so.0"), "gtk_window_resize", None, c_void_p, c_int, c_int)
        b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={key}")
        b.expect("el('sources').children.length===2", "originals not loaded")
        b.act("el('prompt').value='核对\u3000保留草稿';el('prompt').setSelectionRange(1,3);"
              "window.field=(id,val)=>{const e=el(id);e.focus();e.value=val;e.dispatchEvent(new Event('input'))};")
        for slot, width, place, end in [(0, 320, "原文第", "行"), (1, 1160, "Word 正文第", "段")]:
            with self.subTest(original=slot), self.observe() as traffic:
                resize(window, width, 620)
                b.expect(f"innerWidth==={width}", "viewport not applied")
                b.act(f"el('hashes').open=true;window.src=el('sources').children[{slot}].querySelector('button');src.focus();")
                keypress(b, 0xff0d)
                b.expect("!el('sourceLineForm').hidden&&!el('sourceFindForm').hidden", "verified source not ready")
                b.act("window.raw=el('sourceBody').textContent;field('sourceLineNumber','27');")
                keypress(b, 0xff0d)
                located = f"已定位到{'' if slot==0 else ' '}{place} 27 {end}。"
                b.expect(f"el('sourceLineStatus').textContent==='{located}'&&el('sourceBody').querySelector('mark').textContent.includes('合成记录27')",
                         "initial numerical location not visible")
                b.act("field('sourceFindText','不存在的合成词');")
                keypress(b, 0xff0d)
                b.expect(f"el('sourceFindStatus').innerText==='当前原文中没有匹配。'&&el('sourceLineStatus').textContent==='{located}'"
                         "&&el('sourceBody').querySelector('mark').textContent.includes('合成记录27')",
                         "unsuccessful search disturbed the existing numerical mark")
                b.act("field('sourceFindText','交接');")
                keypress(b, 0xff0d)
                b.expect(f"el('sourceFindStatus').textContent.includes('{place} 2 {end}')&&"
                         "el('sourceBody').querySelector('mark').textContent==='交接'", "search failed to replace mark")
                b.expect("el('sourceLineStatus').textContent===''",
                         "obsolete numbered location still shown alongside active search match")
                b.act("el('sourceFindNext').focus();")
                keypress(b, 0xff0d)
                b.expect(f"el('sourceFindStatus').textContent.includes('{place} 18 {end}')", "second match not identified")
                b.act("field('sourceLineNumber','26');")
                keypress(b, 0xff0d)
                b.expect("el('sourceLineStatus').textContent.includes('26')&&!el('sourceFindStatus').textContent&&"
                         "el('sourceBody').querySelector('mark').textContent.includes('合成记录26')&&"
                         "el('sourceBody').textContent===raw&&el('prompt').value==='核对\u3000保留草稿'&&"
                         "el('prompt').selectionStart===1&&el('prompt').selectionEnd===3", "reverse handoff changed original or draft")
                keypress(b, 0xff1b)
                b.expect("el('sourcePreview').hidden&&document.activeElement===src", "escape did not return to original")
                self.assertEqual([(m,p,s) for m,p,s in traffic if (m,p)!=('GET','/api/tasks')],
                                 [('POST', api.path(key)+f'/sources/{slot}', 200)])
        self.assertEqual(api.task(key)["result"], original["result"])
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="LocatorHandoff", verbosity=2)
