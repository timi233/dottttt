"""A native delete confirmation identifies the actual selected long memory or copy."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "isolated X11 native message box required")
class MemoryDeleteIdentity(unittest.TestCase):
    def test_confirm_distinguishing_words_and_exact_duplicate_after_filter(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        ui = native.OrdinaryMemoryNative()
        db = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        head = "周二到现场前先电话确认当天的集合时间。" * 9
        with closing(AssistantStore(db)) as store:
            older, east, newer = [store.save_memory(head + place) for place in ("西门集合", "东门集合", "西门集合")]
        writes, rounds = [], []
        real = AssistantAPI.request

        def observe(api, path, data=None, **kw):
            if data is not None:
                writes.append((path, data.copy()))
            return real(api, path, data, **kw)

        def drive(app):
            if not app.snapshot or app.active:
                return False
            if rounds:
                self.assertEqual([(p, d["id"], d["delete"]) for p, d in writes],
                                 [(BASE + "/memory", older["id"], True)])
                self.assertCountEqual(real(app.api, BASE)["memory"], [east, newer])
                self.assertEqual(app.compose.get("1.0", "end-1c"), "保留这句草稿")
                return True
            app.compose.insert("1.0", "保留这句草稿")
            frame, box, _ = ui.open_panel(app)
            app.root.update()
            for row, word, answer in [(east, "东门集合", "no"), (older, "西门集合", "no"), (older, "西门集合", "yes")]:
                app._memory_query.set(word)
                i = next(i for i, record in enumerate(app._memory_rows) if record == row)
                box.selection_clear(0, "end")
                box.selection_set(i)
                box.event_generate("<<ListboxSelect>>")
                app.root.update()
                label = box.get(i)
                self.assertIn(word, label)
                if row == older:
                    self.assertIn("同文记忆 1 / 2", label)
                observed = []
                msg = ".__tk__messagebox"
                def inspect():
                    if not int(app.root.tk.call("winfo", "exists", msg)):
                        app.root.after(10, inspect)
                        return
                    observed.append((str(app.root.tk.call(msg + ".msg", "cget", "-text")),
                                     str(app.root.tk.call(msg + ".no", "cget", "-default"))))
                    app.root.tk.call(msg + "." + answer, "invoke")
                alarm = app.root.after(2500, lambda: app.root.tk.call("destroy", msg))
                try:
                    app.root.after(10, inspect)
                    ui.click(frame, "删除所选")
                finally:
                    app.root.after_cancel(alarm)
                self.assertEqual(len(observed), 1)
                prompt, default = observed[0]
                self.assertIn(word, prompt, "the confirmation lost the distinguishing end of the selected memory")
                if row == older:
                    self.assertIn("同文记忆 1 / 2", prompt)
                self.assertEqual(default, "active")
                if answer == "no":
                    self.assertEqual(writes, [])
                    self.assertCountEqual(real(app.api, BASE)["memory"], [older, newer, east])
            rounds.append(True)
            return False

        with patch.object(AssistantAPI, "request", observe), patch("server.ask_model", side_effect=AssertionError("no inference")):
            ui.run_app(db, drive, discard_verified_text=True)
