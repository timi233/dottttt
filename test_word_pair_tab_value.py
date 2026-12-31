"""A verified literal TAB in one source must not discard both offline Word outputs."""
from base64 import b64encode
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch

from docx_evidence import read_docx
from record_word_pair import WORD_PAIR_EXAMPLE, WordPairRequest
from test_task_alerts import running_service
from test_word_pair_workbench import RID, SAME_NAME, WordPairWorkbench as _Workbench


class WordLiteralTabs(TestCase):
    setUp, call, thread = _Workbench.setUp, _Workbench.call, _Workbench.thread
    scope, batch, slot, result = staticmethod(_Workbench.scope), _Workbench.batch, _Workbench.slot, _Workbench.result

    def test_tabbed_values_download_and_recover_without_guessing_or_model(self):
        # Includes literal backslash-t (not a tab), adjacent tabs and a near-limit
        # field; the representation must not expand each tab to a multibyte symbol.
        raws = [s.encode() for s in (
            "负责人：Équipe\t\t甲\\t乙\n旁注：不应披露",
            "负责人：A" + "\t" * 2028 + "B",
            "负责人：文本\\t而已",
        )]
        with running_service(self.db) as port:
            owner = self.thread(port)
            key, manifest = self.batch(port, owner, docs=raws)
            for i, raw in enumerate(raws):
                self.assertEqual(self.call(port, f"/api/tasks/{key}/files", {
                    "event_id": f"{RID}:{i}", "filename": SAME_NAME, "data": b64encode(raw).decode(),
                })[0], 200)
            self.assertEqual(self.result(port, key)["result"]["files"], manifest)
            saved = []
            for i in (1, 2):
                status, doc, _ = self.slot(port, owner, key, i)
                self.assertEqual(status, 200)
                saved.append(doc)
            report, checklist = map(read_docx, saved)
            label = "原文字段值（| 表示原文中的一个制表符 U+0009）："
            for i, sentence in enumerate((label + "Équipe||甲\\t乙", label + "A" + "|" * 2028 + "B",
                                          "原文字段值：文本\\t而已")):
                row = report.index(f"附件 {i+1} · {SAME_NAME} · 第 1 行 · {sentence}")
                self.assertEqual(report[row+1], "原件 SHA-256：" + manifest[i]["sha256"])
            self.assertNotIn("不应披露", "".join(report))
            self.assertTrue(any("本次没有发现需复核的项" in s for s in checklist))
        with patch.object(WordPairRequest, "outputs", side_effect=AssertionError("re-rendered")), running_service(self.db) as port:
            for i, doc in enumerate(saved, 1):
                self.assertEqual(self.slot(port, owner, key, i)[:2], (200, doc))
        self.inference.assert_not_called()

    def test_real_bars_do_not_become_verified_tab_notation(self):
        request = WordPairRequest.parse(WORD_PAIR_EXAMPLE, 2)
        for pos, value in enumerate(("甲|乙\t丙", "合成丁"), 1):
            raw = ("负责人：" + value).encode()
            request.admit(SAME_NAME, raw, sha256(raw).hexdigest(), pos)
        docs, unresolved = request.outputs("a" * 32, expected=2)
        self.assertEqual(unresolved, 1)
        report, review = (read_docx(doc.content) for doc in docs)
        self.assertIn(f"附件 1 · {SAME_NAME}：无法确认可引用的值。", report)
        self.assertTrue(any("普通正文" in p for p in review))
        for body in (report, review):
            for unavailable in ("甲|乙", "丙", "U+0009"):
                self.assertNotIn(unavailable, "".join(body))

    def test_untabbed_artifacts_are_byte_identical_to_original_packages(self):
        request = WordPairRequest.parse(WORD_PAIR_EXAMPLE, 2)
        for pos, value in enumerate(("周琪", r"周琪\tA组"), 1):
            raw = ("负责人：" + value).encode()
            request.admit(SAME_NAME, raw, sha256(raw).hexdigest(), pos)
        docs, _ = request.outputs("d" * 32, expected=2)
        # Digests of full ZIP bytes from the R194 renderer on this immutable input.
        self.assertEqual([sha256(o.content).hexdigest() for o in docs], [
            "124f925462d6d1d907ee79e50d77a832654cd26e94e342300e73e3eef9d8b122",
            "8440d81942720e07303dc6aa19721ccc58c8e3765ef05fe2cb38932d0d63944c",
        ])


del _Workbench  # Import fixture methods, not the upstream test suite.
