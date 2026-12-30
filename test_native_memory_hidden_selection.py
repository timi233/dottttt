"""Clearing a local filter must not hand Edit to the first unrelated memory."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import memory_match
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "isolated native X11 and loopback required")
class HiddenMemorySelection(unittest.TestCase):
    def test_clear_restores_exact_old_row_and_one_explicit_save(self):
        self.exercise(remove=False)

    def test_clear_never_selects_neighbor_after_hidden_row_deleted(self):
        self.exercise(remove=True)

    def exercise(self, *, remove):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        note = BASE + "/memory"
        real = AssistantAPI.request
        old, other = "交接：东馆只在下午开放", "交接：西馆只在上午开放"
        correction = "交接：东馆只在周五下午开放"
        records, posts = [], []
        phase = 0

        def observe(api, path, data=None, **kwargs):
            if data is not None:
                posts.append((path, data.copy()))
            return real(api, path, data, **kwargs)

        def flow(app):
            nonlocal phase
            if not app.snapshot or app.active:
                return False
            frame, box, detail = ui.open_panel(app)
            if phase == 0:
                records.extend(real(app.api, note, {"text": text}) for text in (old, other))
                app.refresh()
            elif phase == 1:
                self.assertEqual([r["id"] for r in app._memory_rows], [r["id"] for r in records[::-1]])
                box.selection_clear(0, "end")
                box.selection_set(1)
                box.event_generate("<<ListboxSelect>>")
                self.assertEqual(app.selected_record("memory"), records[0])
                with patch.object(app.api, "request", side_effect=AssertionError("search is local")):
                    app._memory_search_entry.insert(0, "西馆")
                    self.assertEqual(tuple(box.get(0, "end")), (other,))
                    self.assertIsNone(app.selected_record("memory"))
                    self.assertTrue(all(b.instate(["disabled"]) for b in app._memory_buttons))
                if remove:
                    ident = records[0]["id"]
                    real(app.api, note, {"id": ident, "delete": True, "if_match": memory_match(ident, old)})
                app.refresh()  # A real background overview while the chosen ID is invisible.
            elif phase == 2:
                self.assertIsNone(app.selected_record("memory"))
                with patch.object(app.api, "request", side_effect=AssertionError("clearing is local")):
                    ui.click(frame, "清除查找")
                    if remove:
                        self.assertIsNone(app.selected_record("memory"), "hidden deleted note must not select its neighbor")
                        self.assertTrue(all(b.instate(["disabled"]) for b in app._memory_buttons))
                        self.assertNotIn(other, detail.get("1.0", "end-1c"))
                    else:
                        chosen = app.selected_record("memory")
                        self.assertEqual((chosen or {}).get("text"), old,
                                         "clearing search must not silently change which note Edit will modify")
                        self.assertEqual(chosen["id"], records[0]["id"])
                        self.assertEqual(detail.get("1.0", "end-1c"), old)
                self.assertEqual(posts, [])
                if not remove:
                    ui.edit_dialog(app, "编辑所选", title="编辑记忆", default=old, value=correction)
            else:
                if remove:
                    self.assertEqual(posts, [])
                    self.assertEqual(real(app.api, BASE)["memory"], [records[1]])
                else:
                    self.assertEqual([(p, d["id"], d["text"]) for p, d in posts],
                                     [(note, records[0]["id"], correction)])
                    self.assertCountEqual(real(app.api, BASE)["memory"],
                                          [dict(records[0], text=correction), records[1]])
                return True
            phase += 1
            return False

        with TemporaryDirectory() as tmp, patch.object(AssistantAPI, "request", observe), patch(
                "server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(Path(tmp) / "notes.sqlite", flow)
