"""The draft review list distinguishes similar and identical local records before a decision."""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "isolated real Tk/HTTP required")
class NativeDraftCaptions(unittest.TestCase):
    def test_choose_the_draft_with_the_changed_destination_without_deciding(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        drafts = BASE + "/drafts"
        head = "交付通知草稿：请按原计划准备材料。" * 5
        tail = "。后续联络方式不变。" * 10
        bodies = [head + place + tail for place in ("东门集合", "西门集合", "西门集合")]
        real, records, calls = AssistantAPI.request, [], []
        phase = 0

        def observe(api, path, data=None, **kwargs):
            calls.append((path, data is not None))
            return real(api, path, data, **kwargs)

        def visit(app):
            nonlocal phase
            if not app.snapshot or app.active:
                return False
            if phase == 0:
                records.extend(real(app.api, drafts, {"text": body}) for body in bodies)
                app.compose.insert("1.0", "未发送的独立草稿")
                phase = 1
                app.refresh()
                return False
            app.root.geometry("700x500")
            frame, _, box, detail = app.panels["drafts"]
            app.tabs.select(frame)
            app.root.update()
            before = list(calls)
            ids = [r["id"] for r in app.snapshot["drafts"]]
            labels = dict(zip(ids, box.get(0, "end")))
            east, west1, west2 = (r["id"] for r in records)
            self.assertIn("东门集合", labels[east], "the destination is hidden by a common prefix")
            self.assertIn("西门集合", labels[west1])
            self.assertIn("西门集合", labels[west2])
            self.assertIn(west1[:8], labels[west1])
            self.assertIn(west2[:8], labels[west2])
            self.assertNotEqual(labels[west1], labels[west2])
            from tkinter.font import Font
            font = Font(root=app.root, font=box.cget("font"))
            for ident, phrase in ((east, "东门集合"), (west1, "西门集合"), (west2, "西门集合")):
                caption = labels[ident]
                self.assertLess(font.measure(caption[:caption.index(phrase) + len(phrase)]), box.winfo_width() - 8)
            at = ids.index(west1)
            box.selection_clear(0, "end")
            box.selection_set(at)
            box.event_generate("<<ListboxSelect>>")
            app.root.update()
            self.assertEqual(app.selected_record("drafts")["id"], west1)
            self.assertIn(bodies[1], detail.get("1.0", "end-1c"))
            app.fill_panel("drafts")
            self.assertEqual(app.selected_record("drafts")["id"], west1)
            self.assertEqual(before, calls, "browsing and choosing a caption must not issue requests")
            self.assertEqual(app.compose.get("1.0", "end-1c"), "未发送的独立草稿")
            self.assertTrue(all(real(app.api, drafts + "/" + r["id"])["state"] == "pending" for r in records))
            return True

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp) / "synthetic.sqlite", visit, discard_verified_text=True)
