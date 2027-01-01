"""Reopen an unsent long draft at its independent reading place and edit selection."""
import json
from unittest import TestCase, main

from evidence.browser.check_new_unbound_draft_webkit import NewUnboundDraft as Fixture
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display


class DraftViewport(TestCase):
    setUp = Fixture.setUp
    siblings = Fixture.siblings
    draft = Fixture.draft
    new = Fixture.new
    wire = Fixture.wire

    def select(self, ident):
        self.b.act("document.querySelector('[data-thread-id="+json.dumps(ident)+"]').focus()")
        self.b.expect("document.activeElement.dataset.threadId==="+json.dumps(ident), "thread button not focused")
        keypress(self.b, 0xff0d)
        self.b.expect("active==="+json.dumps(ident)+"&&!sending&&document.activeElement===$('prompt')",
                      "keyboard thread destination or editing focus not restored")

    def long_draft(self, label, top):
        raw = "\n".join(f"{label}𠮷第{n}行" for n in range(90))
        self.draft(raw)
        self.b.act(f"window.ed=$('prompt');ed.setSelectionRange(3,5,'backward');ed.scrollTop={top}")
        self.b.expect(f"Math.abs(ed.scrollTop-{top})<=1", "fixture did not scroll independently of caret")
        return raw

    def check_position(self, raw, top):
        # Wait across normal browser rendering so a later deferred caret reveal
        # cannot pass a check that only sampled the first synchronous scroll.
        self.b.spin(.4)
        self.b.expect("ed.value==="+json.dumps(raw)+"&&ed.selectionStart===3&&ed.selectionEnd===5&&"
                      "ed.selectionDirection==='backward'&&ed.value.slice(3,5)==='𠮷'&&"
                      f"Math.abs(ed.scrollTop-{top})<=1&&document.activeElement===ed&&"
                      "ed.getBoundingClientRect().bottom>0&&ed.getBoundingClientRect().top<innerHeight",
                      "return to long draft lost reading position, exact text, visibility or selection")

    def test_existing_drafts(self):
        a,b = self.siblings()
        with self.wire() as (posts, _, _):
            first = self.long_draft('第一份', 287)
            self.select(b)
            self.b.expect("ed.value===''&&ed.scrollTop===0", "unused sibling inherited a draft or viewport")
            second = self.long_draft('第二份', 207)
            self.select(a)
            self.check_position(first, 287)
            self.select(b)
            self.check_position(second, 207)
            self.select(a)
            self.check_position(first, 287)
            keypress(self.b, ord("x"))
            self.b.expect("ed.value==="+json.dumps(first.replace("𠮷","x",1))+"&&ed.selectionStart===4&&ed.selectionEnd===4",
                          "after return the next edit did not replace the exact originally selected character")
            self.assertEqual(posts, [])

    def test_unbound_draft(self):
        a,b = self.siblings()
        with self.wire() as (posts, _, _):
            first = self.long_draft('第一份', 287)
            self.new()
            self.b.expect("ed.value===''&&ed.scrollTop===0", "first unbound composer is not empty")
            unbound = self.long_draft('未发送', 119)
            self.select(b)
            self.b.expect("ed.value===''&&ed.scrollTop===0", "unused sibling inherited the unbound draft")
            self.new()
            self.check_position(unbound, 119)
            self.select(a)
            self.check_position(first, 287)
            self.new()
            self.check_position(unbound, 119)
            keypress(self.b, ord("x"))
            self.b.expect("active===null&&ed.value==="+json.dumps(unbound.replace("𠮷","x",1))+"&&ed.selectionStart===4&&"
                          "ed.selectionEnd===4", "unbound edit did not replace the intended character")
            self.assertEqual(posts, [])


if __name__ == '__main__':
    private_display()
    main(defaultTest="DraftViewport", verbosity=2)
