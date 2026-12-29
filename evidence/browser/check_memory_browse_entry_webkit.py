"""Browse loaded long memories from the panel without entering a lookup or edit."""
from ctypes import CDLL, c_int, c_void_p
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_ordinary_memory_filter_webkit as fixture
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.mobile.run_webkit_relay_draft import bind


class MemoryBrowseEntry(unittest.TestCase):
    setUp = fixture.OrdinaryMemoryFilter.setUp
    poll = fixture.OrdinaryMemoryFilter.poll
    open = fixture.OrdinaryMemoryFilter.open
    find = fixture.OrdinaryMemoryFilter.find

    def test_direct_read_from_summary_preserves_filter_twins_and_unsaved_inputs(self):
        text = "\n".join(f"出行记录 {n:02} · Café 航站 / 週末" for n in range(34))
        twins = [self.api.request(fixture.ROUTE, {"text": text}) for _ in range(2)]
        self.api.request(fixture.ROUTE, {"text": "另一条（不匹配）"})
        before = self.api.request(BASE)["memory"]
        self.poll(); self.open(); self.find("Café")
        self.b.act("$('memText').value='待保存 · draft';$('memText').setSelectionRange(0,3);"
                   "$('memLookupLabel').value='尚未查询的标签';")
        gtk = CDLL("libgtk-3.so.0")
        win = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        http = []
        old = AssistantAPI.handle

        def observe(service, method, path, payload=None):
            if service is self.srv.assistant:
                http.append((method,path))
            return old(service,method,path,payload)

        with patch.object(AssistantAPI, "handle", observe):
            for width in (320,1160):
                resize(win, width, 568)
                self.b.expect(f"innerWidth==={width}", "actual viewport mismatch")
                self.b.act("window.panelSummary=$('memPanel').querySelector('summary');"
                           "$('memory').scrollTop=0;panelSummary.scrollIntoView({block:'start'});panelSummary.focus()")
                keypress(self.b, 0xff09)
                self.b.expect("document.activeElement.getAttribute('aria-controls')==='memory' && "
                              "document.activeElement.tagName==='BUTTON' && document.activeElement.type==='button'",
                              "browsing existing notes first lands in the exact-label query form instead of a read-only route")
                keypress(self.b, 0xff0d)
                self.b.expect("document.activeElement===$('memory') && $('memory').scrollTop<2 && "
                              "$('memory').getBoundingClientRect().top>=-1 && "
                              "$('memory').getBoundingClientRect().bottom<=innerHeight+1 && "
                              "Array.from($('memory').children,n=>n.dataset.memoryId).join(',')==="+
                              json.dumps(",".join(r["id"] for r in reversed(twins))),
                              "jump did not expose the current filtered notes in reading order")
                keypress(self.b, 0xff56)  # PageDown scrolls the note, not the page.
                self.b.expect("$('memory').scrollTop>30 && document.activeElement===$('memory')",
                              "passive keyboard reading unavailable")
                self.b.expect("$('memFilter').value==='Café'&&$('memText').value==='待保存 · draft'&&"
                              "$('memText').selectionEnd===3&&$('memLookupLabel').value==='尚未查询的标签'",
                              "read-only jump changed a draft or queried the label")
            self.find("没有此项")
            self.b.act("document.querySelector('#memPanel>summary').focus()")
            keypress(self.b, 0xff09); keypress(self.b, 0xff0d)
            self.b.expect("document.activeElement===$('memory') && $('memory').textContent.includes('没有匹配')",
                          "zero results should explain the current filter without altering it")
            self.assertEqual(http, [])
        self.assertEqual(before,self.api.request(BASE)["memory"])


if __name__=="__main__":
    unittest.main(verbosity=2)
