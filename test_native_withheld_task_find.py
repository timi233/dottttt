"""Find a withheld Word question by its disposition, without reading or resending originals."""
import gc
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from desktop import LocalAPI, WORD_EXAMPLE
from evidence.desktop import test_ordinary_memory_native as native
from test_docx_evidence import document, item
from test_word_check_reuse import wait_complete


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "real Linux Tk required")
class WithheldTaskFinder(unittest.TestCase):
    def test_find_withheld_word_batch_preserving_draft_and_scope(self):
        with TemporaryDirectory() as tmp:
            driver = native.OrdinaryMemoryNative()
            request, state, wire = LocalAPI.request, {}, []
            draft = "先保留我写了一半的问题"
            values = ("雾松", "月池")
            materials = tuple(item(f"展柜-{i}.docx", document("合成展陈记录", "负责人：" + value), i)
                              for i, value in enumerate(values, 1))

            def observe(client, path, data=None, **options):
                if client is state.get("view_api"):
                    wire.append((path, data is not None))
                return request(client, path, data, **options)

            def drive(app):
                if not app.snapshot:
                    return False
                if not state:
                    ctl = LocalAPI(app.api.port)
                    for tag, question, mode in (
                        ("held", "两份记录里，哪个展柜更适合接下来的展览？", "attachment-withheld"),
                        ("verified", WORD_EXAMPLE, "literal-fields"),
                    ):
                        tid = ctl.create(question, 2)["batch_id"]
                        for record in materials:
                            ctl.request(ctl.path(tid) + "/files", record)
                        saved = wait_complete(ctl, tid)
                        self.assertEqual((saved["state"], saved["result"]["mode"]), ("complete", mode))
                        state[tag] = tid
                    state["before"] = ctl.task(state["held"])
                    driver.click(app.root, "多文件工作台 ↗")
                    return False
                view = app.files_view
                if view.busy or len(view.items) != 2:
                    return False
                held, verified = state["held"], state["verified"]
                tree = view.tree
                tree.selection_set(verified)
                tree.focus(verified)
                view.win.update()
                view.prompt.insert("1.0", draft)
                state["view_api"] = view.api
                self.assertIn("已完成", tree.item(verified, "text"))
                self.assertIn("未给出结论", tree.item(held, "text"), "任务列表误将未回答的问题标作已完成")
                view.find_entry.insert(0, "未给出结论")
                self.assertEqual(tree.selection(), (verified,))
                view.find_next.invoke()
                view.win.update()
                self.assertEqual((tree.selection(), view.selected), ((held,), held))
                detail = view.output.get("1.0", "end-1c")
                self.assertTrue(detail.startswith("状态：未给出结论    已收：2 / 2"))
                self.assertIn("尚不能核实", detail)
                self.assertTrue(all(v not in detail for v in values))
                self.assertTrue(view.word_reask_btn.winfo_ismapped())
                view.word_reask_btn.invoke()
                self.assertEqual(view.prompt.get("1.0", "end-1c"), draft)
                self.assertIn("未替换", view.status.get())
                view.prompt.delete("1.0", "end")
                view.word_reask_btn.invoke()
                self.assertEqual(view.prompt.get("1.0", "end-1c"), WORD_EXAMPLE)
                self.assertEqual(tree.selection(), (held,))
                self.assertEqual(view.output.get("1.0", "end-1c"), detail)
                self.assertEqual(wire, [])
                ctl = LocalAPI(app.api.port)
                self.assertEqual(ctl.task(held), state["before"])
                self.assertEqual({t["batch_id"] for t in ctl.tasks()}, {held, verified})
                view.prompt.delete("1.0", "end")
                return True

            try:
                with patch.object(LocalAPI, "request", observe), patch("server.ask_model",
                        side_effect=AssertionError("fixture is offline")) as model:
                    driver.run_app(Path(tmp) / "synthetic.sqlite", drive)
                    model.assert_not_called()
            finally:
                state.clear()
                gc.collect()
