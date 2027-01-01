"""Tab reads a newly selected follow-up from the top; Enter can still jump to the step."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private Tk and loopback required")
class NativeFollowupStatusNavigation(unittest.TestCase):
    def test_tab_starts_at_selected_status_and_refresh_preserves_read_position(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        db = Path(self.enterContext(TemporaryDirectory())) / "followups.sqlite"
        with closing(AssistantStore(db)) as store:
            closed = store.new_followup("东门交接", "逐条核对材料。\n" * 50)
            closed = store.complete_followup(closed["id"])
            opened = store.new_followup("西门交接", "逐条核对材料。\n" * 50)
            before = store.followups()

        calls, real = [], AssistantAPI.request
        def observe(api, path, data=None, **kw):
            calls.append((path, data is not None))
            return real(api, path, data, **kw)

        def visit(app):
            if not app.snapshot or app.active:
                return False
            frame, _, box, detail = app.panels["followups"]
            app.root.geometry("700x500")
            app.tabs.select(frame)
            app.compose.insert("1.0", "稍后再发送")
            box.focus_force()
            app.root.update()
            baseline = list(calls)
            for record, status in ((opened, "跟进状态：待跟进"), (closed, "跟进状态：已完成")):
                if record == closed:
                    box.event_generate("<Down>")
                    app.root.update()
                self.assertEqual(app.selected_record("followups")["id"], record["id"])
                box.event_generate("<Tab>")
                app.root.update()
                self.assertIs(app.root.focus_get(), detail)
                self.assertEqual(detail.index("insert"), "1.0", "Tab should read the status, not the trailing record ID")
                self.assertIsNotNone(detail.bbox("1.0"))
                detail.event_generate("<Shift-End>")
                app.root.update()
                self.assertEqual(detail.get("sel.first", "sel.last"), status)
                detail.event_generate("<Control-End>")
                app.root.update()
                at = detail.index("insert")
                self.assertIsNone(detail.bbox("1.0"))
                app.fill_panel("followups")
                app.root.update()
                self.assertEqual(detail.index("insert"), at)
                self.assertIsNone(detail.bbox("1.0"), "an unchanged overview must not reset reading")
                detail.event_generate("<KeyPress-ISO_Left_Tab>")
                app.root.update()
                self.assertIs(app.root.focus_get(), box)
            box.event_generate("<Return>")
            app.root.update()
            self.assertIs(app.root.focus_get(), detail)
            self.assertEqual(detail.get("insert", "insert+4c"), "逐条核对")
            self.assertEqual(calls, baseline)
            self.assertEqual(app.compose.get("1.0", "end-1c"), "稍后再发送")
            return True

        with patch.object(AssistantAPI, "request", observe):
            native.OrdinaryMemoryNative().run_app(db, visit, discard_verified_text=True)
        with closing(AssistantStore(db)) as store:
            self.assertEqual(store.followups(), before)
        self.assertFalse(any(post for _, post in calls))
