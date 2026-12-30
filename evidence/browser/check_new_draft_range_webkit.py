"""Ordinary page-local new chat: a parked replacement must not become an append.
Private WebKitGTK and stock loopback service, synthetic same-title histories only.
"""
import json
from unittest import TestCase, main
from evidence.browser import check_new_unbound_draft_webkit as fixture
from evidence.browser.check_workbench_result_keyboard_webkit import keypress


class NewDraftRange(TestCase):
    setUp = fixture.NewUnboundDraft.setUp
    draft = fixture.NewUnboundDraft.draft
    select = fixture.NewUnboundDraft.select
    new = fixture.NewUnboundDraft.new
    siblings = fixture.NewUnboundDraft.siblings
    wire = fixture.NewUnboundDraft.wire

    def test_replace_in_unbound_draft_after_inspecting_two_same_title_histories(self):
        a, b = self.siblings()
        with self.wire() as (posts, _, _):
            self.draft("A only")
            self.new()
            self.draft("before: OLD\nafter")
            self.b.act("$('prompt').setSelectionRange(8,11,'backward')")
            self.select(b)
            self.draft("B only")
            self.select(a)
            self.b.expect("$('prompt').value==='A only'", "first existing draft changed")
            self.new()
            self.b.expect("document.activeElement===$('prompt')", "explicit new editor not focused")
            keypress(self.b, ord("x"))
            self.b.act("document.title = JSON.stringify($('prompt').value)")
            self.b.spin(.12)
            self.assertEqual(json.loads(self.b._title(self.b.view)), "before: x\nafter",
                             "replacement must not append after the last line")
            self.select(b)
            self.b.expect("$('prompt').value==='B only'", "second existing draft changed")
            self.new()
            self.b.expect("$('prompt').selectionStart===9&&$('prompt').selectionEnd===9",
                          "second park lost edited caret")
            self.assertEqual(posts, [])


if __name__ == "__main__":
    fixture.private_display()
    main(verbosity=2)
