"""A native paste into the ordinary Web composer must not silently lose the final instruction."""
from ctypes import CDLL, c_char_p, c_int, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as Fixture
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


class ChatPasteBoundary(TestCase):
    setUp = Fixture.setUp

    def test_reject_whole_overflow_then_paste_same_excerpt_at_exact_limit(self):
        private_display()  # GTK clipboard belongs only to this ephemeral X server.
        b = self.b
        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        atom = bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD")
        clipboard = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(atom)
        put = bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)
        edit = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
                    None, c_void_p, c_char_p)
        # 7998 UTF-16 units, including a surrogate pair, a line break, and a
        # distinguishing final instruction. The current selection makes or breaks the fit.
        put(clipboard, ("例" * 7993 + "\n🧥东库").encode(), -1)
        b.act("""window.box=$('prompt');window.pastes=0;window.edits=0;
          box.value='甲待改尾';box.focus();box.setSelectionRange(1,2,'backward');
          box.addEventListener('paste',()=>++pastes);
          box.addEventListener('input',()=>++edits);""")
        wire = []
        real = Handler.serve

        def watch(handler):
            if handler.server is self.srv and handler.path.startswith("/api/"):
                wire.append((handler.command, handler.path))
            return real(handler)

        with patch.object(Handler, "do_GET", watch), patch.object(Handler, "do_POST", watch):
            edit(b.view, b"Paste")
            b.expect("pastes===1", "actual native clipboard paste delivered")
            b.expect("box.value==='甲待改尾'&&document.activeElement===box&&"
                     "box.selectionStart===1&&box.selectionEnd===2&&box.selectionDirection==='backward'&&edits===0",
                     "overflow changed draft, active focus, selection, or edit history")
            b.expect("box.getAttribute('aria-describedby').split(/\\s+/).includes('promptPasteStatus')&&"
                     "$('promptPasteStatus').getAttribute('role')==='status'&&$('promptPasteStatus').innerText.includes('未粘贴')",
                     "rejected paste lacks an accessible correction at its destination")
            b.act("box.setSelectionRange(1,3)")
            edit(b.view, b"Paste")
            b.expect("pastes===2&&edits===1&&box.value.length===8000&&"
                     "box.value==='甲'+'例'.repeat(7993)+'\\n🧥东库尾'&&"
                     "box.selectionStart===7999&&box.selectionEnd===7999&&"
                     "!$('promptPasteStatus').textContent",
                     "valid replacement was clipped or the stale warning remained")
            edit(b.view, b"Undo")
            b.expect("box.value==='甲待改尾'&&document.activeElement===box", "valid paste lost native undo")
        self.assertEqual(wire, [], "editing a draft must not dispatch any API request")
        self.assertEqual(self.turns, [])


if __name__ == "__main__":
    main(defaultTest="ChatPasteBoundary", verbosity=2)
