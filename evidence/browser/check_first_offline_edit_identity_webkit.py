"""An old first-offline receipt settles its send, not a later edit with identical text."""
import json
from unittest import TestCase, main

from evidence.browser.check_new_unbound_draft_webkit import NewUnboundDraft as Fixture, DRAFT, ROUTE
from evidence.browser.measure_offline_first_turn_webkit import private_display


class FirstOfflineEditIdentity(TestCase):
    setUp = Fixture.setUp
    siblings = Fixture.siblings
    draft = Fixture.draft
    select = Fixture.select
    new = Fixture.new
    wire = Fixture.wire

    def check_rewrite(self, parked, same_editor):
        _, sibling = self.siblings()
        with self.wire(lambda p,s,b: (503, {"error":"lost committed receipt"}) if p == ROUTE else (s,b)) as (posts, reads, receipts):
            self.new()
            self.draft(DRAFT)
            self.b.act("$('firstOfflineSend').click()")
            self.b.expect("!!firstOfflinePending&&!sending", "committed first turn lacks recoverable receipt")
            if not same_editor:
                self.select(sibling)
            self.draft("正在重写")
            self.draft(DRAFT)
            self.b.act("$('prompt').setSelectionRange(2,5,'backward')")
            if parked and same_editor:
                self.select(sibling)
                self.draft("别的会话")
            self.b.act("$('firstOfflineCheck').click()")
            self.b.expect("!firstOfflinePending", "exact receipt not reconciled")
            tid = receipts[0][2]["thread"]["id"]
            if parked:
                self.b.expect("active==="+json.dumps(sibling), "read switched the active sibling")
                self.new()
                if same_editor:
                    self.b.expect("$('send').disabled&&$('firstOfflineSend').hidden", "parked later edit lost destination guard")
            else:
                self.b.expect("active==="+json.dumps(tid), "the original first turn was not bound")
            if same_editor:
                self.b.expect("$('prompt').value==="+json.dumps(DRAFT)+"&&$('prompt').selectionStart===2&&"
                              "$('prompt').selectionEnd===5&&$('prompt').selectionDirection==='backward'",
                              "the old receipt erased or moved a later same-text edit")
            else:
                self.b.expect("$('prompt').value===''", "unrelated edit resurrected the already saved draft")
            self.assertEqual([p for p, _ in posts], [ROUTE])
            self.assertEqual(len([p for p in reads if p.startswith(ROUTE+'/')]), 1)
            self.assertEqual([m['text'] for m in self.srv.assistant.store.history(tid) if m['role']=='user'], [DRAFT.strip()])

    def test_selected_new_draft(self):
        self.check_rewrite(False, True)

    def test_parked_new_draft(self):
        self.check_rewrite(True, True)

    def test_same_text_edit_of_sibling_is_not_the_submitted_draft(self):
        self.check_rewrite(True, False)


if __name__ == '__main__':
    private_display()
    main(defaultTest="FirstOfflineEditIdentity", verbosity=2)
