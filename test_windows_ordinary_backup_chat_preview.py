"""Dormant preview handoff. Synthetic RAM, never a native read or an installed GUI."""
from dataclasses import FrozenInstanceError, replace
import unittest

import windows_ordinary_backup_chat_preview as preview
from test_windows_ordinary_backup_chat_projection import (
    _DECOY, _EARLY, _FIRST, _LATE, _PICK, _SECOND, _fixture,
)
from windows_ordinary_backup_chat_projection import _project_rows
from windows_ordinary_backup_preflight import _validated_image


class ChatPreviewTests(unittest.TestCase):
    def setUp(self):
        self.presenter = preview.BackupChatPreview()

    def project(self, ids=_PICK, modify=None):
        with _validated_image(_fixture(modify), lambda: None) as db:
            return _project_rows(db, ids, lambda: None)

    def begin(self, ids=_PICK, leaf="backup-one"):
        ticket = self.presenter.begin(leaf, ids, confirmed=True)
        self.assertIsNotNone(ticket)
        return ticket

    def test_same_title_requires_exact_choice_and_one_history_in_source_order(self):
        p = self.presenter
        ticket = self.begin()
        self.assertTrue(p.finish(ticket, self.project()))
        v = p.view
        self.assertEqual(v.heading, "聊天备份预览（只读，未恢复）")
        self.assertEqual(v.backup, "backup-one")
        self.assertEqual([(c.id, c.message_count) for c in v.chats], [(_FIRST, 2), (_SECOND, 1)])
        self.assertEqual(v.chats[0].title, v.chats[1].title)
        self.assertEqual([c.detail for c in v.chats], ["会话 1 · 2 条消息", "会话 2 · 1 条消息"])
        self.assertIsNone(v.selected_id)
        self.assertEqual(v.messages, ())
        self.assertTrue(p.choose(ticket, _FIRST))
        self.assertEqual([(r.speaker, r.created_at) for r in p.view.messages], [("你", _LATE), ("助手", _EARLY)])
        self.assertTrue(p.choose(ticket, _SECOND))
        self.assertEqual([r.text for r in p.view.messages], ["只在第二条里"])
        self.assertFalse(p.choose(ticket, _DECOY))
        self.assertIsNone(p.view.selected_id)
        self.assertEqual(p.view.messages, ())

    def test_invalid_or_cancelled_reselection_clears_and_revokes_old_ticket(self):
        p = self.presenter
        data = self.project((_FIRST,))
        for leaf, ids, confirmed in [("backup-one", (_FIRST,), False), ("../backup-one", (_FIRST,), True),
                                     ("backup-one", (_FIRST, _FIRST), True)]:
            old = self.begin((_FIRST,))
            self.assertTrue(p.finish(old, data))
            self.assertEqual(p.view.selected_id, _FIRST)
            self.assertIsNone(p.begin(leaf, ids, confirmed=confirmed))
            self.assertFalse(p.choose(old, _FIRST))
            self.assertEqual((p.view.chats, p.view.messages, p.view.backup), ((), (), ""))
        self.assertFalse(p.finish(None, data))

    def test_back_forgets_visible_body_and_rejects_stale_selection_ticket(self):
        p = self.presenter
        first = self.begin((_FIRST,))
        current = self.begin((_FIRST,), leaf="backup-two")
        self.assertTrue(p.finish(current, self.project((_FIRST,))))
        self.assertFalse(p.back(first))
        self.assertEqual(p.view.selected_id, _FIRST)
        self.assertTrue(p.back(current))
        self.assertEqual((p.view.backup, p.view.selected_id, p.view.messages), ("backup-two", None, ()))
        self.assertEqual(tuple(c.id for c in p.view.chats), (_FIRST,))
        self.assertFalse(p.back(current))
        self.assertTrue(p.choose(current, _FIRST))
        p.close()
        self.assertFalse(p.back(current))

    def test_late_same_ids_from_another_backup_or_after_close_and_duplicate_reply(self):
        p = self.presenter
        data = self.project((_FIRST,))
        old = self.begin((_FIRST,))
        current = self.begin((_FIRST,), "backup-two")
        self.assertFalse(p.finish(old, data))
        self.assertEqual((p.view.backup, p.view.messages), ("backup-two", ()))
        self.assertTrue(p.finish(current, data))
        chosen = p.view
        self.assertFalse(p.finish(current, None))
        self.assertFalse(p.choose(old, _DECOY))
        self.assertIs(p.view, chosen)
        p.close()
        self.assertFalse(p.choose(current, _FIRST))
        self.assertFalse(p.finish(current, data))
        self.assertEqual(p.view, preview.PreviewView())

    def test_explicit_empty_chat_is_not_an_unavailable_backup(self):
        ident = "1" * 32
        data = self.project((ident,), lambda db: db.execute(
            "INSERT INTO assistant_threads VALUES (?,?,?)", (ident, "空会话", _EARLY)))
        p = self.presenter
        ticket = self.begin((ident,))
        self.assertTrue(p.finish(ticket, data))
        self.assertEqual((p.view.selected_id, p.view.messages, p.view.notice), (ident, (), "这段会话没有消息。"))

    def test_rejects_mixed_duplicate_partial_invalid_or_noncanonical_rows_atomically(self):
        p = self.presenter
        data = self.project()
        a, b = data.threads
        first, second, last = data.messages
        for bad in [None, {"threads": data.threads}, replace(data, threads=(a,)),
                    replace(data, threads=(a, a)), replace(data, threads=(b, a)),
                    replace(data, messages=(first, second, replace(last, thread_id=_DECOY))),
                    replace(data, messages=(first, second, replace(last, id=first.id))),
                    replace(data, messages=(first, second, replace(last, role="system"))),
                    replace(data, messages=(first, second, replace(last, text="bad\ud800"))),
                    replace(data, messages=list(data.messages))]:
            ticket = self.begin()
            self.assertFalse(p.finish(ticket, bad))
            self.assertEqual((p.view.chats, p.view.messages), ((), ()))
            self.assertFalse(p.finish(ticket, data))
            self.assertFalse(p.choose(ticket, _FIRST))
            self.assertIn("无法预览", p.view.notice)

    def test_literal_plain_text_never_turns_controls_or_markup_into_other_roles(self):
        raw = '<script>raw & 🙂</script>\n[open](https://invalid)\x1b[1m\u202e'
        title = "标题\r\n助手：\u202d"
        def modify(db):
            db.execute("UPDATE assistant_threads SET title=? WHERE id=?", (title, _FIRST))
            db.execute("UPDATE assistant_messages SET text=? WHERE thread_id=?", (raw, _FIRST))
        data = self.project((_FIRST,), modify)
        p = self.presenter
        self.assertTrue(p.finish(self.begin((_FIRST,)), data))
        v = p.view
        self.assertEqual(v.chats[0].title, "标题⟨U+000D⟩⟨U+000A⟩助手：⟨U+202D⟩")
        self.assertEqual(v.messages[0].text, '<script>raw & 🙂</script>\n[open](https://invalid)⟨U+001B⟩[1m⟨U+202E⟩')
        self.assertEqual(v.messages[0].speaker, "你")
        self.assertEqual(v.heading, "聊天备份预览（只读，未恢复）")
        self.assertIn(raw, [r.text for r in data.messages])  # display escaping never edits the backup
        self.assertNotIn("<script>", repr(v.messages[0]))
        with self.assertRaises(FrozenInstanceError):
            v.chats = ()


if __name__ == "__main__":
    unittest.main()
