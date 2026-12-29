"""Keyboard review of tall saved notes, without selecting an edit or a delete."""
from ctypes import CDLL, c_int, c_void_p
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from evidence.browser import test_ordinary_memory_filter_webkit as existing
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.mobile.run_webkit_relay_draft import bind


class MemoryListReader(unittest.TestCase):
    setUp = existing.OrdinaryMemoryFilter.setUp
    poll = existing.OrdinaryMemoryFilter.poll
    open = existing.OrdinaryMemoryFilter.open

    def test_read_tall_notes_before_focusing_an_action(self):
        prefix = "\n".join(f"合成记录第{i}行：候选的地点相同。" for i in range(24))
        for suffix in ("末行北馆", "末行南馆"):
            self.api.request(existing.ROUTE, {"text": prefix + "\n" + suffix})
        before = self.api.request("/api/assistant")["memory"]
        self.poll(); self.open()
        gtk = CDLL("libgtk-3.so.0")
        win = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(win, 320, 640)
        self.b.expect("innerWidth===320 && $('memory').scrollHeight>3*$('memory').clientHeight",
                      "synthetic multiline notes must overflow a real 320px WebKit window")
        http = []
        handle = AssistantAPI.handle

        def observe(service, method, path, payload=None):
            if service is self.srv.assistant:
                http.append((method, path))
            return handle(service, method, path, payload)

        with patch.object(AssistantAPI, "handle", observe):
            self.b.act("$('memText').value='未保存的合成记忆';"
                       "$('memory').scrollTop=0;$('memFilter').focus()")
            self.b.expect("document.activeElement===$('memFilter') && $('memory').scrollTop===0",
                          "reader must begin at the filter and first line")
            keypress(self.b, 0xff09)  # Tab
            self.b.expect("document.activeElement===$('memory') && $('memory').scrollTop<2",
                          "Tab skipped the start of both notes rather than entering a read-only viewport")
            keypress(self.b, 0xff56)  # PageDown
            self.b.expect("document.activeElement===$('memory') && $('memory').scrollTop>50",
                          "keyboard could not advance through the note bodies")
            keypress(self.b, 0xff57)  # End
            self.b.expect("$('memory').scrollTop+$('memory').clientHeight>=$('memory').scrollHeight-2",
                          "last saved note could not be reached")
            keypress(self.b, 0xff50)  # Home
            self.b.expect("$('memory').scrollTop<2 && document.activeElement===$('memory')",
                          "reading could not return to the start")
            keypress(self.b, 0xff09)
            self.b.expect("document.activeElement===$('memory').querySelector('button') && "
                          "$('memText').value==='未保存的合成记忆'",
                          "explicit edit action no longer reachable or unsaved draft lost")
            self.assertEqual(http, [])
        self.assertEqual(self.api.request("/api/assistant")["memory"], before)


if __name__ == "__main__":
    unittest.main()
