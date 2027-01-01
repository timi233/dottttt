"""A copied Word field/value pair must be corrected locally before any task is sent."""
import json
from ctypes import CDLL, c_char_p, c_int, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_docx_evidence import document, item
from test_word_check_reuse import request, wait_complete


class WordRefinementPastedPair(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_copy_one_original_paragraph_then_choose_only_the_key_without_submitting_it(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.srv.server_port)
        source = api.create("这两处展柜该如何布置？", 2)["batch_id"]
        key = "展架 𠮷-7"
        values = ["东厅：一层", "西厅：二层"]
        pair = key + "　：" + values[0]
        for i, paragraph in enumerate([pair, key + ": " + values[1]], 1):
            api.request(api.path(source)+"/files", item(f"展柜{i}.docx", document("展陈", paragraph), i))
        original = wait_complete(api, source)
        self.assertEqual(original["result"]["mode"], "attachment-withheld")
        # The existing HTTP contract remains authoritative: a complete pasted
        # paragraph isn't a field and cannot produce a child even if posted.
        path = api.path(source)+"/word-check"
        self.assertEqual(request(self.srv.server_port, path,
                                 {"field": pair, "files": original["result"]["files"]})[0], 400)
        self.assertEqual(len(api.tasks()), 1)
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={source}")
        self.b.expect("!el('wordCheck').hidden&&!busy", "refinement not ready")

        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        atom = bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD")
        clip = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(atom)
        paste = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command", None, c_void_p, c_char_p)
        self.b.act("el('wordCheckField').focus()")
        bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)(clip, pair.encode(), -1)
        with self.observe() as traffic:
            # A multi-line selection or unsupported candidate must never be
            # silently reduced to one apparently valid field.
            for bad in ("键：一\n另一键：二", "地区!：此处", "　：仅有值"):
                self.b.act("el('wordCheckField').value="+json.dumps(bad)+";"
                           "el('wordCheckField').dispatchEvent(new Event('input'))")
                self.b.expect("el('wordCheckField').value==="+json.dumps(bad)+
                              "&&el('wordCheckSubmit').disabled&&el('wordCheckUseLabel').hidden",
                              "unusable or ambiguous selection offered a partial key")
            self.b.act("el('wordCheckField').focus();el('wordCheckField').select()")
            paste(self.b.view, b"Paste")
            self.b.expect("el('wordCheckField').value==="+json.dumps(pair), "native paste did not preserve paragraph")
            self.b.act("el('wordCheckSubmit').click()")
            self.b.expect("!busy", "unexpected pending request")
            posts = [(p,s) for m,p,s in traffic if m == "POST"]
            self.assertEqual(posts, [], "copied paragraph was accepted by the form, then rejected by the server")
            self.b.expect("el('wordCheckField').getAttribute('aria-invalid')==='true'&&el('wordCheckSubmit').disabled&&"
                          "!el('wordCheckUseLabel').hidden&&el('wordCheckUseLabel').textContent.includes("+json.dumps(key)+")",
                          "no local correction offered")
            self.b.act("el('wordCheckUseLabel').click()")
            self.b.expect("el('wordCheckField').value==="+json.dumps(key)+"&&!el('wordCheckSubmit').disabled&&"
                          "el('wordCheckUseLabel').hidden&&document.activeElement===el('wordCheckField')",
                          "explicit local edit didn't preserve exact key and editable focus")
            self.assertFalse([p for m,p,_ in traffic if m=="POST" or "/sources/" in p])
            self.assertEqual(len(api.tasks()), 1)
            self.b.act("el('wordCheckSubmit').click()")
            self.b.expect("!busy&&!el('result').hidden&&"+json.dumps(values)+".every(v=>el('result').innerText.includes(v))",
                          "both original paragraphs were not verified by the explicit new task")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"], [(api.path(source)+"/word-check", 200)])
        child, = [t for t in api.tasks() if t["batch_id"] != source]
        self.assertEqual(child["instruction"], "逐份查 Word 原文字段：「"+key+"」")
        self.assertEqual(child["result"]["files"], original["result"]["files"])
        self.assertEqual([c["quote"] for c in child["result"]["word_citations"]["sources"]],
                         [pair, key + ": " + values[1]])
        self.assertEqual(api.task(source), original)
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="WordRefinementPastedPair", verbosity=2)
