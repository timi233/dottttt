"""Actual private Tk controls and synthetic metadata/frames; NO Darwin chooser."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import gc
from hashlib import sha256
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from time import monotonic
import tkinter as tk
import unittest
from unittest.mock import patch

from ordinary_history_archive import encode_history
from evidence.desktop.macos_archive_native_review_candidate import (
    open_export_review_candidate, open_held_archive_review_candidate,
)
from evidence.desktop.macos_archive_export_consent_candidate import ExportConsentSession, ExportPermit, ExportSnapshot


ROWS = (("user", "原文 <b>不是网页</b>\n第二行 🌊"), ("assistant", "http://example.invalid\n只读文字"))
TITLE = "同名会话"


class NativeReviewTest(unittest.TestCase):
    def setUp(self):
        previous = tk._default_root
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("private native Tk display unavailable")
        self.addCleanup(self.close_root, previous)
        self.root.geometry("900x600")
        self.root.update()
        self.root.focus_force()

    def close_root(self, previous):
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self.root = None
        gc.collect()
        self.assertIs(tk._default_root, previous)


@unittest.skipUnless(
    os.name == "posix" and all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW"))
    and os.stat in os.supports_dir_fd and os.stat in os.supports_follow_symlinks,
    "POSIX directory descriptors and no-follow relative stat are required for export review",
)
class ExportReviewNative(NativeReviewTest):
    def setUp(self):
        super().setUp()
        self.temp = self.enterContext(TemporaryDirectory(prefix="archive-native-review-"))
        self.anchor = Path(self.temp).resolve(strict=True)
        self.selected = self.anchor / "archives"
        self.selected.mkdir(mode=0o700)
        self.anchor.chmod(0o700)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        self.anchor_fd, self.selected_fd = os.open(self.anchor, flags), os.open(self.selected, flags)
        self.addCleanup(os.close, self.anchor_fd)
        self.addCleanup(os.close, self.selected_fd)
        self.owner = object()
        self.snapshot = ExportSnapshot("a"*32, 1, b"x"*32, (1,2), TITLE, ROWS)
        self.session = ExportConsentSession(snapshot_reader=lambda: self.snapshot, current_owner=lambda: self.owner,
                            anchor_fd=self.anchor_fd, selected_fd=self.selected_fd, anchor_absolute=str(self.anchor))
        self.addCleanup(self.session.cancel)

    def open_view(self):
        view = open_export_review_candidate(enabled=True, synthetic_fixture=True, parent=self.root, session=self.session)
        self.assertIsNotNone(view)
        self.addCleanup(view.close)
        return view

    def prepare(self, view, leaf="聊天记录-1.json"):
        view._leaf_var.set(leaf)
        view._prepare.invoke()
        return view._shown

    def assert_no_write(self):
        self.assertEqual(list(self.selected.iterdir()), [])

    def test_fixed_new_leaf_review_exact_title_digest_and_one_use_before_any_publish(self):
        from evidence.desktop import macos_archive_export_bridge as bridge
        with patch.object(bridge, "_export_from_layout", side_effect=AssertionError("never publish")), \
             patch("tkinter.filedialog.asksaveasfilename", side_effect=AssertionError("never follow picker path")), \
             patch("os.open", side_effect=AssertionError("no path open while UI reviews")):
            view = self.open_view()
            self.assertIsNone(self.session._review)
            self.assertIsNone(self.session._permit)
            self.assertIsNone(open_export_review_candidate(enabled=True, synthetic_fixture=True,
                                                            parent=self.root, session=self.session))
            self.assertIsNone(self.prepare(view, "/tmp/not-an-archive-name.json"))
            with patch.object(self.session, "prepare", side_effect=AssertionError("overlong before owner")):
                self.assertIsNone(self.prepare(view, "a" * 256 + ".json"))
            shown = self.prepare(view)
            self.assertIsNotNone(shown)
            self.assertIs(self.session._review, shown)
            self.assertIsNone(self.session._permit)
            meta = view._meta.get("1.0", "end-1c")
            raw = encode_history(TITLE, ROWS)
            for expected in (str(self.selected / shown.leaf), TITLE, "aaaaaaaa", str(len(raw)),
                             sha256(raw).hexdigest()):
                self.assertIn(expected, meta)
            content = view._body.get("1.0", "end-1c")
            for role, text in ROWS:
                self.assertIn(text, content)
            self.assertEqual(view._body.cget("state"), "disabled")
            view.window.geometry("360x420")
            self.root.update()
            for button in (view._cancel, view._approve):
                self.assertTrue(button.winfo_viewable())
                self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                     view.window.winfo_rooty() + view.window.winfo_height())
            view._approve.invoke()
            self.assertIsNone(view.window)
            self.assertIsNone(self.session._permit, "human click is not the owner handoff yet")
            self.assertIsNone(open_export_review_candidate(enabled=True, synthetic_fixture=True,
                                                            parent=self.root, session=self.session))
            with ThreadPoolExecutor(max_workers=1) as other:
                self.assertIsNone(other.submit(view.take_confirmation, session=self.session).result(2))
            permit = view.take_confirmation(session=self.session)
            self.assertIs(type(permit), ExportPermit)
            self.assertIsNone(view.take_confirmation(session=self.session))
            self.assertIsNone(view._shown)
        self.assert_no_write()

    def test_aba_leaf_stale_button_cancel_and_source_change_between_human_click_and_handoff(self):
        view = self.open_view()
        old = self.prepare(view)
        view._leaf_var.set("另一条.json")
        view._leaf_var.set(old.leaf)
        self.assertIsNone(view._shown)
        self.assertIsNone(self.session._review)
        current = self.prepare(view, old.leaf)
        self.assertIsNot(current, old)
        view.confirm(old)
        self.assertIsNone(self.session._permit)
        self.assertIs(view._shown, current)
        view._approve.invoke()
        # Identical title/text but a different source selection epoch is not
        # the old native review. Even post-click handoff refuses it.
        self.snapshot = replace(self.snapshot, selection_epoch=2)
        self.assertIsNone(view.take_confirmation(session=self.session))
        next_view = self.open_view()
        self.prepare(next_view)
        next_view._cancel.invoke()
        self.assertIsNone(next_view.take_confirmation(session=self.session))
        self.assertIsNone(self.session._permit)
        self.assert_no_write()

    def test_exact_directory_change_and_timeout_refuse_and_no_default_route(self):
        view = self.open_view()
        self.prepare(view)
        view._approve.invoke()
        # Replace the named directory while the exact selected fd stays alive.
        former = self.anchor / "former"
        self.selected.rename(former)
        self.selected.mkdir(mode=0o700)
        try:
            self.assertIsNone(view.take_confirmation(session=self.session))
            self.assert_no_write()
            self.assertEqual(list(former.iterdir()), [])
        finally:
            self.selected.rmdir()
            former.rename(self.selected)
        next_view = self.open_view()
        self.prepare(next_view)
        self.session._deadline = monotonic() - 1
        next_view._approve.invoke()
        self.assertIsNone(next_view.take_confirmation(session=self.session))
        self.assert_no_write()
        self.assertIsNone(open_export_review_candidate(enabled=False, parent=object(), session=object()))
        self.assertIsNone(open_export_review_candidate(enabled=True, synthetic_fixture=1,
                                                         parent=object(), session=object()))


class HeldFrameNative(NativeReviewTest):
    ident = (123, 456)
    raw = encode_history(TITLE, ROWS)

    def frame(self, data=None, identity=None):
        body = self.raw if data is None else data
        dev, ino = self.ident if identity is None else identity
        return struct.pack(">8sQQI32s", b"PAHREAD1", dev, ino, len(body), sha256(body).digest()) + body

    def open_view(self, **overrides):
        return open_held_archive_review_candidate(**(dict(enabled=True, synthetic_fixture=True, parent=self.root,
                              returncode=0, stdout=self.frame(), stderr=b"", expected_identity=self.ident) | overrides))

    def test_verified_candidate_frame_requires_explicit_confirmation_and_literal_sink(self):
        with patch("os.open", side_effect=AssertionError("no file opens")), \
             patch("socket.socket", side_effect=AssertionError("no connection")), \
             patch("tkinter.filedialog.askopenfilename", side_effect=AssertionError("no path acquisition")):
            view = self.open_view()
            self.assertIsNotNone(view)
            self.addCleanup(view.close)
            self.assertEqual(view._reader.get("1.0", "end-1c"), "")
            shown = view._meta.get("1.0", "end-1c")
            for value in ("123 / 456", TITLE, sha256(self.raw).hexdigest(), str(len(self.raw))):
                self.assertIn(value, shown)
            view.window.geometry("360x420")
            self.root.update()
            self.assertTrue(view._approve.winfo_viewable())
            self.assertLessEqual(view._approve.winfo_rooty() + view._approve.winfo_height(),
                                 view.window.winfo_rooty() + view.window.winfo_height())
            view._approve.invoke()
            content = view._reader.get("1.0", "end-1c")
            self.assertEqual(view._reader.cget("state"), "disabled")
            self.assertIsNone(view._shown)
            for role, text in ROWS:
                self.assertIn(text, content)
            view._reader.event_generate("<KeyPress>", keysym="X")
            self.root.update()
            self.assertEqual(view._reader.get("1.0", "end-1c"), content)

    def test_invalid_identity_digest_status_or_unapproved_frame_has_no_view(self):
        good = self.frame()
        for overrides in ({"returncode":1}, {"stderr":b"data"}, {"expected_identity":(123, 457)},
                          {"stdout":good[:-1]}, {"stdout":good + b"extra"}, {"synthetic_fixture":1},
                          {"stdout":good[:-2] + b"x\n"}):
            with self.subTest(case=tuple(overrides)):
                self.assertIsNone(self.open_view(**overrides))
        self.assertEqual(self.root.winfo_children(), [])

    def test_closed_or_expired_preview_cannot_render_message(self):
        view = self.open_view()
        self.assertIsNotNone(view)
        shown = view._shown
        view.close()
        view.confirm(shown)
        self.assertIsNone(view._reader)
        other = self.open_view()
        other._expires = monotonic() - 1
        other._approve.invoke()
        self.assertIsNone(other.window)
        self.assertIsNone(other._reader)


if __name__ == "__main__":
    unittest.main()
