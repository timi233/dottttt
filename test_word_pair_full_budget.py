"""Maximum-size admitted literal rows must still produce the complete report pair."""
from base64 import b64encode
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from docx_evidence import read_docx
from paired_docx import WordSection, _render_literal_review_pair, render_word_pair
from record_word_pair import WORD_PAIR_MAX_BYTES, WordPairRequest
from test_task_alerts import running_service
from test_word_pair_workbench import WordPairWorkbench as _Workbench


class WordPairFullBudget(TestCase):
    setUp, call, thread = _Workbench.setUp, _Workbench.call, _Workbench.thread
    scope, slot, result = staticmethod(_Workbench.scope), _Workbench.slot, _Workbench.result

    def test_full_eight_maximum_rows_and_long_same_names_survive_cold_download(self):
        # 255-character ordinary Windows-style basename, not a path. The
        # combined UTF-8 size of names, values and digests can exceed 20 KiB,
        # even though every original is valid and every row is <= 2048 bytes.
        name = "华" * 251 + ".txt"
        prefix = "负责人："
        def value(index):
            start = str(index) + "合成"
            return start + "&" * (2048 - len((prefix + start).encode()))
        batches = []
        with running_service(self.db) as port:
            owner, other = self.thread(port), self.thread(port)
            for over in (False, True):
                rid = uuid4().hex
                texts = [value(i) + ("x" if over and i == 8 else "") for i in range(1, 9)]
                docs = [(prefix + v).encode() for v in texts]
                self.assertEqual([len(raw) for raw in docs], [2048] * 7 + [2048 + over])
                manifest = [{"filename": name, "sha256": sha256(raw).hexdigest()} for raw in docs]
                code, data, _ = self.call(port, self.scope(owner, "attachment-batches"), {
                    "request_id": rid, "expected": 8, "files": manifest,
                    "instruction": "生成两份 Word：核对「负责人」",
                })
                self.assertEqual(code, 201)
                task = data["batch_id"]
                for i, raw in enumerate(docs):
                    self.assertEqual(self.call(port, f"/api/tasks/{task}/files", {
                        "event_id": f"{rid}:{i}", "filename": name, "data": b64encode(raw).decode(),
                    })[0], 200)
                finished = self.result(port, task)
                self.assertEqual(finished["result"]["files"], manifest)
                self.assertIn(f"（{int(over)} 项待复核）", finished["result"]["text"])
                saved = []
                for slot in (1, 2):
                    code, output, _ = self.slot(port, owner, task, slot)
                    self.assertEqual(code, 200)
                    self.assertTrue(0 < len(output) <= WORD_PAIR_MAX_BYTES)
                    self.assertEqual(self.slot(port, other, task, slot)[0], 404)
                    saved.append(output)
                report, review = map(read_docx, saved)
                for i, (v, item) in enumerate(zip(texts, manifest), 1):
                    label = f"附件 {i} · {name}"
                    accepted = not over or i != 8
                    expected = (label + " · 第 1 行 · 原文字段值：" + v if accepted
                                else label + "：无法确认可引用的值。")
                    self.assertEqual(report[2 * i], expected)
                    self.assertEqual(report[1 + 2 * i], "原件 SHA-256：" + item["sha256"])
                if not over:
                    self.assertEqual(len(review), 3)
                    self.assertIn("本次没有发现需复核的项", review[-1])
                    self.assertGreater(sum(len(p.encode()) for p in report), 20 * 1024)
                else:
                    self.assertEqual(len(review), 4)
                    self.assertIn("第 1 行超过单行核对上限", review[2])
                    self.assertEqual(review[3], "原件 SHA-256：" + manifest[-1]["sha256"])
                    self.assertNotIn(texts[-1], "\n".join(report + review))
                    self.assertNotIn(texts[-1][:-1], "\n".join(report + review))
                batches.append((task, saved))
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("unexpected rerender")), running_service(self.db) as port:
            for task, saved in batches:
                for i, raw in enumerate(saved, 1):
                    self.assertEqual(self.slot(port, owner, task, i)[:2], (200, raw))
                    self.assertEqual(self.slot(port, other, task, i)[0], 404)
        self.inference.assert_not_called()


class LiteralReviewRenderBudget(TestCase):
    def test_all_eight_255_codepoint_names_and_48_codepoint_field_are_exact(self):
        # Exercise the format bounds of the admitted API, independently of
        # any particular host filesystem's UTF-8 or UTF-16 basename encoding.
        name = "𠮷" * 251 + ".txt"
        field = "𠮷" * 48
        task = "a" * 32
        request = WordPairRequest.parse(f"生成两份 Word：核对「{field}」", expected=8)
        originals = []
        for i in range(1, 9):
            value = str(i) + "\t"
            value += "&" * (2048 - len((field + "：" + value).encode()))
            line = (field + "：" + value).encode()
            # Repetition and six-digit line number enlarge the location label;
            # all complete hits remain identical within this source.
            raw = b"\n" * 100000 + line + b"\n" + line if i == 1 else line
            digest = sha256(raw).hexdigest()
            request.admit(name, raw, digest, i)
            originals.append((value, digest))
        (report, review), pending = request.outputs(task, expected=8)
        self.assertEqual(pending, 0)
        self.assertLessEqual(len(report.content), WORD_PAIR_MAX_BYTES)
        paragraphs = read_docx(report.content)
        for i, (value, digest) in enumerate(originals, 1):
            where = "共 2 处同值，首处第 100001 行" if i == 1 else "第 1 行"
            exact = f"附件 {i} · {name} · {where} · 原文字段值（| 表示原文中的一个制表符 U+0009）："
            self.assertEqual(paragraphs[i * 2], exact + value.replace("\t", "|"))
            self.assertEqual(paragraphs[i * 2 + 1], "原件 SHA-256：" + digest)
        self.assertIn("本次没有发现需复核的项", read_docx(review.content)[-1])

    def test_generic_and_literal_review_document_limits_remain_distinct_and_bounded(self):
        task = "a" * 32
        a = WordSection(task, "A", ("valid",))
        expanded = WordSection(task, "B", ("q" * 4096,) * 5)
        # This would have crossed the 20 KiB generic gate before, and still
        # does. Only the eight-source review formatter has the derived budget.
        with self.assertRaisesRegex(ValueError, "oversized document section"):
            render_word_pair(task, (a, expanded))
        result = _render_literal_review_pair(task, (a, expanded))
        self.assertEqual(read_docx(result[1].content)[1:], expanded.paragraphs)
        rejected = (
            (WordSection(task, "B", ("q" * 4097,)), "oversized document text"),
            (WordSection(task, "B", ("q",) * 18), "bounded tuple of paragraphs"),
            (WordSection(task, "B", ("q" * 4096,) * 7), "oversized document section"),
            # Under the literal formatted-UTF-8 bound but escapes to >128 KiB
            # of actual stored XML. Never return either output in this case.
            (WordSection(task, "B", ("&" * 4096,) * 6 + ("&" * 2048,)), "oversized document package"),
            (WordSection(task, "B", ("a\u202eb",)), "unsupported document text"),
        )
        for b, error in rejected:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                _render_literal_review_pair(task, (a, b))


del _Workbench
