"""Use a copied physical location without shortening it or changing originals."""
import json
from ctypes import CDLL, c_char_p, c_int, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_docx_evidence import document, item
from test_word_check_reuse import wait_complete


class CopiedLocation(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_only_one_complete_location_in_the_current_original(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.srv.server_port)
        key = api.create("请核对整批交接记录。", 2)["batch_id"]
        rows = ["位置记录" + str(i) for i in range(1, 16)]
        for i, (name, data) in enumerate((("交接.txt", "\r\n".join(rows).encode()),
                                          ("交接.docx", document(*rows))), 1):
            api.request(api.path(key) + "/files", item(name, data, i))
        original = wait_complete(api, key)
        b = self.b
        b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={key}")
        b.expect("el('sources').children.length===2", "source list not ready")
        b.act("el('hashes').open=true;el('prompt').value='保留草稿';el('prompt').setSelectionRange(1,3)")
        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        atom = bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD")
        clip = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(atom)
        put = bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)
        edit = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
                    None, c_void_p, c_char_p)
        def paste(value):
            b.act("n.focus();n.select()")
            put(clip, value.encode(), -1)
            edit(b.view, b"Paste")
            b.expect("n.value.length>0", "clipboard did not fill locator")
            b.spin(.1)

        with self.observe() as traffic:
            for i, target, other in ((0,"原文第 １２ 行","Word 正文第 7 段"),(1,"Word 正文第 １２ 段","原文第 7 行")):
                b.act(f"window.src=el('sources').children[{i}].querySelector('button');src.click()")
                b.expect("!el('sourceLineForm').hidden", "verified source did not offer navigation")
                b.act("window.n=el('sourceLineNumber');window.body=el('sourceBody');window.raw=body.textContent")
                paste("4")
                keypress(b,0xff0d)
                b.expect("body.querySelector('mark')?.textContent.endsWith('位置记录4')","initial mark missing")
                # A copied row containing two columns, padded with four spaces. The old
                # six-character widget silently used only the first column and marked line 12.
                for bad in ("12    14", "12\n", other, "附件 1："+target, target+"或13"):
                    paste(bad)
                    keypress(b,0xff0d)
                    b.expect("n.value==="+json.dumps(bad)+"&&body.querySelector('mark')?.textContent.endsWith('位置记录4')",
                             "ambiguous paste was shortened or changed location: "+repr(bad))
                paste(target)
                b.expect("body.querySelector('mark')?.textContent.endsWith('位置记录4')","paste auto-jumped")
                keypress(b,0xff0d)
                b.expect("body.querySelector('mark')?.textContent.endsWith('位置记录12')&&"
                         "document.activeElement===body.querySelector('mark')&&body.textContent===raw&&"
                         "el('prompt').value==='保留草稿'&&el('prompt').selectionStart===1&&"
                         "el('prompt').selectionEnd===3", "explicit exact location failed or changed the original/draft")
                keypress(b,0xff1b)
                b.expect("el('sourcePreview').hidden&&document.activeElement===src","source did not close correctly")
            self.assertEqual([(m,p,s) for m,p,s in traffic if (m,p)!=("GET","/api/tasks")],
                             [("POST",api.path(key)+f"/sources/{i}",200) for i in (0,1)])
        self.assertEqual(original, api.task(key))
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="CopiedLocation", verbosity=2)
