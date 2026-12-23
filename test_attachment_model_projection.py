"""Synthetic ordinary-product examples; no invocation, files, or sealed benchmarks."""
import dataclasses
from hashlib import sha256
import json
import unittest

from attachment_model_projection import project_reply


def digest(data):
    return sha256(data).hexdigest()


def originals(texts):
    return tuple(("notes.txt", raw, digest(raw)) for text in texts for raw in [text.encode()])


def claim(value, *where):
    return {"value": value, "citations": [{"slot": s, "line": n} for s, n in where]}


def reply(*claims, status="answer"):
    return json.dumps({"status": status, "claims": list(claims)}, ensure_ascii=False)


class AttachmentProjection(unittest.TestCase):
    def setUp(self):
        self.origin = originals(["初版\n色号：鸢紫。\n备用=A17\n", "序号\n颜色：黛蓝。", "版本说明\n沿用初版。"])
        self.pins = tuple((n, h) for n, _, h in self.origin)
        self.q = "三个样稿的色号一致吗？".encode()
        self.hash = digest(self.q)

    def see(self, raw, *, sources=None, pins=None, q=None, h=None):
        return project_reply(self.q if q is None else q, self.origin if sources is None else sources,
                             raw, sealed_manifest=self.pins if pins is None else pins,
                             question_sha256=self.hash if h is None else h)

    def test_exact_unicode_anchor_in_equal_named_sources(self):
        p = self.see(reply(claim("鸢紫", (1, 2))))
        self.assertEqual(p.kind, "candidate_answer")
        self.assertIn("待核对", p.owner_text)
        self.assertIn("附件 1 第 2 行：色号：鸢紫。", p.owner_text)
        self.assertNotIn("备用", p.owner_text)
        a = p.receipt()["groups"][0][0]
        self.assertEqual((a["slot"], a["line"], a["sha256"]), (1, 2, self.origin[0][2]))
        self.assertEqual(self.origin[0][1][a["byte_start"]:a["byte_end"]], "鸢紫".encode())

    def test_conflict_retains_two_locators_and_does_not_adjudicate(self):
        p = self.see(reply(claim("鸢紫", (1, 2)), claim("黛蓝", (2, 2)), status="conflict"))
        self.assertEqual(p.kind, "candidate_conflict")
        self.assertIn("还不能确认", p.owner_text)
        self.assertIn("未替你选取", p.owner_text)
        self.assertEqual([x[0]["slot"] for x in p.receipt()["groups"]], [1, 2])

    def test_missing_not_proof(self):
        p = self.see(reply(status="missing"))
        self.assertEqual(p.kind, "candidate_insufficient")
        self.assertIn("不代表", p.owner_text)
        self.assertEqual(p.receipt()["groups"], [])

    def test_missing_requires_complete_current_three_sources(self):
        cases = [(self.origin[:2], self.pins[:2]), (tuple(reversed(self.origin)), self.pins),
                 (self.origin[:2] + ((self.origin[2][0], b"edited", self.origin[2][2]),), self.pins)]
        for sources, pins in cases:
            with self.subTest(pins=pins):
                self.assertEqual(self.see(reply(status="missing"), sources=sources, pins=pins).kind,
                                 "unavailable")

    def test_sha_and_name_rebinding_rejected_even_with_correct_value(self):
        raw = reply(claim("鸢紫", (1, 2)))
        self.assertEqual(self.see(raw, q=b"different question").kind, "unavailable")
        self.assertEqual(self.see(raw, h=digest(b"new")).kind, "unavailable")
        pins = (("other.txt", self.pins[0][1]), *self.pins[1:])
        self.assertEqual(self.see(raw, pins=pins).kind, "unavailable")

    def test_unrelated_reference_withholds_all(self):
        raw = reply(claim("黛蓝", (2, 2)), claim("鸢紫", (1, 2), (3, 2)))
        p = self.see(raw)
        self.assertEqual(p.kind, "unavailable")
        for fragment in ("鸢紫", "黛蓝", "沿用", "notes.txt"):
            self.assertNotIn(fragment, p.owner_text)
        self.assertEqual(p.receipt()["groups"], [])

    def test_invalid_claims_and_locators(self):
        for raw in [reply(claim("黛蓝", (1, 2))), reply(claim("A17", (1, 4))),
                    reply(claim("鸢紫", (1, 2), (1, 2))), reply(claim("鸢紫", (True, 2))),
                    reply(claim("鸢紫", (1, 2)), status="missing"),
                    reply(claim("鸢紫", (1, 2)), status="conflict"),
                    reply(claim("鸢紫", (1, 2)), claim("鸢紫", (1, 2))),
                    '{"status":"missing","status":"answer","claims":[]}',
                    '{"status":"missing","claims":[],"prose":"hidden"}',
                    'secret model prose', b'{"status":"missing","claims":[]}']:
            with self.subTest(raw=raw):
                self.assertEqual(self.see(raw).kind, "unavailable")

    def from_line(self, text, value):
        rows = originals([text, "未列出色号。", "保留。"])
        return self.see(reply(claim(value, (1, 1))), sources=rows,
                        pins=tuple((n, h) for n, _, h in rows))

    def test_reject_token_fragments(self):
        for line, value in [("Qty=120", "20"), ("Qty=-5", "5"), ("Qty=−5", "5"),
                            ("Qty=1,245", "245"), ("Qty=0.25", "0"), ("share=93%", "93"),
                            ("20:45", "45"), ("Date:2026/11/10", "11"),
                            ("Cost=$47", "47"), ("Batch=AK-12", "AK"), ("ID=αβ", "β"),
                            ("name=Cafe\u0301", "Cafe"), ("label=树莓红", "莓红"),
                            ("id=blue2", "blue"), ("test=can't", "can"),
                            ("Qty=12.50", ".50"), ("Qty=12.50", "12."), ("Batch=AK-12", "-12"),
                            ("ID=session.v1", ".v1"), ("share=93%", "%"),
                            ("repeat: blue or blue", "blue")]:
            with self.subTest(line=line):
                self.assertEqual(self.from_line(line, value).kind, "unavailable")

    def test_whole_literals_and_source_labels(self):
        for line, value in [("Qty=−5", "−5"), ("Qty: 1,245.70", "1,245.70"),
                            ("代码：松绿。", "松绿"), ("room:AK-12", "AK-12"),
                            ("Ratio=93%", "93%"), ("time=20:45", "20:45"),
                            ("The colour is violet.", "violet"), ("name=Cafe\u0301", "Cafe\u0301")]:
            with self.subTest(line=line):
                self.assertEqual(self.from_line(line, value).kind, "candidate_answer")

    def test_answer_receipt_no_prose_and_no_mutation(self):
        p = self.see(reply(claim("鸢紫", (1, 2))))
        data = json.dumps(p.receipt(), ensure_ascii=False)
        for fragment in ("鸢紫", "notes.txt", "色号", self.q.decode()):
            self.assertNotIn(fragment, data)
            self.assertNotIn(fragment, repr(p))
        p.receipt()["groups"][0][0]["slot"] = 99
        self.assertEqual(p.receipt()["groups"][0][0]["slot"], 1)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            p.kind = "candidate_conflict"


if __name__ == "__main__":
    unittest.main()
