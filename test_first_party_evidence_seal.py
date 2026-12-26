"""Recover synthetic queued desktop jobs over the actual Workbench HTTP entry.

A restored installation may have incomplete records. Never recompute the
selection from whatever file rows remain; with equal names, neither slot
numbers nor the surviving values can identify the original selection.
"""
from contextlib import closing, nullcontext
from http.client import HTTPConnection
from pathlib import Path
import json
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from desktop import LocalAPI
from test_server import live


class RestoredWorkbenchEvidence(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.files = []
        for i, price in enumerate((700, 550, 350)):
            folder = self.root / str(i)
            folder.mkdir()
            file = folder / "同名报价.txt"
            file.write_text(f"报价：{price} 元\n", encoding="utf-8")
            self.files.append(file)
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))

    def _queued(self, instruction, expected, *, name="original"):
        original = self.root / (name + ".sqlite")
        with patch("server.Workbench._claim", return_value=None), live(original) as port:
            api = LocalAPI(port)
            task = api.create(instruction, expected)["batch_id"]
            for path in self.files:
                status = api.upload(task, path)
            if expected is None:
                status = api.start(task)
            self.assertEqual((status["state"], status["ready"]), ("queued", 3))
        return original, task

    def _restore(self, original, task, name, fault=None):
        copy = self.root / (name + ".sqlite")
        # Build independent fixture copies; never edit the sealed original.
        with closing(sqlite3.connect(original)) as src, closing(sqlite3.connect(copy)) as dst:
            src.backup(dst)
            if fault:
                first, _, third = [r[0] for r in dst.execute(
                    "SELECT seq FROM files WHERE batch_id=? ORDER BY seq", (task,))]
                if fault == "lost":
                    dst.execute("DELETE FROM files WHERE seq=?", (third,))
                elif fault == "all-lost":
                    dst.execute("DELETE FROM files WHERE batch_id=?", (task,))
                elif fault == "order":
                    dst.execute("UPDATE files SET seq=? WHERE seq=?", (third + 1, first))
                elif fault == "no-seal":
                    dst.execute("DELETE FROM outbox WHERE batch_id=?", (task,))
                elif fault == "duplicate-field":
                    receipt = dst.execute("SELECT payload FROM outbox WHERE batch_id=?", (task,)).fetchone()[0]
                    # Duplicate the same value: a permissive JSON parser
                    # would otherwise silently treat this as intact.
                    duplicate = '{"batch_id":' + json.dumps(task) + ',' + receipt[1:]
                    dst.execute("UPDATE outbox SET payload=? WHERE batch_id=?", (duplicate, task))
                elif fault == "oversized-receipt":
                    dst.execute("UPDATE outbox SET payload=payload || ? WHERE batch_id=?", (" " * 100000, task))
                else:
                    raise AssertionError(fault)
                dst.commit()
        # Refusal must happen from metadata, before the first body read.
        trap = patch("inbox.Inbox.read_bytes", side_effect=AssertionError("unexpected body read"))
        with (trap if fault else nullcontext()) as reads, live(copy, model="synthetic") as port:
            api = LocalAPI(port)
            deadline = monotonic() + 5
            while (status := api.task(task))["state"] not in ("complete", "failed"):
                if monotonic() >= deadline:
                    self.fail("restored worker did not settle")
                sleep(.02)
            with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                conn.request("GET", api.path(task) + "/result.md")
                res = conn.getresponse()
                self.assertEqual(api.tasks(), [status])
                if reads is not None:
                    reads.assert_not_called()
                return status, res.status, res.read().decode()

    def test_partial_copy_cannot_rank_only_the_surviving_quotations(self):
        original, task = self._queued("哪份报价最低？", None)
        for fault in ("lost", "all-lost"):
            with self.subTest(fault=fault):
                partial, code, content = self._restore(original, task, fault, fault)
                self.assertEqual(partial["state"], "failed", partial.get("result"))
                self.assertIn("已封存的任务清单", partial["error"])
                self.assertIsNone(partial["result"])
                self.assertEqual(code, 409)
                self.assertNotIn("最低数值", content)
        intact, code, content = self._restore(original, task, "intact")
        self.assertEqual((intact["state"], code), ("complete", 200))
        self.assertIn("最低数值：附件 3 · 350 元", intact["result"]["text"])
        self.assertIn(intact["result"]["text"], content)
        self.model.assert_not_called()

    def test_equal_count_wrong_slot_or_missing_seal_cannot_issue_citations(self):
        original, task = self._queued("每份附件的「报价」是多少？", 3)
        for fault in ("order", "no-seal", "duplicate-field", "oversized-receipt"):
            with self.subTest(fault=fault):
                status, code, content = self._restore(original, task, fault, fault)
                self.assertEqual(status["state"], "failed", status.get("result"))
                self.assertIn("已封存的任务清单", status["error"])
                self.assertIsNone(status["result"])
                self.assertEqual(code, 409)
                self.assertNotIn("原文：", content)
        intact, code, _ = self._restore(original, task, "intact")
        self.assertEqual((intact["state"], code), ("complete", 200))
        for i, price in enumerate((700, 550, 350), 1):
            self.assertIn(f"附件 {i}：{price} 元", intact["result"]["text"])
        self.model.assert_not_called()

    def test_cold_read_of_completed_result_keeps_original_selection_or_withholds(self):
        # Full task is legitimately complete before copying. Equal names and
        # equal counts cannot establish order; no new worker may rebuild it.
        for index, (instruction, expected, mode) in enumerate((
                ("哪份报价最低？", 3, "literal-fields"),
                ("请整理这几份文件", None, "offline"))):
            with self.subTest(mode=mode):
                original, key = self._queued(instruction, expected, name=f"original-{index}")
                settled, code, artifact = self._restore(original, key, f"settled-{index}")
                self.assertEqual((settled["state"], settled["result"]["mode"], code),
                                 ("complete", mode, 200))
                completed = self.root / f"settled-{index}.sqlite"
                for fault in ("lost", "order", "all-lost"):
                    with self.subTest(fault=fault):
                        name = f"damaged-{index}-{fault}"
                        view, code, body = self._restore(completed, key, name, fault)
                        self.assertEqual((view["state"], view["result"], code), ("failed", None, 409))
                        self.assertIn("来源无法核对", view["error"])
                        self.assertNotIn(settled["result"]["text"], body)
                        # The read-time refusal does not rewrite the saved task or
                        # queue a replacement attempt/notification.
                        with closing(sqlite3.connect(self.root / (name + ".sqlite"))) as db:
                            outcome, saved = db.execute(
                                "SELECT outcome,result FROM workbench_tasks WHERE id=?", (key,)).fetchone()
                            self.assertEqual((outcome, json.loads(saved)), ("complete", settled["result"]))
                            for table in ("workbench_tasks", "outbox", "assistant_task_alerts"):
                                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), (1,))
                restored, code, body = self._restore(completed, key, f"intact-{index}")
                self.assertEqual((restored["result"], code, body), (settled["result"], 200, artifact))
        self.model.assert_not_called()
