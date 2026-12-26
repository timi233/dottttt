"""Fresh synthetic owner-scoped count excerpts, not benchmark inputs."""
from hashlib import sha256
import json
import unittest

from attachment_model_projection import project_reply


def digest(data):
    return sha256(data).hexdigest()


QUESTION = "「釉彩间」里有多少只「样杯」？"
ROW = "「釉彩间」里有19只「样杯」。"
OTHER = "「釉彩间」里共有19只「样杯」。"


def run(question=QUESTION, texts=(ROW, OTHER, ROW), value="19只", refs=None,
        status="answer", add=None):
    raw = tuple(t.encode() for t in texts)
    entries = tuple(("手记.txt", data, digest(data)) for data in raw)
    refs = refs if refs is not None else [(i, 1) for i in range(1, len(raw) + 1)]
    claims = [{"value": value, "citations": [{"slot": i, "line": j} for i, j in refs]}]
    if add:
        claims.append(add)
    doc = {"status": status, "claims": [] if status == "missing" else claims}
    q = question.encode()
    return project_reply(q, entries, json.dumps(doc, ensure_ascii=False),
                         sealed_manifest=tuple((n, h) for n, _, h in entries),
                         question_sha256=digest(q))


class ScopedCount(unittest.TestCase):
    def test_exact_source_excerpt_across_different_physical_offsets(self):
        rows = ("\n" + ROW, OTHER, ROW + "\n")
        res = run(texts=rows, refs=[(1, 2), (2, 1), (3, 1)])
        self.assertEqual("source_excerpts", res.kind)
        self.assertIn("不能据此作答或判定矛盾", res.owner_text)
        self.assertNotIn("原文记录的值为", res.owner_text)
        group, = res.receipt()["groups"]
        self.assertEqual([1, 2, 3], [r["slot"] for r in group])
        for a, t in zip(group, rows, strict=True):
            self.assertEqual("19只".encode(), t.encode()[a["byte_start"]:a["byte_end"]])
            self.assertEqual(digest(t.encode()), a["sha256"])

    def test_owning_an_item_and_an_item_being_present_are_different_relations(self):
        own = "「陶印社」的「模具」有多少件？"
        text = "「陶印社」的「模具」共有102件。"
        res = run(question=own, texts=(text, text.replace("共有", "有"), text.rstrip("。")), value="102件")
        self.assertEqual("source_excerpts", res.kind)
        for unrelated in ("「陶印社」里有102件「模具」。", "「陶印社」的「模具」里有102件。"):
            self.assertEqual("unavailable", run(question=own, texts=(text, text, unrelated), value="102件").kind)
        owned = "「釉彩间」的「样杯」共有19只。"
        self.assertEqual("unavailable", run(texts=(ROW, owned, OTHER)).kind)

    def test_other_entity_item_unit_value_or_incomplete_scope_rejects_whole_group(self):
        for bad in (ROW.replace("釉彩间", "修坯间"), ROW.replace("样杯", "样碗"),
                    ROW.replace("19只", "19件"), ROW.replace("19只", "119只"),
                    ROW.replace("19只", "18只"), "没有填写盘点结果", ROW + "\n" + ROW,
                    ROW + "\n" + ROW.replace("19只", "20只")):
            with self.subTest(bad=bad):
                self.assertEqual("unavailable", run(texts=(ROW, bad, OTHER)).kind)
        for v in ("9只", "19", "只", "１９只", "19 只", "样杯", "釉彩间"):
            with self.subTest(v=v):
                self.assertEqual("unavailable", run(value=v).kind)
        for q in (QUESTION.replace("釉彩间", "修坯间"), QUESTION.replace("样杯", "样碗"),
                  QUESTION.replace("只", "件"), "请比较两份材料的差异。"):
            with self.subTest(q=q):
                self.assertEqual("unavailable", run(question=q).kind)

    def test_modifiers_negation_attribution_and_noninteger_are_not_measurements(self):
        for bad in (ROW.replace("有19", "没有19"), ROW.replace("有19", "约有19"),
                    ROW.replace("有19", "至少有19"), ROW.replace("有19", "原有19"),
                    "传闻：" + ROW, "“" + ROW + "”", ROW + "（已更正）",
                    ROW.replace("19只", "19只半"), ROW.replace("19只", "19至20只"),
                    ROW.replace("19只", "19.5只"), ROW.replace("19只", "019只")):
            with self.subTest(bad=bad):
                self.assertEqual("unavailable", run(texts=(ROW, bad, OTHER)).kind)

    def test_citations_status_and_missing_stay_separate(self):
        for refs in ([(1, 1), (2, 1)], [(1, 1), (2, 1), (2, 1)],
                     [(1, 1), (2, 1), (3, 2)]):
            self.assertEqual("unavailable", run(refs=refs).kind)
        for s in ("answer", "conflict"):
            self.assertEqual("unavailable", run(status=s, add={
                "value": "样杯", "citations": [{"slot": 1, "line": 1}]}).kind)
        self.assertEqual("candidate_insufficient", run(status="missing").kind)

    def test_unrelated_existing_whole_literal_unchanged(self):
        self.assertEqual("source_excerpts", run(question="请展示有关样杯的原文。",
                         texts=("原文：19只。",) * 3).kind)
