"""Copying the quoted field shown in a Word query must not POST an invalid lookup."""
import json
from ctypes import CDLL, c_char_p, c_int, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_docx_evidence import document, item
from test_word_check_reuse import wait_complete


class QuotedWordLabel(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_copied_quoted_label_needs_separate_local_edit_and_submit(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.srv.server_port)
        source = api.create("这两处展架应该怎样安排？", 2)["batch_id"]
        key = "展架  𠮷-7"
        for num, value in enumerate(("东侧", "西侧"), 1):
            api.request(api.path(source) + "/files", item(f"清单{num}.docx",
                        document("展厅", f"{key}：{value}", "展架 𠮷-7：不可代替"), num))
        original = wait_complete(api, source)
        self.assertTrue(original["word_check_available"])
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={source}")
        self.b.expect("!el('wordCheck').hidden&&!busy", "Word check form not ready")

        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        atom = bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD")
        clip = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(atom)
        put = bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)
        paste = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
                     None, c_void_p, c_char_p)
        def replace(value):
            self.b.act("el('wordCheckField').focus();el('wordCheckField').select()")
            put(clip, value.encode(), -1)
            paste(self.b.view, b"Paste")
            self.b.expect("el('wordCheckField').value===" + json.dumps(value), "native paste changed label")

        with self.observe() as traffic:
            quoted = "「" + key + "」"
            replace(quoted)
            self.b.act("el('wordCheckSubmit').click()")
            self.b.expect("!busy", "check did not settle")
            self.assertEqual([(p,s) for m,p,s in traffic if m == "POST"], [],
                             "quoted label was advertised as ready and sent, only to receive HTTP 400")
            self.b.expect("el('wordCheckSubmit').disabled&&!el('wordCheckUseLabel').hidden&&"
                          "el('wordCheckField').getAttribute('aria-invalid')==='true'&&"
                          "el('wordCheckPreview').textContent.includes('引号')", "no correction for exact quoted field")
            # Do not guess a field from qualifiers, nested or mismatched quotation.
            for invalid in ("「展架」和「库位」", "“展架」", "「 展架」", "展架（东厅）", "展架\u200b7", "「展架\n库位」"):
                replace(invalid)
                self.b.expect("el('wordCheckSubmit').disabled&&el('wordCheckUseLabel').hidden",
                              "unsupported spelling offered a partial or misleading correction")
            replace(quoted)
            self.b.act("el('wordCheckUseLabel').click()")
            self.b.expect("el('wordCheckField').value===" + json.dumps(key) +
                          "&&!el('wordCheckSubmit').disabled&&document.activeElement===el('wordCheckField')",
                          "the exact internal label did not survive explicit correction")
            # A label copied out of a formatted paragraph may have ordinary
            # layout padding. It remains invalid until a separate local edit.
            padded = "\u3000\t" + key + "\u00a0 "
            replace(padded)
            self.b.act("el('wordCheckSubmit').click()")
            self.b.expect("el('wordCheckSubmit').disabled&&!el('wordCheckUseLabel').hidden&&"
                          "el('wordCheckUseLabel').textContent.includes('首尾')",
                          "no explicit local correction for a padded literal field")
            for invalid in (" " + key + "\n", "\ufeff" + key, " " + key + "\u200b ",
                            " " + key.replace("  ", "\u00a0") + " ", " " * 260 + key, " \t "):
                replace(invalid)
                self.b.expect("el('wordCheckSubmit').disabled&&el('wordCheckUseLabel').hidden",
                              "non-layout, multiline, oversized or empty key was guessed")
            replace(padded)
            self.b.act("el('wordCheckUseLabel').click()")
            self.b.expect("el('wordCheckField').value===" + json.dumps(key) +
                          "&&document.activeElement===el('wordCheckField')&&!el('wordCheckSubmit').disabled",
                          "padding removal changed internal spacing or submitted a lookup")
            self.assertFalse([p for m,p,_ in traffic if m == "POST" or "/sources/" in p])
            self.assertEqual(len(api.tasks()), 1)
            self.b.act("el('wordCheckSubmit').click()")
            self.b.expect("!busy&&!el('result').hidden&&['东侧','西侧'].every(v=>el('result').innerText.includes(v))",
                          "exact lookup did not return both source paragraphs")
            self.assertEqual([(p,s) for m,p,s in traffic if m == "POST"], [(api.path(source) + "/word-check",200)])
        child, = [row for row in api.tasks() if row["batch_id"] != source]
        self.assertEqual(child["instruction"], f"逐份查 Word 原文字段：「{key}」")
        self.assertNotIn("不可代替", child["result"]["text"])
        self.assertEqual(child["result"]["files"], original["result"]["files"])
        self.assertEqual(api.task(source), original)
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="QuotedWordLabel", verbosity=2)
