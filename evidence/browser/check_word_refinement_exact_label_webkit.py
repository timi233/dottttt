"""A copied Word field must never create a durable check on its shorter sibling."""
from ctypes import CDLL, c_char_p, c_int, c_void_p
import json
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_docx_evidence import document, item
from test_word_check_reuse import wait_complete


class WordRefinementExactLabel(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_explicit_word_refinement_uses_intact_field_or_creates_nothing(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.srv.server_port)
        base = f"http://127.0.0.1:{self.srv.server_port}/"
        parent = api.create("这几份清单应如何处理？", 2)["batch_id"]
        stem = "验" * 62 + "𠮷"  # 63 Unicode scalars, 64 browser UTF-16 units
        full = stem + "架"
        for i, place in enumerate(("西架", "东架"), 1):
            raw = document("场地交接", stem+"：错误前缀货位", full+"："+place, "箱 码：错误拼接货位")
            api.request(api.path(parent)+"/files", item(f"点收{i}.docx", raw, i))
        source = wait_complete(api, parent)
        self.assertTrue(source["word_check_available"])
        self.b.navigate(base+"#task="+parent)
        self.b.expect("!el('wordCheck').hidden", "source form not ready")
        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        atom = bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD")
        clip = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(atom)
        put = bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)
        command = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command", None, c_void_p, c_char_p)
        self.b.act("window.pastes=0;el('wordCheckField').addEventListener('paste',()=>++pastes)")
        def paste(value, count):
            self.b.act("el('wordCheckField').focus();el('wordCheckField').select()")
            put(clip, value.encode(), -1)
            command(self.b.view, b"Paste")
            self.b.expect(f"pastes==={count}", "native paste missing")

        with self.observe() as traffic:
            paste(full, 1)
            self.b.act("el('wordCheckSubmit').click()")
            self.b.expect("!el('result').hidden&&!el('wordCheckOrigin').hidden", "explicit check did not finish")
            children = [t for t in api.tasks() if t["batch_id"] != parent]
            self.assertEqual(len(children), 1)
            child = wait_complete(api, children[0]["batch_id"])
            self.assertEqual(child["instruction"], f"逐份查 Word 原文字段：「{full}」",
                             "native maxlength created a real task for a shorter sibling field")
            self.assertEqual(child["word_check_source"], parent)
            report = child["result"]["text"]
            self.assertTrue(all(v in report for v in ("西架", "东架", "正文第 3 段")), report)
            self.assertNotIn("错误前缀货位", report)
            self.assertEqual(child["result"]["files"], source["result"]["files"])
            self.b.act("el('wordCheckOrigin').click()")
            self.b.expect("!el('wordCheck').hidden&&!busy", "failed return to source")
            for n, invalid in enumerate((full+"层", "箱\n码"), 2):
                paste(invalid, n)
                self.b.expect("el('wordCheckField').value==="+json.dumps(invalid)+
                              "&&el('wordCheckSubmit').disabled&&el('wordCheckField').getAttribute('aria-invalid')==='true'",
                              "out-of-range or multiline label silently rewritten")
                self.b.act("el('wordCheckSubmit').click()")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"], [(api.path(parent)+"/word-check",200)])
        self.b.navigate("about:blank")
        self.b.expect("location.href==='about:blank'", "previous page did not close")
        self.b.navigate(base+"#task="+child["batch_id"])
        self.b.expect("selected==="+json.dumps(child["batch_id"])+"&&!el('detail').hidden", "exact saved child not reopened")
        self.b.expect("!el('result').hidden&&el('result').textContent==="+json.dumps(report),
                      "reopened result not the approved 64-character field")
        self.assertEqual(api.task(parent), source)
        self.assertEqual(len(api.tasks()), 2)
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="WordRefinementExactLabel", verbosity=2)
