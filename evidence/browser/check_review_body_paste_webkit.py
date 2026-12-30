"""A native paste must not silently drop the end of a proposed or reviewable document."""
from ctypes import CDLL, c_char_p, c_int, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as Fixture
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


class ReviewBodyPaste(TestCase):
    setUp = Fixture.setUp

    def exercise(self, area, prefix, limit):
        private_display()
        b = self.b
        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        atom = bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD")
        clipboard = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(atom)
        put = bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)
        paste = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
                     None, c_void_p, c_char_p)
        field, hint = prefix + "Text", prefix + "PasteStatus"
        b.act(f"$('{prefix}Panel').open=true;$('actionTitle').value='合成说明';"
              f"window.box=$('{field}');box.value='甲待改尾';box.focus();"
              "box.setSelectionRange(1,3,'backward');window.pastes=0;window.edits=0;"
              "box.addEventListener('paste',()=>++pastes);box.addEventListener('input',()=>++edits)")
        b.expect("document.activeElement===box && box.selectionDirection==='backward'", "real editor")
        posts = []
        real = Handler.serve

        def observe(handler):
            if handler.server is self.srv and handler.path.startswith("/api/"):
                posts.append(handler.path)
            return real(handler)

        with patch.object(Handler, "do_POST", observe):
            put(clipboard, ("合" * limit + "\n限制：不要执行").encode(), -1)
            paste(b.view, b"Paste")
            b.expect("pastes===1", "native paste delivered")
            b.expect("edits===0 && box.value==='甲待改尾' && box.selectionStart===1 && box.selectionEnd===3 && "
                     "box.selectionDirection==='backward' && document.activeElement===box && "
                     f"box.getAttribute('aria-describedby')?.split(/\\s+/).includes('{hint}') && "
                     f"$('{hint}').getAttribute('role')==='status' && $('{hint}').innerText.includes('未粘贴')",
                     "no exact draft, selection, or accessible explanation")
            self.assertEqual(posts, [])
            # Replace the same selected range with a fitting complete excerpt
            # at the exact native UTF-16 limit. Its final constraint must survive.
            end = "\n🧾不要执行"
            good = "合" * (limit - 2 - len(end.encode("utf-16-le")) // 2) + end
            put(clipboard, good.encode(), -1)
            paste(b.view, b"Paste")
            b.expect(f"pastes===2 && edits===1 && box.value.length==={limit} && "
                     f"box.value.endsWith('🧾不要执行尾') && !$('{hint}').textContent",
                     "corrected text wasn't accepted whole, or stale warning persisted")
            self.assertEqual(posts, [])
            b.act(f"document.querySelector('#{prefix}Form button[type=submit]').click()")
            b.expect(f"document.querySelector('#{area} [data-{prefix}-id]') && box.value===''",
                     "explicit review creation lacked an exact receipt")
            self.assertEqual(posts, [BASE + "/" + area])
        [row] = self.api.request(BASE)[area]
        self.assertEqual((row["state"], row["text"]), ("pending", "甲" + good + "尾"))
        self.assertFalse(self.srv.assistant.actions.root.exists(), "preview must not write a file")
        self.assertEqual(self.turns, [])

    def test_action_preview_receives_only_the_complete_corrected_document(self):
        self.exercise("actions", "action", 8192)

    def test_draft_review_receives_only_the_complete_corrected_document(self):
        self.exercise("drafts", "draft", 4000)


if __name__ == "__main__":
    main(defaultTest="ReviewBodyPaste", verbosity=2)
