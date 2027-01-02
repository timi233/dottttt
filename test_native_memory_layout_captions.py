"""Distinct saved formatting that folds to the same list caption stays identifiable."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private X11 display and loopback required")
class MemoryLayoutCaptions(unittest.TestCase):
    def test_distinguish_literal_spacing_linebreak_and_exact_copies_without_any_write(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        originals = ["门口 集合", "门口\n集合", "门口  集合", "门口\n集合", "不相关的记忆", "甲  乙 丙", "甲 乙  丙"]
        rows, real = [], AssistantAPI.request

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if not rows:
                rows.extend(real(app.api, BASE + "/memory", {"text": s}) for s in originals)
                app.refresh()
                return False
            frame, box, detail = ui.open_panel(app)
            app.root.update()
            with patch.object(app.api, "request", side_effect=AssertionError("reading must be local")):
                def captions():
                    return dict(zip(box._row_ids, box.get(0, "end")))
                initial = captions()
                self.assertEqual(len(set(initial.values())), len(originals), "different stored originals share a visible list caption")
                self.assertEqual(initial[rows[4]["id"]], originals[4])
                self.assertIn("排版 1/2", initial[rows[5]["id"]])
                self.assertIn("排版 2/2", initial[rows[6]["id"]])
                for i, hint in enumerate(("1 行", "2 行", "2 个空格", "2 行")):
                    self.assertIn(hint, initial[rows[i]["id"]])
                self.assertIn("同文记忆 1 / 2", initial[rows[1]["id"]])
                self.assertIn("同文记忆 2 / 2", initial[rows[3]["id"]])
                app._memory_search_entry.insert(0, "门口 集合")
                self.assertEqual(captions(), {r["id"]: initial[r["id"]] for r in rows[:4]})
                for idx in range(4):
                    j = box._row_ids.index(rows[idx]["id"])
                    box.selection_clear(0, "end")
                    box.selection_set(j)
                    box.event_generate("<<ListboxSelect>>")
                    app.root.update()
                    self.assertEqual(app.selected_record("memory")["id"], rows[idx]["id"])
                    self.assertTrue(detail.get("1.0", "end-1c").endswith(originals[idx]))
                ui.click(frame, "清除查找")
                self.assertEqual(captions(), initial)
            self.assertEqual(real(app.api, BASE)["memory"], list(reversed(rows)))
            return True

        with TemporaryDirectory() as tmp:
            ui.run_app(Path(tmp) / "synthetic.sqlite", drive)
