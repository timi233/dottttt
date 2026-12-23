"""Ordinary owner's unfiltered Memory view must not transfer a destructive target."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_store import memory_match
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY")
                     and os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"),
                     "requires private X11 and loopback")
class MemorySelectionExpiry(unittest.TestCase):
    run_app = native.OrdinaryMemoryNative.run_app
    open_panel = native.OrdinaryMemoryNative.open_panel
    click = native.OrdinaryMemoryNative.click
    delete_dialog = native.OrdinaryMemoryNative.delete_dialog

    def test_external_removal_never_transfers_edit_or_delete_to_a_neighbor(self):
        self.check_removal(filtered=False)

    def test_clearing_filter_after_external_removal_does_not_select_a_neighbor(self):
        self.check_removal(filtered=True)

    def check_removal(self, *, filtered):
        db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        # Identical visible prefixes make a silent switch particularly hard to spot.
        prefix = "合成手账：" + "同批记录，供校对。" * 10
        notes = [prefix + value for value in ("柠檬", "青苔", "酪梨")]
        state = ["seed"]
        saved = []

        def flow(app):
            if not app.snapshot or {"snapshot", "change-memory"} & app.active:
                return False
            _, rows, detail = self.open_panel(app)
            api = native.AssistantAPI(app.api.port)
            if state[0] == "seed":
                for text in notes:
                    saved.append(api.request(native.NOTES, {"text": text}))
                app.refresh()
                state[0] = "select"
            elif state[0] == "select":
                if filtered:
                    app._memory_search_entry.insert(0, "合成手账")
                self.assertEqual(len(saved), rows.size())
                rows.selection_clear(0, "end")
                rows.selection_set(1)
                rows.event_generate("<<ListboxSelect>>")
                self.assertEqual(detail.get("1.0", "end-1c"), notes[1])
                self.assertEqual(api.request(native.NOTES, {
                    "id": saved[1]["id"], "delete": True, "if_match": memory_match(saved[1]["id"], notes[1])
                }), {"ok": True})
                app.refresh()
                state[0] = "lost"
            elif state[0] in ("lost", "persist"):
                self.assertEqual(rows.size(), 2)
                self.assertIsNone(app.selected_record("memory"))
                self.assertIn("请选择", detail.get("1.0", "end-1c"))
                self.assertNotIn(prefix, detail.get("1.0", "end-1c"))
                with patch("tkinter.messagebox.askyesno", side_effect=AssertionError("neighbor delete")), \
                     patch("tkinter.simpledialog.askstring", side_effect=AssertionError("neighbor edit")):
                    for button in app._memory_buttons:
                        self.assertTrue(button.instate(["disabled"]))
                        button.invoke()
                if state[0] == "lost":
                    if filtered:
                        self.click(app.root, "清除查找")
                        self.assertIsNone(app.selected_record("memory"))
                    app.tabs.select(app.chat_tab)
                    app.refresh()
                    state[0] = "persist"
                else:
                    rows.selection_set(1)
                    rows.event_generate("<<ListboxSelect>>")
                    self.assertEqual(app.selected_record("memory")["id"], saved[0]["id"])
                    self.delete_dialog(app, "no")
                    return True
            return False

        self.run_app(db, flow)

        def reopen(app):
            if not app.snapshot:
                return False
            self.assertEqual([(r["id"], r["text"]) for r in app.snapshot["memory"]],
                             [(saved[2]["id"], notes[2]), (saved[0]["id"], notes[0])])
            return True
        self.run_app(db, reopen)
