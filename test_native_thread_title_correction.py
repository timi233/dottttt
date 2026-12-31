"""An overlong native conversation title stays editable; it is not an HTTP attempt."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DOT_TEST_PARENT_NETNS") and os.getenv("DISPLAY"),
                     "requires isolated Linux Tk and ordinary loopback")
class NamedConversationCorrection(unittest.TestCase):
    def test_rejected_paste_retains_exact_title_and_never_moves_draft_until_explicit_create(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        title = "北馆" * 79 + "𠮷印"
        rejected = title + "核"
        draft = "未发送：先复核南北馆的原始说明。"
        self.assertEqual((len(title), len(rejected)), (160, 161))
        real = AssistantAPI.request
        posts = []
        def wire(api, path, data=None, **options):
            if data is not None:
                posts.append((path, dict(data)))
            return real(api, path, data, **options)

        case = native.OrdinaryMemoryNative()
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "fixture.sqlite"
            phase = 0
            visits = []
            def open_and_paste(app, correct):
                seen, errors = [], []
                timer = None
                def visit():
                    nonlocal timer
                    timer = None
                    dialog = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                                   and w.winfo_viewable() and w.grab_current() is w), None)
                    if dialog is None:
                        timer = app.root.after(10, visit)
                        return
                    try:
                        entry = dialog.entry
                        seen.append(entry.get())
                        if len(seen) == 1:
                            entry.delete(0, "end")
                            entry.clipboard_clear()
                            entry.clipboard_append(rejected)
                            entry.event_generate("<<Paste>>")
                            self.assertEqual(entry.get(), rejected)
                            timer = app.root.after(10, visit)
                            dialog.ok()
                        elif len(seen) == 2:
                            self.assertEqual(entry.get(), rejected, "original title lost or truncated")
                            self.assertEqual(posts, [], "local correction already sent a create request")
                            if correct:
                                entry.delete(entry.index("end") - 1, "end")
                                self.assertEqual(entry.get(), title)
                                dialog.ok()
                            else:
                                dialog.cancel()
                        else:
                            self.fail("unexpected additional title prompt")
                    except Exception as exc:
                        errors.append(exc)
                        if dialog.winfo_exists():
                            dialog.cancel()
                def timeout():
                    errors.append(AssertionError("title editor did not settle"))
                    for w in app.root.winfo_children():
                        if w.winfo_class() == "Toplevel":
                            w.cancel()
                timer = app.root.after(10, visit)
                alarm = app.root.after(3500, timeout)
                try:
                    app.new_button.invoke()
                finally:
                    app.root.after_cancel(alarm)
                    if timer is not None:
                        app.root.after_cancel(timer)
                if errors:
                    raise errors[0]
                visits.append(seen)

            def drive(app):
                nonlocal phase
                if not app.snapshot or app.active:
                    return False
                if phase == 0:
                    app.compose.insert("1.0", draft)
                    open_and_paste(app, False)
                elif phase == 1:
                    self.assertEqual(posts, [], "invalid title was posted, then closed without retaining input")
                    self.assertEqual(visits, [["新会话", rejected]])
                    self.assertIsNone(app.chat_id)
                    self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                    open_and_paste(app, True)
                else:
                    self.assertEqual(visits, [["新会话", rejected], ["新会话", rejected]])
                    self.assertEqual(posts, [(BASE + "/threads", {"title": title})])
                    self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                    self.assertEqual([r["id"] for r in app.snapshot["threads"]], [app.chat_id])
                    return True
                phase += 1
                return False
            with patch.object(AssistantAPI, "request", wire):
                case.run_app(db, drive, discard_verified_text=True)
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("SELECT title FROM assistant_threads").fetchall(), [(title,)])
                self.assertEqual(conn.execute("SELECT count(*) FROM assistant_messages").fetchone(), (0,))
