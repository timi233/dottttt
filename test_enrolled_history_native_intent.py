"""Real enrolled owner consent remains local, fixed and write-free.

The imported fixture creates disposable private TLS assets and app/registry
SQLite stores. No inherited tests, actual model, external peer or wire route.
"""
from hashlib import sha256
import ssl
import sys
import unittest
from uuid import uuid4

from assistant_store import OFFLINE
import test_mobile_enrolled_conversation_scope as enrolled


@unittest.skipUnless(sys.platform == "linux" and ssl.HAS_TLSv1_3, "sealed Linux TLS evidence")
class NativeEnrolledHistoryIntent(unittest.TestCase):
    setUpClass = classmethod(enrolled.EnrolledConversationKernel.setUpClass.__func__)
    setUp = enrolled.EnrolledConversationKernel.setUp
    digest = enrolled.EnrolledConversationKernel.digest
    server = enrolled.EnrolledConversationKernel.server
    approve = enrolled.EnrolledConversationKernel.approve
    native_revoke = enrolled.EnrolledConversationKernel.native_revoke
    open_listener = enrolled.EnrolledConversationKernel.open_listener
    start = enrolled.EnrolledConversationKernel.start
    client_for = enrolled.EnrolledConversationKernel.client_for
    connection = enrolled.EnrolledConversationKernel.connection
    wire = enrolled.EnrolledConversationKernel.wire
    challenge = enrolled.EnrolledConversationKernel.challenge
    approved = enrolled.EnrolledConversationKernel.approved
    candidate = enrolled.EnrolledConversationKernel.candidate
    active_rows = enrolled.EnrolledConversationKernel.active_rows
    provisional = enrolled.EnrolledConversationKernel.provisional
    assert_confirmed = enrolled.EnrolledConversationKernel.assert_confirmed
    open_scope = enrolled.EnrolledConversationKernel.open_scope
    boot = enrolled.EnrolledConversationKernel.boot
    confirm = enrolled.EnrolledConversationKernel.confirm
    select = enrolled.EnrolledConversationKernel.select
    status = enrolled.EnrolledConversationKernel.status

    def hashes(self):
        # The fixture owns these exact canonical disposable files.
        return tuple(sha256(p.read_bytes()).digest() for p in
                     (self.app_path, *(item.path for item in self.pairer._sources)))

    def note(self, message):
        self.assistant.begin_turn(self.selected["id"], str(uuid4()), message, _fixed_offline=True)

    def test_local_intent_does_not_persist_or_expand_with_later_messages(self):
        old, added = "甲：已经核对的独立原文", "乙：确认之后才添加的合成原文"
        self.note(old)
        cookie = self.confirm()
        scope = self.select()
        before = self.hashes()
        shown = self.owner.history_review(scope)
        self.assertEqual(tuple((line.role, line.text) for line in shown.messages),
                         (("user", old), ("assistant", OFFLINE)))
        granted = self.owner.grant_history(shown, confirmed=True)
        self.assertTrue(self.owner.history_current(granted))
        self.assertEqual(self.hashes(), before)
        self.assertFalse(hasattr(granted, "messages"))
        old_refs = granted._refs
        self.assertEqual(len(old_refs), 2)
        self.assertTrue(all(type(entry[-1]) is bytes and len(entry[-1]) == 32 for entry in old_refs))
        self.note(added)
        after_append = self.hashes()
        self.assertTrue(self.owner.history_current(granted))
        self.assertEqual(granted._refs, old_refs)
        self.assertEqual(self.hashes(), after_append)
        self.assertTrue(self.owner.revoke_history(granted, confirmed=True))
        self.assertEqual(self.hashes(), after_append)
        new = self.owner.history_review(scope, preview_only=True)
        self.assertEqual(tuple((line.role, line.text) for line in new.messages),
                         (("user", old), ("assistant", OFFLINE), ("user", added), ("assistant", OFFLINE)))
        self.assertIsNone(self.owner.grant_history(new, confirmed=True))
        self.assertEqual(self.hashes(), after_append)
        self.status(cookie, scope)

if __name__ == "__main__":
    unittest.main()
