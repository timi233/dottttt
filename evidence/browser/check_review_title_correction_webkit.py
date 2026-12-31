"""A local file preview must identify the whole title the person meant to submit."""
from ctypes import CDLL, c_char_p, c_int, c_void_p
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as Fixture
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


class ReviewTitleCorrection(TestCase):
    setUp = Fixture.setUp

    def test_pasted_title_can_be_corrected_without_creating_a_truncated_preview(self):
        b = self.b
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        calls = []
        serve = Handler.serve

        def record(handler):
            if handler.server is self.srv and handler.path.startswith("/api/"):
                calls.append((handler.command, handler.path))
            return serve(handler)

        self.enterContext(patch.object(Handler, "do_POST", record))
        self.enterContext(patch.object(Handler, "do_GET", record))
        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        atom = bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD")
        clip = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(atom)
        put = bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)
        paste = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
                     None, c_void_p, c_char_p)
        b.act("$('actionPanel').open=true;window.titleBox=$('actionTitle');window.bodyBox=$('actionText');"
              "bodyBox.value='合成正文：只生成预览';bodyBox.setSelectionRange(2,5,'backward');"
              "titleBox.value='待替换';titleBox.focus();titleBox.select();window.edits=0;"
              "titleBox.addEventListener('input',()=>++edits);"
              "window.preview=()=>document.querySelector('#actionForm button[type=submit]').click()")
        kept_body = ("bodyBox.value==='合成正文：只生成预览' && bodyBox.selectionStart===2 && "
                     "bodyBox.selectionEnd===5 && bodyBox.selectionDirection==='backward'")
        valid = "𠮷" * 119 + "甲"
        over = valid + "乙"
        put(clip, over.encode(), -1)
        paste(b.view, b"Paste")
        b.expect("edits===1", "native title paste not delivered")
        b.act("preview()")
        b.expect("!!document.querySelector('#actions [data-action-id]') || "
                 "titleBox.getAttribute('aria-invalid')==='true'", "preview neither created nor rejected")
        self.assertEqual(calls, [], "an invalid paste must not be shortened into a preview")
        b.expect("titleBox.value===" + json.dumps(over) + " && document.activeElement===titleBox && "
                 "$('actionTitleError').textContent.includes('120') && "
                 "titleBox.getAttribute('aria-describedby').split(/\\s+/).includes('actionTitleError') && " +
                 kept_body, "full invalid draft, focus, explanation or selection lost")

        # Correct just the final character using WebKit's ordinary editor. A
        # valid 120-codepoint title may need up to 240 UTF-16 code units.
        b.act("titleBox.setSelectionRange(titleBox.value.length-1,titleBox.value.length,'backward');"
              "document.execCommand('delete')")
        b.expect("edits===2 && titleBox.value===" + json.dumps(valid) +
                 " && !titleBox.hasAttribute('aria-invalid') && "+kept_body,
                 "valid corrected title did not remain intact")
        self.assertEqual(calls, [])
        b.act("preview()")
        b.expect("!!document.querySelector('#actions [data-action-id]') && titleBox.value===''",
                 "explicit review did not produce a matching receipt")
        self.assertEqual([call for call in calls if call[0]=="POST"], [("POST", BASE + "/actions")])
        [row] = self.api.request(BASE)["actions"]
        self.assertEqual((row["title"], row["text"], row["state"]), (valid, "合成正文：只生成预览", "pending"))
        self.assertFalse(self.srv.assistant.actions.root.exists(), "preview wrote a file")
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="ReviewTitleCorrection", verbosity=2)
