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
        self.assertEqual(p.kind, "source_excerpts")
        self.assertIn("已核对位置", p.owner_text)
        self.assertIn("附件 1 第 2 行：色号：鸢紫。", p.owner_text)
        self.assertNotIn("备用", p.owner_text)
        a = p.receipt()["groups"][0][0]
        self.assertEqual((a["slot"], a["line"], a["sha256"]), (1, 2, self.origin[0][2]))
        self.assertEqual(self.origin[0][1][a["byte_start"]:a["byte_end"]], "鸢紫".encode())

    def test_conflict_retains_two_locators_and_does_not_adjudicate(self):
        p = self.see(reply(claim("鸢紫", (1, 2)), claim("黛蓝", (2, 2)), status="conflict"))
        self.assertEqual(p.kind, "source_excerpts")
        self.assertIn("未确认", p.owner_text)
        self.assertIn("不能据此作答或判定矛盾", p.owner_text)
        self.assertEqual([x[0]["slot"] for x in p.receipt()["groups"]], [1, 2])

    def test_missing_not_proof(self):
        p = self.see(reply(status="missing"))
        self.assertEqual(p.kind, "candidate_insufficient")
        self.assertIn("不代表", p.owner_text)
        self.assertEqual(p.receipt()["groups"], [])

    def test_missing_requires_complete_current_three_sources(self):
        cases = [(self.origin[:2], self.pins), (tuple(reversed(self.origin)), self.pins),
                 (self.origin[:2] + ((self.origin[2][0], b"edited", self.origin[2][2]),), self.pins)]
        for sources, pins in cases:
            with self.subTest(pins=pins):
                self.assertEqual(self.see(reply(status="missing"), sources=sources, pins=pins).kind,
                                 "unavailable")


    def test_all_registered_counts_same_name_distinct_bytes(self):
        # Cite the last of N; no fabricated extra slots and no requirement to
        # quote unrelated originals from the same registration.
        for count in range(1, 9):
            with self.subTest(count=count):
                values = [f"栀子-{i:02}" for i in range(1, count + 1)]
                rows = originals([f"第 {i} 版\n标签：{value}。" for i, value in enumerate(values, 1)])
                pins = tuple((n, h) for n, _, h in rows)
                raw = reply(claim(values[-1], (count, 2)))
                card = self.see(raw, sources=rows, pins=pins)
                self.assertEqual(card.kind, "source_excerpts")
                self.assertIn("未确认", card.owner_text)
                self.assertEqual(card.owner_text.count("第 2 行："), 1)
                (anchor,) = card.receipt()["groups"][0]
                self.assertEqual((anchor["slot"], anchor["line"], anchor["sha256"]),
                                 (count, 2, rows[-1][2]))
                self.assertEqual(rows[-1][1][anchor["byte_start"]:anchor["byte_end"]], values[-1].encode())

    def test_all_slot_presence_order_and_content_including_uncited_rows(self):
        rows = originals([f"pallet: JP-{i}." for i in range(8)])
        pins = tuple((n, h) for n, _, h in rows)
        n, data, h = rows[-1]
        for raw in (reply(claim("JP-0", (1, 1))), reply(status="missing")):
            for changed in (rows[:-1], rows[0:1] + rows[2:3] + rows[1:2] + rows[3:],
                            rows[:-1] + ((n, data + b" edited", h),),
                            rows[:-1] + (rows[-2],)):
                with self.subTest(reply=raw, changed=changed):
                    card = self.see(raw, sources=changed, pins=pins)
                    self.assertEqual((card.kind, card.receipt()["groups"]), ("unavailable", []))
                    self.assertNotIn("JP-0", card.owner_text)

    def test_count_limits_and_manifest_shape_fail_closed(self):
        for count in (0, 9):
            rows = originals(["present"] * count)
            self.assertEqual(self.see(reply(status="missing"), sources=rows,
                                      pins=tuple((n, h) for n, _, h in rows)).kind, "unavailable")
        for pins in (list(self.pins), ("not a pin",), (("name.txt",),)):
            self.assertEqual(self.see(reply(status="missing"), pins=pins).kind, "unavailable")

    def test_locator_cannot_invent_unused_slot_or_line_or_match_partial_value(self):
        rows = originals(["record: OR-6", "record: OR-64"])
        pins = tuple((n, h) for n, _, h in rows)
        for bad in (claim("OR-64", (3, 1)), claim("OR-64", (2, 2)),
                    claim("OR-6", (2, 1)), claim("OR-64", (True, 1))):
            p = self.see(reply(bad), sources=rows, pins=pins)
            self.assertEqual((p.kind, p.receipt()["groups"]), ("unavailable", []))

    def test_byte_budgets_include_uncited_originals_and_use_bytes_not_characters(self):
        # 8192 bytes of valid UTF-8 per source (8192+8192 is exactly in budget).
        first = "id: WK-9\n" + "x" * 8183
        second = "暖" * 2730 + "OK"
        self.assertEqual([len(s.encode()) for s in (first, second)], [8192, 8192])
        for texts, expected in (([first, second], "source_excerpts"),
                                ([first + "z"], "unavailable"),
                                ([first, second, "x"], "unavailable")):
            rows = originals(texts)
            p = self.see(reply(claim("WK-9", (1, 1))), sources=rows,
                         pins=tuple((n, h) for n, _, h in rows))
            self.assertEqual(p.kind, expected)

    def test_variable_counts_missing_conflict_and_malformed_reply(self):
        rows = originals(["route: Alder", "route: Elm"])
        pins = tuple((n, h) for n, _, h in rows)
        missing = self.see(reply(status="missing"), sources=rows[:1], pins=pins[:1])
        self.assertEqual(missing.kind, "candidate_insufficient")
        self.assertIn("不代表", missing.owner_text)
        self.assertNotIn("三份", missing.owner_text)
        p = self.see(reply(claim("Alder", (1, 1)), claim("Elm", (2, 1)), status="conflict"),
                     sources=rows, pins=pins)
        self.assertEqual(p.kind, "source_excerpts")
        self.assertIn("未确认", p.owner_text)
        for bad in ('{"status":"missing","claims":', '{"status":"missing","claims":[],"count":1}'):
            self.assertEqual(self.see(bad, sources=rows[:1], pins=pins[:1]).kind, "unavailable")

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

    def test_leading_fraction_sign_or_range_not_stripped_by_owner_projection(self):
        for line, clipped, exact in (("Rate: .25", "25", ".25"), ("Rate=-.25", "25", "-.25"),
                                     ("Amount $-25", "-25", "$-25"), ("Bounds=5–10", "10", "5–10"),
                                     ("Contact: sample@field.test", "field.test", "sample@field.test")):
            with self.subTest(line=line):
                self.assertEqual(self.from_line(line, clipped).kind, "unavailable")
                self.assertEqual(self.from_line(line, exact).kind, "source_excerpts")

    def test_whole_literals_and_source_labels(self):
        for line, value in [("Qty=−5", "−5"), ("Qty: 1,245.70", "1,245.70"),
                            ("代码：松绿。", "松绿"), ("room:AK-12", "AK-12"),
                            ("Ratio=93%", "93%"), ("time=20:45", "20:45"),
                            ("The colour is violet.", "violet"), ("name=Cafe\u0301", "Cafe\u0301")]:
            with self.subTest(line=line):
                self.assertEqual(self.from_line(line, value).kind, "source_excerpts")

    def explicit(self, question, records, answer):
        src = originals(records)
        q = question.encode()
        return self.see(answer, sources=src, pins=tuple((n,h) for n,_,h in src), q=q, h=digest(q))

    def test_field_anchor_in_value_not_key_with_file_absolute_offsets(self):
        q, key, value = 'What is "Cedar seal" in the attachments?', "Cedar seal", "Cedar"
        data = [f"备注：早班\n{key}：  {value}  ", f"{key}: {value}"]
        raw = reply(claim(value, (1,2), (2,1)))
        card = self.explicit(q, data, raw)
        self.assertEqual(card.kind, "literal_field_agreement")
        for anchor, body in zip(card.receipt()["groups"][0], data, strict=True):
            start = body.encode().rindex(value.encode())
            self.assertEqual((anchor["byte_start"], anchor["byte_end"]), (start, start + len(value)))
        for rejected in (self.explicit("Which seal?", data, raw),
                         self.explicit(q, [data[0], f"{key}: {value} seal"], raw),
                         self.explicit(q, [data[0], f"Other: {value}"], raw)):
            self.assertEqual((rejected.kind, rejected.receipt()["groups"]), ("unavailable", []))

    def test_digit_flanked_field_separator_is_not_an_unscoped_token_boundary(self):
        key, value = "Folio 7", "042"
        q = f'What is "{key}" in the attachments?'
        docs = ["Index: fixture\nFolio 7:042", "Folio 7：042\nSpare: 042"]
        ok = reply(claim(value, (1,2), (2,1)))
        card = self.explicit(q, docs, ok)
        self.assertEqual(card.kind, "literal_field_agreement")
        for a, d in zip(card.receipt()["groups"][0], docs, strict=True):
            start = d.encode().index(b"042")
            self.assertEqual((a["byte_start"], a["byte_end"]), (start, start + 3))
        for rejected in (self.explicit("Which number appears?", docs, ok),
                         self.explicit(q, docs, reply(claim("42", (1,2), (2,1)))),
                         self.explicit(q, docs, reply(claim(value, (1,2), (2,2)))),
                         self.explicit(q, docs, reply(claim(value, (1,2)))),
                         self.explicit(q, [docs[0], "Folio 7：043"], ok),
                         self.explicit(q, [docs[0], "Spare：042"], ok)):
            self.assertEqual((rejected.kind, rejected.receipt()["groups"]), ("unavailable", []))
            self.assertNotIn(value, rejected.owner_text)

    def test_named_literal_field_is_verified_against_all_records(self):
        records = ["North rack / series: Amber\nSouth rack / series: Green",
                   "South rack / series: Pink\nNorth rack / series: Amber"]
        for q in ('What is "North rack / series" in the attachments?',
                  '附件里的「North rack / series」是什么？', '查原文字段：North rack / series'):
            card = self.explicit(q, records, reply(claim("Amber", (2,2), (1,1))))
            self.assertEqual(card.kind, "literal_field_agreement")
            self.assertIn("字段「North rack / series」", card.owner_text)
            self.assertIn("原文记录的值为「Amber」", card.owner_text)
            self.assertIn("附件 2 第 2 行：North rack / series: Amber", card.owner_text)
            self.assertNotIn("Green", card.owner_text)

    def test_internal_tab_in_question_allows_exact_excerpts_not_new_field_promotion(self):
        raw = reply(claim("鸢紫", (1, 2)))
        q = "核对：\t色号是什么？".encode()
        card = self.see(raw, q=q, h=digest(q))
        self.assertEqual(card.kind, "source_excerpts")
        self.assertIn("附件 1 第 2 行：色号：鸢紫。", card.owner_text)
        self.assertEqual(self.see(raw, q=q, h=digest(q.replace(b"\t", b" "))).kind, "unavailable")
        for control in ("\r", "\0", "\v", "\f", "\u202e", "\u2028"):
            bad = q.replace(b"\t", control.encode())
            self.assertEqual(self.see(raw, q=bad, h=digest(bad)).kind, "unavailable")
        self.assertEqual(self.see(reply(claim("鸢紫\t", (1, 2))), q=q, h=digest(q)).kind,
                         "unavailable")
        agreement = self.explicit("查原文字段：\tNorth rack", ["North rack: Amber"] * 2,
                                  reply(claim("Amber", (1, 1), (2, 1))))
        self.assertEqual(agreement.kind, "source_excerpts")

    def test_field_claim_cannot_choose_wrong_entity_or_drop_qualifier(self):
        records = ["North code: Amber\nSouth code: Green"] * 2
        for q,v,r,kind in [('What is "South code" in the attachments?', "Amber", 1,"unavailable"),
                      ('What is "North code" in the attachments for the most recent inspection?', "Amber", 1,"source_excerpts"),
                      ('What is the code for North?', "Amber", 1,"source_excerpts"),
                      ('查原文字段：North code、South code', "Green", 2,"source_excerpts")]:
            card = self.explicit(q, records, reply(claim(v, (1,r), (2,r))))
            self.assertEqual(card.kind, kind)
            if kind=="unavailable":
                self.assertEqual(card.receipt()["groups"],[])
                self.assertNotIn(v,card.owner_text)
            self.assertNotIn("原文记录的值为", card.owner_text)
            self.assertNotIn("「"+v+"」", card.owner_text)

    def test_field_claim_cannot_skip_file_or_contrary_repeat(self):
        q='查原文字段：北架编号'
        for records,refs in [(["北架编号: H3"]*2, ((1,1),)),
                             (["北架编号: H3", "南架编号: H3"], ((1,1),(2,1))),
                             (["北架编号: H3", "北架编号: H3\n北架编号: T4"], ((1,1),(2,1)))]:
            card=self.explicit(q,records,reply(claim("H3",*refs)))
            self.assertEqual((card.kind,card.receipt()["groups"]),("unavailable",[]))
            self.assertNotIn("H3",card.owner_text)

    def test_explicit_single_field_never_falls_back_to_known_wrong_or_partial_claim(self):
        q='What is "Receiving seal" in the attachments?'
        records=["Receiving seal: Flint 38\nDispatch seal: Pear 19",
                 "Dispatch seal: Pear 19\nReceiving seal: Flint 38",
                 "Receiving seal: Flint 38"]
        for candidate in (
            reply(claim("Pear 19",(1,2),(2,1))),  # literal, wrong field
            reply(claim("Flint",(1,1),(2,2),(3,1))),  # incomplete full field
            reply(claim("Flint 38",(1,1),(2,2))),  # missing independently pinned original
            reply(claim("Flint 38",(1,1)),claim("Pear 19",(2,1)),status="conflict"),
        ):
            card=self.explicit(q,records,candidate)
            self.assertEqual((card.kind,card.receipt()["groups"]),("unavailable",[]))
            self.assertNotIn("Pear 19",card.owner_text)
            self.assertNotIn("Flint 38",card.owner_text)
        exact=self.explicit(q,records,reply(claim("Flint 38",(1,1),(2,2),(3,1))))
        self.assertEqual(exact.kind,"literal_field_agreement")
        self.assertIn("原文记录的值为「Flint 38」",exact.owner_text)
        self.assertEqual(len(exact.receipt()["groups"][0]),3)

    def test_natural_field_count_binds_even_when_proposal_is_empty(self):
        records = ["Oven dial: Spruce 56", "Archived: Yew 11\nOven dial: Spruce 56"]
        matched = reply(claim("Spruce 56", (2,2), (1,1)))
        for q in ('Do all three attachments list the same "Oven dial"?', '这三份附件的「Oven dial」是什么？'):
            for raw in (matched, reply(status="missing")):
                card = self.explicit(q, records, raw)
                self.assertEqual((card.kind, card.receipt()["groups"]), ("unavailable", []))
        for q in ('Do all two attachments list the same "Oven dial"?', '所有附件里都记录了哪个「Oven dial」？'):
            self.assertEqual(self.explicit(q, records, matched).kind, "literal_field_agreement")
            self.assertEqual(self.explicit(q, records, reply(status="missing")).kind, "candidate_insufficient")
        for q in ('Which sample has Oven dial: Spruce 56?', '这三份附件的「Oven dial」是什么？只看最新一份。'):
            self.assertEqual(self.explicit(q, records, matched).kind, "source_excerpts")

    def test_explicit_field_true_conflict_or_missing_sibling_is_not_a_model_result(self):
        q="查原文字段：封签号"
        contradict=["封签号: CEDAR 61","封签号: IRIS 73","封签号: CEDAR 61"]
        for raw in (reply(claim("CEDAR 61",(1,1),(3,1))),
                    reply(claim("CEDAR 61",(1,1),(3,1)),claim("IRIS 73",(2,1)),status="conflict")):
            p=self.explicit(q,contradict,raw)
            self.assertEqual((p.kind,p.receipt()["groups"]),("unavailable",[]))
            self.assertNotIn("CEDAR 61",p.owner_text)
            self.assertNotIn("IRIS 73",p.owner_text)
        missing=self.explicit(q,["封签号: CEDAR 61","其他标签: CEDAR 61"],
                              reply(claim("CEDAR 61",(1,1),(2,1))))
        self.assertEqual(missing.kind,"unavailable")
        no_candidate=self.explicit(q,contradict,reply(status="missing"))
        self.assertEqual(no_candidate.kind,"candidate_insufficient")
        self.assertIn("不代表",no_candidate.owner_text)

    def test_same_physical_span_cannot_be_presented_as_distinct_model_claims(self):
        text="Gauge: Indigo 74 kPa ; Backup: Silver 29"
        other="Auxiliary: Indigo 74 kPa"
        q="Locate the selected phrases for manual checking."
        for status in ("answer","conflict"):
            bad=self.explicit(q,[text,other],reply(
                claim("Indigo 74", (1,1),(2,1)),
                claim("74 kPa", (2,1)),claim("Silver 29",(1,1)),status=status))
            self.assertEqual((bad.kind,bad.receipt()["groups"]),("unavailable",[]))
            self.assertNotIn("Indigo",bad.owner_text)
            self.assertNotIn("Silver",bad.owner_text)
        good=self.explicit(q,[text,other],reply(
            claim("Indigo 74",(1,1)),claim("74 kPa",(2,1)),claim("Silver 29",(1,1)),status="conflict"))
        self.assertEqual(good.kind,"source_excerpts")
        self.assertEqual([len(g) for g in good.receipt()["groups"]],[1,1,1])
        self.assertIn(text,good.owner_text)
        self.assertIn(other,good.owner_text)

    def test_two_different_entities_do_not_become_a_conflict_via_model_status(self):
        claims = (claim("Amber", (1,1)), claim("Green",(2,1)))
        cards=[self.explicit("Which rack uses these?", ["North rack: Amber","South rack: Green"],
                             reply(*claims,status=k)) for k in ("conflict","answer")]
        self.assertEqual([c.kind for c in cards], ["source_excerpts"]*2)
        self.assertEqual(cards[0].owner_text,cards[1].owner_text)
        self.assertNotIn("「Amber」",cards[0].owner_text)
        self.assertIn("附件 1 第 1 行：North rack: Amber",cards[0].owner_text)

    def test_grouped_source_spans_keep_original_context_and_do_not_label_incidental_values(self):
        records = ["Sample print: V-407 ; Rejected foil: Z-809",
                   "Registration: Q-516 ; Retained proof: V-407",
                   "Uncited calibration: J-233"]
        claims = (claim("Q-516", (2,1)), claim("V-407", (2,1), (1,1)))
        q = "Which literal strings should be checked manually? No conclusion yet."
        cards = [self.explicit(q,records,reply(*claims,status=status))
                 for status in ("answer","conflict")]
        p = cards[0]
        self.assertEqual(p.kind,"source_excerpts")
        self.assertEqual(p.owner_text,cards[1].owner_text)
        group = ("1. 所选文字：Q-516\n   模型所列位置：附件 2 第 1 行\n"
                 "2. 所选文字：V-407\n   模型所列位置：附件 2 第 1 行；附件 1 第 1 行")
        self.assertIn(group,p.owner_text)
        for slot,line_text in enumerate(records[:2],1):
            quote=f"附件 {slot} 第 1 行：{line_text}"
            self.assertEqual(p.owner_text.count(quote),1)
            self.assertLess(p.owner_text.index(group),p.owner_text.index(quote))
        self.assertNotIn("所选文字：Z-809",p.owner_text)
        self.assertNotIn(records[2],p.owner_text)
        self.assertIn("不能据此作答或判定矛盾",p.owner_text)
        self.assertEqual([[a["slot"] for a in group] for group in p.receipt()["groups"]],[[2],[2,1]])
        self.assertNotIn("Q-516",json.dumps(p.receipt()))
        wrong=self.explicit(q,records,reply(claim("Q-516",(2,1)),claim("V-407",(3,1))))
        self.assertEqual(wrong.kind,"unavailable")
        self.assertEqual(wrong.receipt()["groups"],[])
        self.assertNotIn("Q-516",wrong.owner_text)

    def test_answer_receipt_no_prose_and_no_mutation(self):
        p = self.see(reply(claim("鸢紫", (1, 2))))
        data = json.dumps(p.receipt(), ensure_ascii=False)
        for fragment in ("鸢紫", "notes.txt", "色号", self.q.decode()):
            self.assertNotIn(fragment, data)
            self.assertNotIn(fragment, repr(p))
        p.receipt()["groups"][0][0]["slot"] = 99
        self.assertEqual(p.receipt()["groups"][0][0]["slot"], 1)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            p.kind = "source_excerpts"


if __name__ == "__main__":
    unittest.main()
