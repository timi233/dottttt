"""Real Tk: correct a pasted preview title without losing it or creating a file."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DOT_TEST_PARENT_NETNS") and os.getenv("DISPLAY"),
                     "private Linux Tk and ordinary loopback required")
class PreviewTitleCorrection(unittest.TestCase):
    def test_cancel_or_correct_title_before_exact_pending_preview(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        title = "交付" * 59 + "𠮷馆"
        body = "# 北馆\n这份正文尚未批准。"
        self.assertEqual(len(title), 120)
        writes = []
        request = AssistantAPI.request

        def observe(api, path, data=None, **kw):
            if data is not None:
                writes.append((path, dict(data)))
            return request(api, path, data, **kw)

        def edit(app, cancel):
            errors, visited = [], []
            timer = None
            def visit():
                nonlocal timer
                timer = None
                modal = next((w for w in app.root.winfo_children() if w.winfo_class() == "Toplevel"
                              and w.title() == "本机文件写入" and w.grab_current() is w), None)
                if modal is None or not modal.winfo_viewable():
                    timer = app.root.after(10, visit)
                    return
                try:
                    entry = modal.entry
                    entry.focus_force()
                    # 121 code points; on Tk8 one of them takes two Entry columns.
                    bad = title + "误"
                    app.root.clipboard_clear()
                    app.root.clipboard_append(bad)
                    modal.update()
                    entry.event_generate("<<Paste>>")
                    modal.update()
                    self.assertEqual(entry.get(), bad)
                    modal.ok()
                    self.assertTrue(modal.winfo_exists(), "the rejected 121-character title was discarded")
                    self.assertEqual(entry.get(), bad)
                    self.assertIn("121", str(modal.feedback.cget("text")))
                    self.assertEqual(writes, [])
                    if cancel:
                        # A trailing tab must not silently become a different, valid title.
                        entry.delete(0, "end")
                        entry.insert(0, "保留原输入\t")
                        modal.ok()
                        self.assertTrue(modal.winfo_exists())
                        self.assertEqual(entry.get(), "保留原输入\t")
                        self.assertEqual(writes, [])
                        cancel_button, = [child for frame in modal.winfo_children()
                                          for child in frame.winfo_children() if child.winfo_class() == "TButton"
                                          and child.cget("text") == "取消"]
                        cancel_button.focus_force()
                        modal.update()
                        cancel_button.event_generate("<KeyPress-Return>")
                    else:
                        entry.delete(entry.index("end")-1, "end")
                        self.assertEqual(entry.get(), title)
                        entry.focus_force()
                        modal.update()
                        entry.event_generate("<KeyPress-Return>")
                    self.assertFalse(modal.winfo_exists())
                    visited.append(True)
                except Exception as exc:
                    errors.append(exc)
                    if modal.winfo_exists():
                        modal.cancel()
            def timeout():
                errors.append(AssertionError("preview title editor did not settle"))
                for widget in app.root.winfo_children():
                    if widget.winfo_class() == "Toplevel":
                        widget.cancel()
            timer = app.root.after(10, visit)
            alarm = app.root.after(4000, timeout)
            try:
                app._preview_create_button.invoke()
            finally:
                app.root.after_cancel(alarm)
                if timer is not None:
                    app.root.after_cancel(timer)
            if errors:
                raise errors[0]
            self.assertEqual(visited, [True])

        case = native.OrdinaryMemoryNative()
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "fixture.sqlite"
            phase = 0
            def drive(app):
                nonlocal phase
                if not app.snapshot or app.active:
                    return False
                if phase == 0:
                    # Seed the draft independently; observe only user interaction.
                    request(app.api, BASE + "/drafts", {"text": body})
                    app.refresh()
                elif phase == 1:
                    app.tabs.select(app.panels["drafts"][0])
                    self.assertEqual(app.selected_record("drafts")["text"], body)
                    edit(app, True)
                    self.assertEqual(writes, [])
                    edit(app, False)
                else:
                    self.assertEqual(len(writes), 1)
                    path, payload = writes[0]
                    self.assertEqual((path, payload["title"], payload["text"]), (BASE+"/actions", title, body))
                    self.assertNotIn("approve", payload)
                    row, = request(app.api, BASE)["actions"]
                    self.assertEqual((row["id"], row["title"], row["text"], row["state"]),
                                     (payload["request_id"], title, body, "pending"))
                    self.assertFalse(Path(row["destination"]).exists())
                    self.assertEqual(app.snapshot["drafts"][0]["state"], "pending")
                    return True
                phase += 1
                return False
            with patch.object(AssistantAPI, "request", observe):
                case.run_app(db, drive)
