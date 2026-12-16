"""Actual native Tk and enrolled owner over the existing private TLS fixture."""
from time import monotonic, sleep
import gc
import tkinter as tk
import unittest
from unittest.mock import patch

from mobile_enrolled_conversation_scope import EnrolledConversationGrant
from mobile_native_enrolled_share_dialog import open_native_enrolled_conversation_review
from mobile_pairing_owner import PairedPhone
import test_mobile_enrolled_conversation_scope as enrolled


class NativeEnrolledShareDefaultTests(unittest.TestCase):
    def test_other_values_are_inert_without_inspecting_their_arguments(self):
        for value in (False, 1, None, "yes"):
            self.assertIsNone(open_native_enrolled_conversation_review(
                enabled=value, owner=object(), parent=object(), phone=object(), on_result=object()))


class NativeEnrolledShareTkTests(enrolled.EnrolledConversationKernel):
    def setUp(self):
        # Retire any detached Tcl widget cycles on the main thread after
        # the owned roots and service workers have been cleaned up.
        self.addCleanup(gc.collect)
        super().setUp()
        previous = tk._default_root
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("isolated native Tk display unavailable")
        self.addCleanup(self.close_root, previous)
        self.root.update()
        # The disposable X display has no window manager to activate the
        # owner window; the dialog itself still has to choose the safe button.
        self.root.focus_force()
        self.generation = 0
        self.results = []

    def close_root(self, previous):
        if self.root._tclCommands is not None:
            self.root.destroy()
        self.assertIs(tk._default_root, previous)

    def dialog(self, *, result=None, thread=None):
        self.root.update()
        phone, thread_id, selection = self.owner.phone(), thread or self.selected["id"], self.generation
        return open_native_enrolled_conversation_review(
            enabled=True, parent=self.root, owner=self.owner, phone=phone, thread_id=thread_id,
            selection_current=lambda chosen, identifier: (
                chosen is phone and identifier == thread_id and self.generation == selection),
            on_result=result or self.results.append)

    def pump(self, predicate):
        end = monotonic() + 4
        while monotonic() < end:
            self.root.update()
            if predicate():
                return
            sleep(.015)
        self.fail("native enrolled review did not reach its expected state")

    def test_real_native_positive_is_only_existing_boot_metadata(self):
        cookie = self.confirm()
        window = self.dialog()
        self.assertIsNotNone(window)
        self.root.update()
        self.assertEqual(window._device.cget("text"), self.owner.phone().label)
        self.assertEqual(window._thread_title.cget("text"), "当前会话：" + self.selected["title"])
        for text in ("发消息", "读取回复", "聊天原文", "附件", "记忆", "其他会话"):
            self.assertIn(text, window._excluded.cget("text"))
        for widget in (window._approve, window._decline, window._remaining, window._excluded, window._thread_title):
            self.assertTrue(widget.winfo_viewable())
            self.assertGreater(widget.winfo_height(), 14)
            self.assertLessEqual(widget.winfo_rootx() - window.window.winfo_rootx() + widget.winfo_width(),
                                 window.window.winfo_width())
        self.assertEqual(self.durable_scope(), [])
        self.assertEqual(self.boot(cookie), b"")
        self.assertEqual(self.results, [])
        self.assertIsNone(self.dialog())  # Double click is not a second review.

        window._approve.invoke()
        grant, = self.results
        self.assertIs(type(grant), EnrolledConversationGrant)
        self.assertEqual(grant.thread, self.selected["id"])
        self.assertEqual(self.durable_scope(), [(grant.thread, grant.expires)])
        self.status(cookie, grant)
        self.assertEqual(self.boot(cookie, path="/api/mobile/chat/send"), b"")
        self.assertEqual(self.boot(cookie, path="/api/mobile/chat/reply"), b"")
        raw = self.boot(cookie)
        self.assertNotIn(self.selected["title"].encode(), raw)
        self.assertNotIn(self.other["id"].encode(), raw)
        self.assertEqual([row["text"] for row in self.assistant.history(grant.thread)],
                         ["Existing original text stays on the desktop."])
        self.assertTrue(window.closed)
        self.assertIsNone(window._review)
        self.assertIsNone(self.owner._shown)
        window.close()
        self.assertEqual(self.results, [grant])

        decline_replacement = self.dialog(thread=self.other["id"])
        self.assertIsNotNone(decline_replacement)
        decline_replacement._decline.invoke()
        self.assertEqual(self.results, [grant, None])
        self.status(cookie, grant)  # Not approving a replacement preserves the original.

    def test_close_and_escape_never_grant_or_leave_a_comparison(self):
        cookie = self.confirm()
        window = self.dialog()
        self.root.update()
        self.assertIs(window.window.focus_get(), window._decline)
        window._decline.event_generate("<Return>")
        self.root.update()
        self.assertEqual(self.results, [None])
        self.assertIsNone(self.owner._shown)

        window = self.dialog()
        self.root.update()
        window._approve.focus_force()
        self.root.update()
        window._approve.event_generate("<Escape>")
        self.root.update()
        self.assertEqual(self.results, [None, None])

        window = self.dialog()
        window.window.tk.call(window.window.protocol("WM_DELETE_WINDOW"))
        self.assertEqual(self.results, [None, None, None])

        window = self.dialog()
        self.root.withdraw()
        self.pump(lambda: window.closed)
        self.assertEqual(self.results, [None, None, None, None])
        self.root.deiconify()
        window = self.dialog()
        self.root.destroy()
        self.assertTrue(window.closed)
        self.assertEqual(self.results, [None, None, None, None, None])
        self.assertIsNone(self.owner._shown)
        self.assertEqual(self.durable_scope(), [])
        self.assertEqual(self.boot(cookie), b"")

    def test_selection_revision_title_and_review_timeout_cannot_be_carried_over(self):
        cookie = self.confirm()
        window = self.dialog()
        self.generation += 2  # User selected another conversation and returned.
        window._approve.invoke()
        self.assertEqual(self.results, [None])
        self.assertIsNone(self.owner._shown)

        window = self.dialog()
        with self.assistant._tx(True):
            self.assistant._db.execute("UPDATE assistant_threads SET title=? WHERE id=?",
                                       ("Changed while open", self.selected["id"]))
        window._approve.invoke()  # The real owner transaction refuses.
        self.assertEqual(self.results, [None, None])

        with patch("mobile_native_enrolled_share_dialog.monotonic", return_value=10) as mock_clock:
            window = self.dialog()
            mock_clock.return_value = 70
            self.pump(lambda: window.closed)
        self.assertEqual(self.results, [None, None, None])
        self.assertEqual(self.durable_scope(), [])
        self.assertEqual(self.boot(cookie), b"")

    def test_pending_pairing_foreign_device_and_unsafe_label_do_not_open(self):
        self.assertIsNone(self.dialog())
        cookie = self.confirm()
        self.assertIsNone(open_native_enrolled_conversation_review(
            enabled=True, parent=self.root, owner=self.owner, phone=PairedPhone("0" * 32),
            thread_id=self.selected["id"], selection_current=lambda *_: True, on_result=self.results.append))
        with self.assistant._tx(True):
            self.assistant._db.execute("UPDATE assistant_threads SET title=? WHERE id=?",
                                       ("Label\nnot one visible title", self.selected["id"]))
        self.assertIsNone(self.dialog())
        self.assertIsNone(self.owner._shown)
        self.assertEqual(self.results, [])
        self.assertEqual(self.durable_scope(), [])
        self.assertEqual(self.boot(cookie), b"")

    def test_result_callback_failure_revokes_only_its_exact_grant(self):
        cookie = self.confirm()
        observed = []

        def refuse(grant):
            observed.append(grant)
            raise RuntimeError("synthetic result failure")

        window = self.dialog(result=refuse)
        window._approve.invoke()
        grant, = observed
        self.assertIs(type(grant), EnrolledConversationGrant)
        self.assertEqual(self.durable_scope(), [])
        self.assertEqual(self.boot(cookie), b"")


if __name__ == "__main__":
    unittest.main()
