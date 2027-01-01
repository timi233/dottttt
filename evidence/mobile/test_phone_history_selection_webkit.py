"""A keyboard reader selects only the visible transcript, not the whole page.

Real WebKitGTK, private X11 input and synthetic loopback fixture, not iOS.
"""
import json
import unittest

from evidence.mobile import test_phone_recent_history_position_webkit as fixture
from evidence.mobile.test_recent_history_reader_webkit import BOOT, READ


class PhoneHistorySelection(unittest.TestCase):
    setUp = fixture.RecentHistoryPosition.setUp
    long_history = fixture.RecentHistoryPosition.long_history

    def test_escape_puts_away_only_the_focused_disclosure(self):
        with self.long_history() as (b, ui, draft, wire, _original, _control, _phone):
            def escape():
                code = ui.keysym(ui.d, 0xff1b)
                for down in (1, 0):
                    self.assertTrue(ui.key(ui.d, code, down, 0))
                ui.sync(ui.d, 0)
                b.spin(.12)

            for index, (width, height) in enumerate(((320, 568), (390, 844))):
                b.size(width, height)
                b.activate('#history-action')
                b.expect("!hist.hidden&&hist.children.length===6", "explicit read")
                b.act("d.focus();d.setSelectionRange(2,6)")
                escape()
                b.expect("!hist.hidden&&document.activeElement===d", "editor Escape belongs to the editor")
                b.act("action.focus()")
                b.tab()
                b.expect("document.activeElement===hist&&hist.scrollHeight>hist.clientHeight*4",
                         "reader is deep in a long transcript")
                b.act("window.was=hist.firstElementChild;getSelection().selectAllChildren(hist)")
                start = len(wire)
                escape()
                state = ui.read("[hist.hidden,hist.childElementCount,was.isConnected,document.activeElement===action]",
                                "after real Escape while reading the private transcript")
                self.assertEqual(state, [True, 0, False, True],
                                 "Escape should put the displayed history away without another read")
                b.expect("action.getAttribute('aria-expanded')==='false'&&d.value===" + json.dumps(draft) +
                         "&&d.selectionStart===2&&d.selectionEnd===6&&!getSelection().toString()",
                         "no disclosure or selection remains; draft selection is preserved")
                self.assertTrue(all(path == BOOT for path in wire[start:]))
                self.assertEqual(wire.count(READ), index+1)

    def test_select_all_stays_inside_focused_history_but_not_the_draft(self):
        with self.long_history() as (b, ui, draft, wire, original, _control, _phone):
            def select_all():
                ctrl, a = ui.keysym(ui.d, 0xffe3), ui.keysym(ui.d, ord('a'))
                for code, down in ((ctrl, 1), (a, 1), (a, 0), (ctrl, 0)):
                    self.assertTrue(ui.key(ui.d, code, down, 0))
                ui.sync(ui.d, 0)
                b.spin(.12)

            for index, (width, height) in enumerate(((320, 568), (390, 844))):
                b.size(width, height)
                b.activate('#history-action')
                b.expect("!hist.hidden&&hist.children.length===6", "six authorized messages displayed")
                b.act("action.focus()")
                b.tab()
                b.expect("document.activeElement===hist&&getComputedStyle(d).fontSize==='32px'",
                         "actual focused, scrollable transcript at 200% text")
                before = len(wire)
                select_all()
                selection = ui.read("""(() => {
                    const s = getSelection(), r = s.getRangeAt(0);
                    return {scope: r.commonAncestorContainer.nodeName,
                            contained: hist.contains(r.commonAncestorContainer),
                            complete: r.cloneContents().textContent === hist.textContent};
                })()""", "actual native selection after Ctrl+A")
                self.assertTrue(selection['contained'] and selection['complete'],
                                f"{width}px: focus is inside history, but selected {selection}")
                self.assertEqual(ui.read("[...hist.querySelectorAll('p')].map(p=>p.textContent)", "rows"),
                                 [r['text'] for r in original])
                b.expect("document.activeElement===hist&&d.value===" + json.dumps(draft) +
                         "&&d.selectionStart===2&&d.selectionEnd===6", "no change to draft or its selection")
                self.assertTrue(all(r == BOOT for r in wire[before:]))
                self.assertEqual(wire.count(READ), index+1)
                b.activate('#history-action')
                b.expect("hist.hidden&&!hist.textContent", "closing erases the old DOM")
                b.act("d.focus();d.setSelectionRange(2,6)")
                select_all()
                b.expect("d.selectionStart===0&&d.selectionEnd===d.value.length&&d.value===" +
                         json.dumps(draft), "native editor select-all is unaffected")
                b.act("d.setSelectionRange(2,6)")


if __name__ == '__main__':
    unittest.main()
