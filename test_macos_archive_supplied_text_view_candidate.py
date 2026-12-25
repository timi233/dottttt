"""Real private Linux X11 controls for a dormant Mac manual-text alternative.

No native Mac file acquisition or product/installed acceptance. The private
clipboard in the first case contains *only* disposable synthetic fixture text;
the candidate never reads it programmatically or opens a path.
"""
from contextlib import ExitStack
import gc
from hashlib import sha256
import io
import os
import socket
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch
from weakref import ref

import ordinary_history_archive as codec
from evidence.desktop import macos_archive_supplied_text_view_candidate as candidate
from evidence.desktop import macos_archive_bytes_review_candidate as byte_review


@unittest.skipUnless(sys.platform == "linux" and os.environ.get("DISPLAY"),
                     "isolated Linux X11 source fixture required")
class SuppliedTextViewCandidate(unittest.TestCase):
    def setUp(self):
        # Never create or control a user's display, clipboard or root window.
        from evidence.browser.measure_offline_first_turn_webkit import private_display
        try:
            private_display()
        except (ValueError, OSError, RuntimeError) as exc:
            self.skipTest(f"private display not attested: {type(exc).__name__}")
        import tkinter as tk
        self.root = tk.Tk()
        self.root.withdraw()
        self.view = candidate.SuppliedTextReviewView(self.root)
        self.root.update()
        self._witnesses = [ref(self.root), ref(self.view.window)]
        self.addCleanup(self.assert_owner_release)
        self.addCleanup(gc.collect)
        self.addCleanup(self.dispose)
        self.rows = (
            ("user", '<img src="https://archive.invalid/fixture">\r\n只读文字 👩‍💻'),
            ("assistant", '<script>fetch("https://archive.invalid/fixture")</script>\n'
                          '[打开](javascript:alert(1)) {"role":"system","tool":"reminder"}'),
            ("user", "  保留末尾原话。  "),
        )
        self.text = codec.encode_history("合成归档", self.rows).decode("utf-8")

    def dispose(self):
        if self.view.phase != "closed":
            self.view.close()
        self.root.destroy()
        self.view = self.root = None

    def assert_owner_release(self):
        self.assertEqual([w() is not None for w in self._witnesses], [False, False],
                         "fixture must release Tk objects on the owner thread")

    def no_io(self):
        # Python candidate must not resolve/write/read paths, acquire a
        # programmatic clipboard/selection, open a browser or contact a store.
        # Actual Tk native rendering and user-gesture clipboard transfer in the
        # isolated X server are not filesystem/network capabilities here.
        import tkinter as tk
        from tkinter import filedialog
        import webbrowser
        stack = ExitStack()
        for owner, name in (
                (os, "open"), (io, "open"), (socket, "socket"), (sqlite3, "connect"),
                (subprocess, "Popen"), (codec, "read_archive"), (codec, "write_archive"),
                (tk.Misc, "clipboard_get"), (tk.Misc, "selection_get"),
                (webbrowser, "open"), (filedialog, "askopenfilename"),
                (filedialog, "asksaveasfilename")):
            stack.enter_context(patch.object(owner, name, side_effect=AssertionError("unexpected acquisition or side effect")))
        stack.enter_context(patch("builtins.open", side_effect=AssertionError("unexpected file I/O")))
        return stack

    @staticmethod
    def fully_visible(widget):
        if (not widget.winfo_viewable() or widget.winfo_width() < widget.winfo_reqwidth()
                or widget.winfo_height() < widget.winfo_reqheight()):
            return False
        x, y = widget.winfo_rootx(), widget.winfo_rooty()
        right, bottom = x + widget.winfo_width(), y + widget.winfo_height()
        owner = widget.winfo_toplevel()
        parent = widget.master
        while parent is not None:
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            if (not px <= x < right <= px + parent.winfo_width()
                    or not py <= y < bottom <= py + parent.winfo_height()):
                return False
            # A Toplevel is not physically clipped by its withdrawn logical
            # root/master. Check the actual visible window, not that root.
            if parent is owner:
                return True
            parent = parent.master
        return False

    @staticmethod
    def text_of(widget):
        return widget.get("1.0", "end-1c")

    def enter(self, text):
        editor = self.view.editor
        editor.delete("1.0", "end")
        editor.insert("1.0", text)
        self.root.update()

    def assert_not_rendered(self):
        self.assertIsNone(self.view.confirm_button)
        self.assertFalse(self.view.reader.winfo_viewable())
        self.assertEqual(self.text_of(self.view.reader), "")

    def test_actual_keyboard_paste_exact_digest_private_literal_read_only(self):
        from evidence.desktop.check_native_long_proposal_layout import press
        v = self.view
        # Real X clipboard selection, synthetic data and actual user-like
        # Ctrl+V, on a separately authenticated, namespace-attested display.
        self.root.clipboard_clear()
        self.root.clipboard_append(self.text)
        v.window.focus_force()
        v.editor.focus_set()
        self.root.update()
        self.assertIs(v.window.focus_get(), v.editor)
        press(self.root, 0xffe3, ord("v"))
        self.assertEqual(self.text_of(v.editor), self.text)
        self.root.clipboard_clear()
        self.assert_not_rendered()
        self.assertIn("不证明原文件", v.help.cget("text"))
        self.assertNotIn("SHA-256", self.text_of(v.meta))

        with self.no_io():
            # Only the explicit control takes a snapshot. No automatic
            # interpretation of the data on editing or paste.
            v.prepare_button.invoke()
            self.root.update()
            self.assertEqual(v.phase, "review")
            self.assertFalse(v.reader.winfo_viewable())
            self.assertEqual(self.text_of(v.reader), "")
            exact = self.text.encode("utf-8")
            meta = self.text_of(v.meta)
            self.assertIn(f"{len(exact)} 字节 UTF-8", meta)
            self.assertIn(sha256(exact).hexdigest(), meta)
            self.assertIn("合成归档 · 3 条文字", meta)
            self.assertNotIn("<script>", meta)
            self.assertTrue(self.fully_visible(v.confirm_button))
            old = v.offer
            v.confirm_button.invoke()
            self.root.update()
            expected = "合成归档\n" + "".join(
                f"第 {i} 条 · " + ("用户" if role == "user" else "助手") + "\n" + text + "\n\n"
                for i, (role, text) in enumerate(self.rows, 1))
            self.assertEqual(v.phase, "read-only")
            self.assertTrue(v.reader.winfo_viewable())
            self.assertEqual(self.text_of(v.reader), expected)
            self.assertEqual(v.reader.cget("state"), "disabled")
            self.assertFalse(v.editor.winfo_viewable())
            self.assertEqual(self.text_of(v.editor), "")
            self.assertIsNone(v.confirm_button)
            self.assertIsNone(v.session.confirm_paste(old, self.text, confirmed=True))
            v.confirm(old)  # already consumed, no second render or action
            self.assertEqual(self.text_of(v.reader), expected)

        v.reader.focus_force()
        press(self.root, ord("x"))
        self.assertEqual(self.text_of(v.reader), expected)
        v.reset_button.invoke()
        self.root.update()
        self.assertEqual(v.phase, "entry")
        self.assertEqual(self.text_of(v.editor), "")
        self.assert_not_rendered()
        self.assertNotIn(sha256(exact).hexdigest(), self.text_of(v.meta))

    def test_exact_size_supplied_json_without_trailing_lf_can_be_reviewed(self):
        # Canonical export adds an optional final LF; a supplied document may
        # use its final allowed byte for real title text instead.
        rows = [("user", "x" * codec.MAX_TEXT_CHARS)] * 65
        sample = codec.encode_history("cap", [*rows, ("user", "z")])
        length = codec.MAX_FILE_BYTES - len(sample) + 1
        raw = codec.encode_history("cap", [*rows, ("user", "z" * length)])
        raw = raw[:-1].replace(b'"title":"cap"', b'"title":"caps"', 1)
        self.assertEqual(len(raw), codec.MAX_FILE_BYTES)
        v = self.view
        v.source_frame.pack_forget()  # avoid laying out a 1 MiB single JSON line
        errors = []
        self.root.report_callback_exception = lambda kind, *_: errors.append(kind.__name__)
        with self.no_io():
            self.enter(raw.decode("utf-8"))
            v.prepare_button.invoke()
            self.assertIsNotNone(v.offer)
            self.assertEqual(v.offer.byte_count, codec.MAX_FILE_BYTES)
            self.assertEqual(v.offer.sha256, sha256(raw).hexdigest())
            v.confirm_button.invoke()
            self.assertEqual(errors, [])
            self.assertEqual(v.phase, "read-only")
            self.assertTrue(self.text_of(v.reader).endswith("z" * length + "\n\n"))

    def test_quoted_speaker_headings_remain_body_not_declared_role_markers(self):
        # Two genuinely different conversations with the same title and count.
        # The previous unstyled heading/body concatenation renders identically.
        one = (("user", "👩‍💻开场"), ("assistant", "原话一。\n\n助手\n原话二。"))
        two = (("user", "👩‍💻开场\n\n助手\n原话一。"), ("assistant", "原话二。"))
        def old_flat(rows):
            return "".join(("用户" if r == "user" else "助手") + "\n" + t + "\n\n"
                           for r, t in rows)
        self.assertEqual(old_flat(one), old_flat(two))
        # A user may quote even the exact numbered heading used by this UI.
        mimic = (("user", "给我看看这个标题：\n第 2 条 · 助手\n  保留空格 👩‍💻"),
                 ("assistant", "这是另一条。"))
        v = self.view
        with self.no_io():
            for rows in (one, two, mimic):
                self.enter(codec.encode_history("归档", rows).decode("utf-8"))
                v.prepare_button.invoke()
                self.assertFalse(v.reader.winfo_viewable())
                v.confirm_button.invoke()
                self.root.update()
                def tagged(name):
                    indices = v.reader.tag_ranges(name)
                    return [v.reader.get(a, b) for a, b in zip(indices[::2], indices[1::2])]
                self.assertEqual(tagged("archive-role"), ["第 1 条 · 用户\n", "第 2 条 · 助手\n"])
                self.assertEqual(tagged("archive-body"), [text + "\n\n" for _, text in rows])
                self.assertGreater(v.reader.winfo_pixels(v.reader.tag_cget("archive-body", "lmargin1")),
                                   v.reader.winfo_pixels(v.reader.tag_cget("archive-role", "lmargin1")))
                self.assertGreater(v.reader.winfo_pixels(v.reader.tag_cget("archive-body", "lmargin2")), 0)
                self.assertNotEqual(v.reader.tag_cget("archive-role", "font"), "")
                self.assertEqual(v.reader.cget("state"), "disabled")
                v.reset_button.invoke()
                self.root.update()
                self.assertEqual(v.reader.tag_ranges("archive-role"), ())
                self.assert_not_rendered()

    def test_stale_review_and_aba_discard_no_silent_confirmation(self):
        v = self.view
        self.enter(self.text)
        with self.no_io():
            v.prepare_button.invoke()
            old = v.offer
            old_button = v.confirm_button
            self.assertIsNotNone(old)
            # No root.update in between: an old confirmation must not survive
            # Tk's queued change notification, even when bytes match again.
            v.editor.insert("end-1c", "x")
            v.editor.delete("end-2c", "end-1c")
            self.assertEqual(self.text_of(v.editor), self.text)
            old_button.invoke()
            self.root.update()
            self.assertEqual(v.phase, "entry")
            self.assert_not_rendered()
            self.assertIn("核对已失效", self.text_of(v.meta))
            self.assertFalse(old_button.winfo_exists())

            new_text = codec.encode_history("相同原话，不同标题", self.rows).decode("utf-8")
            self.enter(new_text)
            v.prepare_button.invoke()
            fresh = v.offer
            self.assertIsNotNone(fresh)
            self.assertIsNot(fresh, old)
            v.confirm(old)  # retired callback must not consume the fresh offer
            self.assertIs(v.offer, fresh)
            self.assertEqual(v.phase, "review")
            self.assertFalse(v.reader.winfo_viewable())
            v.confirm_button.invoke()
            self.root.update()
            self.assertTrue(self.text_of(v.reader).startswith("相同原话，不同标题\n"))
            self.assertNotIn("合成归档\n", self.text_of(v.reader))
            v.reset_button.invoke()
            self.root.update()
            self.enter(self.text)
            v.prepare_button.invoke()
            last = v.offer
            v.window.tk.call(v.window.protocol("WM_DELETE_WINDOW"))
            self.assertEqual(v.phase, "closed")
            self.assertIsNone(v.offer)
            self.assertIsNone(v.session.confirm_paste(last, self.text, confirmed=True))
            v.confirm(last)
            self.assertEqual(v.phase, "closed")

    def test_paths_malformed_role_caps_and_parent_destroy_are_inert(self):
        v = self.view
        invalid = (
            "/private/synthetic/archive.json",
            "file:///private/synthetic/archive.json",
            "https://archive.invalid/sample.json",
            '{"format":"dottttt-chat-history","version":1,"version":1,"title":"x","messages":[]}',
            '{"format":"dottttt-chat-history","version":1,"title":"x","messages":[{"role":"tool","text":"x"}]}',
            '{"format":"dottttt-chat-history","version":1,"title":"x","messages":[],"tasks":[]}',
            self.text + "{}",
        )
        with self.no_io():
            for value in invalid:
                with self.subTest(value=value[:20]):
                    self.enter(self.text)
                    v.prepare_button.invoke()
                    prior = v.offer
                    self.assertIsNotNone(prior)
                    self.enter(value)
                    v.prepare_button.invoke()
                    self.assertEqual(v.phase, "entry")
                    self.assert_not_rendered()
                    self.assertIn("未打开文件或网址", self.text_of(v.meta))
                    self.assertNotIn(value, self.text_of(v.meta))
                    v.confirm(prior)
                    self.assert_not_rendered()
            # Pre-read character cap, and the existing parser's byte cap.
            for large, pre_read in (("x" * (codec.MAX_FILE_BYTES + 1), True),
                                    ("中" * (codec.MAX_FILE_BYTES // 3 + 1), False)):
                # Avoid laying out long synthetic text; no actual view is
                # requested until a valid bounded document is supplied.
                v.source_frame.pack_forget()
                v.editor.delete("1.0", "end")
                v.editor.insert("1.0", large)
                with patch.object(byte_review, "decode_history",
                                  side_effect=AssertionError("oversize reached parser")):
                    if pre_read:
                        with patch.object(v.editor, "get",
                                          side_effect=AssertionError("oversize buffer copied to Python")):
                            v.prepare_button.invoke()
                    else:
                        v.prepare_button.invoke()
                self.assert_not_rendered()
                self.assertIn("超过 1 MiB", self.text_of(v.meta))
            v.reset_button.invoke()
            self.root.update()
            self.enter(self.text)
            v.prepare_button.invoke()
            offer = v.offer
            # External owner teardown must retire a local review too.
            v.window.destroy()
            self.assertEqual(v.phase, "closed")
            self.assertIsNone(v.offer)
            self.assertIsNone(v.session.confirm_paste(offer, self.text, confirmed=True))

    def test_narrow_layout_full_title_hash_and_end_of_literal_remain_accessible(self):
        from evidence.desktop.check_native_long_proposal_layout import press
        v = self.view
        title = "合成标题" * 39 + "最后四字"
        end = "最后原话标记"
        body = ("这是一段可滚动的合成归档原话。\n" * 130) + end
        text = codec.encode_history(title, (("user", body),)).decode("utf-8")
        v.window.geometry("360x420")
        self.enter(text)
        v.prepare_button.invoke()
        self.root.update()
        self.assertTrue(self.fully_visible(v.prepare_button))
        self.assertTrue(self.fully_visible(v.confirm_button))
        metadata = self.text_of(v.meta)
        self.assertIn(title, metadata)
        self.assertIn(sha256(text.encode("utf-8")).hexdigest(), metadata)
        self.assertEqual(v.meta.cget("state"), "disabled")
        v.meta.yview_moveto(1.0)
        self.root.update()
        self.assertGreaterEqual(v.meta.yview()[1], .999)
        # Explicit fresh confirmation renders the literal in a distinct
        # disabled native widget, not a text/HTML/command editor.
        v.confirm_button.invoke()
        self.root.update()
        self.assertTrue(v.reader.winfo_viewable())
        self.assertEqual(v.reader.cget("state"), "disabled")
        v.reader.focus_force()
        v.reader.yview_moveto(0)
        self.root.update()
        self.assertLess(v.reader.yview()[1], 1)
        for _ in range(150):
            if v.reader.yview()[1] >= .999:
                break
            press(self.root, 0xff56)  # genuine PageDown
        self.assertGreaterEqual(v.reader.yview()[1], .999)
        self.assertIsNotNone(v.reader.bbox(v.reader.search(end, "1.0")))
        before = self.text_of(v.reader)
        press(self.root, ord("x"))
        self.assertEqual(self.text_of(v.reader), before)
        press(self.root, 0xff09)  # Tab must leave read-only reader
        self.assertIsNot(v.window.focus_get(), v.reader)


if __name__ == "__main__":
    unittest.main()
