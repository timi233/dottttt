"""Completely synthetic original bytes and replies; never calls a model or endpoint."""
from hashlib import sha256
from io import BytesIO
import json
import unittest

from attachment_typed_projection import project_typed_reply
from evidence.office.docx_fixture import document, para
from test_xlsx_intake import packed, parts, sheet


def row(name, data):
    return name, data, sha256(data).hexdigest()


def pins(rows):
    return tuple((n, h) for n, _, h in rows)


def word(n):
    return {"kind": "word_paragraph", "paragraph": n}


def line(n):
    return {"kind": "text_line", "line": n}


def cell(s="项目", addr="C9"):
    return {"kind": "xlsx_cell", "sheet": s, "address": addr}


def claim(value, *refs):
    return {"value": value, "citations": [{"slot": slot, "locator": pos} for slot, pos in refs]}


def reply(*claims, status="answer"):
    return json.dumps({"status": status, "claims": claims}, ensure_ascii=False)


def xml(value):
    return f'<row r="9"><c r="C9" t="inlineStr"><is><t>{value}</t></is></c></row>'


class TypedProjectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.q = "哪批陶土有色卡？".encode()
        cls.h = sha256(cls.q).hexdigest()
        cls.rows = (
            row("封样.txt", "备份\n批次：榆-7。\n".encode()),
            row("封样.docx", document("说明", "", "色卡：榆-7。")),
            row("封样.xlsx", packed(parts(sheet(xml("榆-7")), secondary=sheet(xml("楠-9"))))),
            row("封样.docx", document("说明", "", "色卡：楠-9。")),
        )

    def see(self, raw, rows=None, **changes):
        rows = self.rows if rows is None else rows
        p = {"sealed_manifest": pins(rows), "question_sha256": self.h}
        p.update(changes)
        return project_typed_reply(self.q, rows, raw, **p)

    def withheld(self, card):
        self.assertEqual((card.kind, card.receipt()["groups"]), ("unavailable", []))
        self.assertNotIn("榆-7", card.owner_text)
        self.assertNotIn("楠-9", card.owner_text)

    def test_admitted_question_tab_is_not_normalized_or_a_relaxed_citation(self):
        q = "核对：\t哪批陶土有色卡？".encode()
        digest = sha256(q).hexdigest()
        valid = reply(claim("榆-7", (2, word(3)), (3, cell())))
        def read(raw, question=q, pin=digest):
            return project_typed_reply(question, self.rows, raw, sealed_manifest=pins(self.rows),
                                       question_sha256=pin)
        card = read(valid)
        self.assertEqual(card.kind, "source_excerpts")
        self.assertIn("附件 2 正文第 3 段", card.owner_text)
        self.withheld(read(valid, pin=sha256(q.replace(b"\t", b" ")).hexdigest()))
        self.withheld(read(reply(claim("榆-7", (3, cell("项目\t"))))))
        self.withheld(read(reply(claim("榆-7\t", (2, word(3))))))
        for control in ("\r", "\0", "\v", "\f", "\u202e", "\u2028"):
            bad = q.replace(b"\t", control.encode())
            self.withheld(read(valid, bad, sha256(bad).hexdigest()))

    def test_mixed_unit_anchors_and_plain_quotes_not_a_verdict(self):
        raw = reply(claim("榆-7", (2, word(3)), (3, cell()), (1, line(2))))
        card = self.see(raw)
        self.assertEqual(card.kind, "source_excerpts")
        for s in ("附件 1 第 2 行：批次：榆-7。", "附件 2 正文第 3 段：色卡：榆-7。",
                  "附件 3 工作表「项目」单元格 C9：榆-7", "已核对位置", "未确认"):
            self.assertIn(s, card.owner_text)
        for s in ('"citations"', "楠-9", "封样", "附件 4", "第 3 行"):
            self.assertNotIn(s, card.owner_text)
        r = card.receipt()
        self.assertRegex(r["scope_sha256"], r"^[a-f0-9]{64}$")
        anchors, = r["groups"]
        self.assertEqual([(a["locator"], a["slot"]) for a in anchors],
                         [(word(3), 2), (cell(), 3), (line(2), 1)])
        for a, lit in zip(anchors, ["色卡：榆-7。", "榆-7", "批次：榆-7。"], strict=True):
            self.assertEqual(lit.encode()[a["unit_utf8_start"]:a["unit_utf8_end"]], "榆-7".encode())
        rtxt = json.dumps(r, ensure_ascii=False)
        for s in ("色卡", "榆", "楠", "封样", self.q.decode(), self.h):
            self.assertNotIn(s, rtxt)
        anchors[0]["locator"].clear()
        self.assertEqual(card.receipt()["groups"][0][0]["locator"], word(3))

    def test_conflict_two_exact_values_without_adjudication(self):
        raw = reply(claim("榆-7", (2, word(3)), (3, cell())),
                    claim("楠-9", (4, word(3)), (3, cell("记录"))), status="conflict")
        card = self.see(raw)
        self.assertEqual(card.kind, "source_excerpts")
        self.assertIn("未确认", card.owner_text)
        self.assertIn("不能据此作答或判定矛盾", card.owner_text)
        self.assertIn("附件 3 工作表「记录」单元格 C9", card.owner_text)

    def test_grouped_literal_spans_keep_distinct_workbook_and_paragraph_positions(self):
        paragraph_text="Ink trial: IRIS-17 ; discard QUARTZ-60"
        cell_text="Plate B: ELM-39 ; retained IRIS-17"
        rows=(row("trial.docx",document(paragraph_text)),
              row("plate.xlsx",packed(parts(sheet(xml(cell_text)),
                                            secondary=sheet(xml("Uncited CEDAR-10"))))))
        claims=(claim("ELM-39",(2,cell())),claim("IRIS-17",(2,cell()),(1,word(1))))
        p=self.see(reply(*claims,status="answer"),rows)
        conflict=self.see(reply(*claims,status="conflict"),rows)
        self.assertEqual((p.kind,p.owner_text),(conflict.kind,conflict.owner_text))
        self.assertEqual(p.kind,"source_excerpts")
        group=("1. 所选文字：ELM-39\n   模型所列位置：附件 2 工作表「项目」单元格 C9\n"
               "2. 所选文字：IRIS-17\n   模型所列位置：附件 2 工作表「项目」单元格 C9；附件 1 正文第 1 段")
        self.assertIn(group,p.owner_text)
        for quote in (f"附件 1 正文第 1 段：{paragraph_text}",
                      f"附件 2 工作表「项目」单元格 C9：{cell_text}"):
            self.assertEqual(p.owner_text.count(quote),1)
            self.assertLess(p.owner_text.index(group),p.owner_text.index(quote))
        self.assertNotIn("所选文字：QUARTZ-60",p.owner_text)
        self.assertNotIn("CEDAR-10",p.owner_text)
        self.assertNotIn("工作表「记录」",p.owner_text)
        self.assertNotIn("ELM-39",json.dumps(p.receipt()))
        bad=self.see(reply(claim("ELM-39",(2,cell())),claim("IRIS-17",(2,cell("记录")))),rows)
        self.assertEqual((bad.kind,bad.receipt()["groups"]),("unavailable",[]))
        self.assertNotIn("ELM-39",bad.owner_text)

    def test_distinct_model_claim_groups_require_disjoint_physical_spans(self):
        text="Pressure: Cedar 85 kPa ; Spare: Willow 17"
        rows=(row("label.txt",(text+"\n").encode()),
              row("label.docx",document(text)),
              row("label.xlsx",packed(parts(sheet(xml(text))))))
        for slot,loc in ((1,line(1)),(2,word(1)),(3,cell())):
            for status in ("answer","conflict"):
                with self.subTest(slot=slot,status=status):
                    overlap=self.see(reply(claim("Cedar 85",(slot,loc)),claim("85 kPa",(slot,loc)),
                                           claim("Willow 17",(1,line(1))),status=status),rows)
                    self.assertEqual((overlap.kind,overlap.receipt()["groups"]),("unavailable",[]))
                    self.assertNotIn("Cedar",overlap.owner_text)
                    self.assertNotIn("Willow",overlap.owner_text)
        disjoint=self.see(reply(claim("Cedar 85",(1,line(1)),(3,cell())),
                                claim("85 kPa",(2,word(1))),claim("Willow 17",(3,cell())),
                                status="conflict"),rows)
        self.assertEqual(disjoint.kind,"source_excerpts")
        self.assertEqual([len(g) for g in disjoint.receipt()["groups"]],[2,1,1])
        self.assertIn(text,disjoint.owner_text)

    def test_declared_count_mismatch_withholds_typed_candidates_and_model_missing(self):
        rows = (row("part.txt", b"Glaze: Finch 27"), row("part.docx", document("Glaze: Finch 27")))
        q = b'What is "Glaze" across all three attachments?'
        for raw in (reply(claim("Finch 27", (1, line(1)), (2, word(1)))), reply(status="missing")):
            card = project_typed_reply(q, rows, raw, sealed_manifest=pins(rows), question_sha256=sha256(q).hexdigest())
            self.assertEqual((card.kind, card.receipt()["groups"]), ("unavailable", []))
            self.assertNotIn("Finch", card.owner_text)

    def test_exact_field_across_mixed_originals_requires_the_full_value_at_the_right_place(self):
        from test_attachment_typed_field import cols
        key, value, wrong = "Firing label", "Orchid 35", "Ochre 18"
        header = cols(1, "Field", "Value")
        def records(word_value=value, sheet_value=value, extra="", label=key):
            return (row("record.txt", f"Spare: {wrong}\n{key}: {value}\n".encode()),
                    row("record.docx", document(f"{key}: {word_value}", "", f"Spare: {wrong}")),
                    row("record.xlsx", packed(parts(sheet(header + cols(7, label, sheet_value) +
                                                          cols(8, "Spare", wrong) + extra)))))
        q = b'What is "Firing label" in the attachments?'
        correct = ((3, cell(addr="B7")), (1, line(2)), (2, word(1)))
        def show(rows, raw, question=q):
            return project_typed_reply(question, rows, raw, question_sha256=sha256(question).hexdigest(),
                                       sealed_manifest=pins(rows))
        raw = reply(claim(value, *correct))
        ok = show(records(), raw)
        self.assertEqual(ok.kind, "literal_field_agreement")
        self.assertIn("3 份原件", ok.owner_text)
        self.assertIn(value, ok.owner_text)
        self.assertIn("字段 A7 / 值 B7", ok.owner_text)
        self.assertNotIn(wrong, ok.owner_text)
        self.assertEqual([a["slot"] for a in ok.receipt()["groups"][0]], [3, 1, 2])
        self.assertNotIn(value, json.dumps(ok.receipt()))
        negatives = [(records(), reply(claim(wrong, (1, line(1)), (2, word(3)), (3, cell(addr="B8"))))),
                     (records(), reply(claim(value, *correct[:2]))),
                     (records(), reply(claim("Orchid", *correct))),
                     (records(), reply(claim(value, *correct), claim(wrong, (2,word(3))), status="conflict")),
                     (records(extra=cols(10, "Other", value)), reply(claim(value, (3,cell(addr="B10")), *correct[1:]))),
                     (records(extra=cols(9, key, value)), raw),
                     (records(extra=cols(9, key, wrong)), raw),
                     (records(extra=cols(9, key, None)), raw),
                     (records(label="Earlier firing label"), raw)]
        for rows, proposed in negatives:
            with self.subTest(proposed=proposed):
                blocked = show(rows, proposed)
                self.assertEqual((blocked.kind, blocked.receipt()["groups"]), ("unavailable", []))
                self.assertNotIn(wrong, blocked.owner_text)
                self.assertNotIn(value, blocked.owner_text)
        broad = show(records(), raw, b"Which sample label applies to the current batch?")
        self.assertEqual(broad.kind, "source_excerpts")
        self.assertIn("不能据此作答", broad.owner_text)

    def test_typed_siblings_allow_only_the_exact_text_target(self):
        from test_attachment_typed_field import cols, typed_row
        key, value = "Pass count code", "1"
        q = f'What is "{key}" in the attachments?'.encode()
        header = cols(1, "Field", "Value")
        sheet_rows = header + typed_row(3, "Spare count", "b", "1")
        def excel(target_row):
            return row("test.xlsx", packed(parts(sheet(sheet_rows + target_row))))
        text, docx = row("test.txt", f"{key}: {value}".encode()), row("test.docx", document(f"{key}: {value}"))
        def show(workbook, address="B7"):
            rows = (text, docx, workbook)
            raw = reply(claim(value, (1, line(1)), (2, word(1)), (3, cell(addr=address))))
            return project_typed_reply(q, rows, raw, sealed_manifest=pins(rows), question_sha256=sha256(q).hexdigest())
        normal = excel(cols(7, key, value) + typed_row(9, "Other", "n", "514.2"))
        ok = show(normal)
        self.assertEqual(ok.kind, "literal_field_agreement")
        self.assertIn("字段 A7 / 值 B7", ok.owner_text)
        self.assertNotIn("Spare count", ok.owner_text)
        self.assertNotIn("514.2", ok.owner_text)
        for card in (show(normal, "B3"),
                     show(excel(typed_row(7, key, "b", "1"))),
                     show(excel(typed_row(7, key, "n", "1"))),
                     show(excel(cols(7, key, value) + typed_row(9, key, "n", "1")))):
            self.assertEqual((card.kind, card.receipt()["groups"]), ("unavailable", []))
        # Even an all-Excel exact candidate does not carry a typed claim.
        # The typed comparison capability is solely the offline owner action.
        numeric = (excel(typed_row(7, key, "n", "1")),) * 2
        proposed = reply(claim(value, (1, cell(addr="B7")), (2, cell(addr="B7"))))
        card = project_typed_reply(q, numeric, proposed, sealed_manifest=pins(numeric),
                                   question_sha256=sha256(q).hexdigest())
        self.assertEqual((card.kind, card.receipt()["groups"]), ("unavailable", []))

    def test_exact_field_anchors_only_complete_rhs_not_matching_key_or_neighbor(self):
        from test_attachment_typed_field import cols
        key, value = "印章 槐木 型号", "槐木"
        q = f'What is "{key}" in the attachments?'.encode()
        text = f"{key}：  {value}  "
        paragraph = f"  {key}: {value}"
        grid = cols(1, "Field", "Value") + cols(4, key, value) + cols(7, "Other", value)
        def make(t=text, p=paragraph, extra=()):
            return (row("seal.txt", ("Other: " + value + "\n" + t).encode()),
                    row("seal.docx", document("", p, *extra)),
                    row("seal.xlsx", packed(parts(sheet(grid)))))
        rows = make()
        refs = ((1, line(2)), (2, word(2)), (3, cell(addr="B4")))
        def see(rs, proposed, question=q, manifest=None):
            return project_typed_reply(question, rs, proposed, question_sha256=sha256(question).hexdigest(),
                                       sealed_manifest=pins(rs) if manifest is None else manifest)
        raw = reply(claim(value, *refs))
        ok = see(rows, raw)
        self.assertEqual(ok.kind, "literal_field_agreement")
        self.assertIn(f"原文记录的值为「{value}」", ok.owner_text)
        group, = ok.receipt()["groups"]
        for item, (slot, loc), unit in zip(group, refs, (text, paragraph, value), strict=True):
            # Same token is also a whole word in the key: verify the physical
            # UTF-8 offset on the RHS, not merely that slicing yields the token.
            start = unit.encode().rindex(value.encode())
            self.assertEqual(item, dict(slot=slot, locator=loc, unit_utf8_start=start,
                                        unit_utf8_end=start + len(value.encode())))
        negatives = [
            see(rows, raw, b"Which seal is approved?"),  # ambiguous open-ended span
            see(make(t=f"{key}: {value} paired"), raw),  # key matches; whole RHS does not
            see(make(p=f"{key}: {value} {value}"), raw),
            see(make(extra=(paragraph,)), raw),         # right record occurs twice
            see(make(p="Other: " + value), raw),        # requested field absent
            see(rows, reply(claim(value, (1, line(1)), *refs[1:]))),
            see(rows, reply(claim(value, *refs[:2], (3, cell(addr="B7"))))),
            see(rows, reply(claim(value, *refs[:2]))),
            see(make(t=text + " "), raw, manifest=pins(rows))]
        for denied in negatives:
            self.assertEqual((denied.kind, denied.receipt()["groups"]), ("unavailable", []))
            self.assertNotIn(value, denied.owner_text)

    def test_missing_is_not_absence_and_binds_to_question_and_order(self):
        raw = reply(status="missing")
        card = self.see(raw)
        self.assertEqual(card.kind, "candidate_insufficient")
        self.assertIn("不代表", card.owner_text)
        self.assertEqual(card.receipt()["groups"], [])
        rearranged = self.see(raw, self.rows[::-1])
        self.assertNotEqual(card.receipt()["scope_sha256"], rearranged.receipt()["scope_sha256"])
        self.withheld(self.see(raw, question_sha256=sha256(b"another").hexdigest()))
        q2 = b"ask differently"
        other = project_typed_reply(q2, self.rows, raw, question_sha256=sha256(q2).hexdigest(),
                                    sealed_manifest=pins(self.rows))
        self.assertNotEqual(card.receipt()["scope_sha256"], other.receipt()["scope_sha256"])

    def test_wrong_slot_format_coordinates_types_or_case_withhold_everything(self):
        for slot, pos in ((2, line(3)), (1, word(2)), (2, word(2)), (2, word(True)), (2, word(2.0)),
                          (3, cell("记录")), (3, cell(" 项目")), (3, cell(addr="c9")), (3, cell(addr="C09")),
                          (4, word(3)), (1, line(3)), (0, line(2)), (True, line(2)),
                          (1, {"line": 2}), (1, {**line(2), "paragraph": 2}),
                          (3, {**cell(), "sheet": ["项目"]})):
            with self.subTest(slot=slot, loc=pos):
                self.withheld(self.see(reply(claim("楠-9", (4, word(3))), claim("榆-7", (slot, pos)))))

    def test_each_claim_requires_value_in_each_of_its_citations(self):
        self.withheld(self.see(reply(claim("榆-7", (1, line(2)), (3, cell("记录"))))))
        self.withheld(self.see(reply(claim("榆-7", (1, line(2)), (1, line(2))))))
        self.withheld(self.see(reply(claim("榆-7", (1, line(2))), claim("榆-7", (2, word(3))))))
        self.withheld(self.see(reply(claim("榆-7", (1, line(2))), status="conflict")))

    def test_distinct_entities_do_not_become_a_conflict_by_model_label(self):
        records = (row("sample.docx", document("Bin North: Beige")),
                   row("sample.xlsx", packed(parts(sheet(xml("Bin South: Orange"))))))
        claims = (claim("Orange", (2,cell())), claim("Beige", (1,word(1))))
        diff = self.see(reply(*claims,status="conflict"),records)
        normal = self.see(reply(*claims,status="answer"),records)
        self.assertEqual(diff.kind, normal.kind)
        self.assertEqual(diff.kind,"source_excerpts")
        self.assertEqual(diff.owner_text,normal.owner_text)
        self.assertIn("附件 2 工作表「项目」单元格 C9：Bin South: Orange",diff.owner_text)
        self.assertNotIn("「Orange」",diff.owner_text)

    def test_entire_manifest_bound_even_if_only_first_or_none_cited(self):
        stale = self.rows[:-1] + (row("封样.docx", document("色卡：调换。")),)
        pins0 = pins(self.rows)
        for records in (self.rows[:-1], self.rows[::-1], stale, self.rows[:-1] + (self.rows[1],),
                        self.rows[:-1] + ((self.rows[-1][0], self.rows[1][1], self.rows[-1][2]),)):
            for raw in (reply(claim("榆-7", (1, line(2)))), reply(status="missing")):
                self.withheld(self.see(raw, records, sealed_manifest=pins0))

    def test_hidden_or_formula_original_invalidates_uncited_sibling(self):
        xhidden = packed(parts(sheet('<row r="9" hidden="1"><c r="C9"><v>681</v></c></row>')))
        xformula = packed(parts(sheet('<row r="9"><c r="C9"><f>1+1</f><v>681</v></c></row>')))
        whidden = document(body=para("可见") + '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>681</w:t></w:r></w:p>')
        for opaque in (row("其他.xlsx", xhidden), row("其他.xlsx", xformula), row("其他.docx", whidden)):
            rows = (self.rows[0], opaque)
            for raw in (reply(claim("榆-7", (1, line(2)))), reply(status="missing"),
                        reply(claim("681", (2, cell())))):
                self.withheld(self.see(raw, rows))

    def test_unambiguous_exact_complete_token_boundaries(self):
        rows = (row("数据.docx", document("合成: -42.75% ; UNIT-309 ; Café ; REPEAT ; REPEAT")),)
        ref = (1, word(1))
        for v in ("42.75", "-42", "75", "-42.75", "309", "UNIT", "Caf", "Cafe\u0301",
                  "REPEAT", " UNIT-309", "unit-309"):
            with self.subTest(v=v):
                self.withheld(self.see(reply(claim(v, ref)), rows))
        self.assertEqual(self.see(reply(claim("-42.75%", ref), claim("Café", ref)), rows).kind,
                         "source_excerpts")

    def test_embedded_fraction_sign_range_identifiers_not_rewritten(self):
        for unit, truncated in ((".25", "25"), ("-.25", "25"), ("$-25", "-25"), ("5–10", "10"),
                                ("sample@field.test", "field.test")):
            with self.subTest(unit=unit):
                rows = (row("样本.xlsx", packed(parts(sheet(xml(unit))))),)
                self.withheld(self.see(reply(claim(truncated, (1, cell()))), rows))
                self.assertEqual(self.see(reply(claim(unit, (1, cell()))), rows).kind, "source_excerpts")

    def test_excel_original_cell_types_are_not_interchangeable(self):
        body = ('<row r="8"><c r="A8" t="b"><v>1</v></c><c r="B8"><v>1</v></c>'
                '<c r="C8" t="inlineStr"><is><t>1</t></is></c>'
                '<c r="D8" t="b"><v>1</v></c><c r="E8" t="b"><v>0</v></c>'
                '<c r="F8" t="d"><v>2027-01-04</v></c>'
                '<c r="G8" t="inlineStr"><is><t>2027-01-04</t></is></c></row>')
        rows = (row("raw.xlsx",packed(parts(sheet(body)))), row("raw.docx",document("Note")))
        def at(a):
            return (1, cell(addr=a))
        for a, b, value in (("A8","B8","1"), ("A8","C8","1"), ("B8","C8","1"),
                            ("F8","G8","2027-01-04")):
            with self.subTest(a=a,b=b):
                self.withheld(self.see(reply(claim(value, at(a), at(b))), rows))
        same_type = self.see(reply(claim("1", at("A8"), at("D8")),
                                   claim("0", at("E8")), status="answer"), rows)
        self.assertEqual(same_type.kind, "source_excerpts")
        self.assertIn("所选文字：1\n   模型所列位置：附件 1 工作表「项目」单元格 A8"
                      "〔原始单元格类型：布尔值（1 = TRUE）〕", same_type.owner_text)
        self.assertIn("原始单元格类型：布尔值（0 = FALSE）", same_type.owner_text)
        self.assertNotIn("单元格 B8",same_type.owner_text)
        self.assertNotIn("boolean", json.dumps(same_type.receipt()))
        for pos, value, label in (("B8","1","数值（未格式化）"),("C8","1","文本"),
                                  ("F8","2027-01-04","日期（未格式化）"),("G8","2027-01-04","文本")):
            p = self.see(reply(claim(value, at(pos))), rows)
            self.assertEqual(p.kind, "source_excerpts")
            self.assertIn(f"单元格 {pos}：{value} 〔原始单元格类型：{label}〕", p.owner_text)

    def test_raw_numeric_or_duplicate_fields_unsalvaged_and_no_extra_results(self):
        for raw in (None, {}, '{"status":"missing","status":"answer","claims":[]}',
                    '{"status":"missing","claims":[],"extra":"SOURCE"}', '{"status":"missing","claims":NaN}',
                    '{"status":"answer","claims":['+'['*1100+']'*1100+']}',
                    'x'*16385, '{"status":"missing","claims":[]} trailing',
                    reply(claim("榆-7", (1, line(2))), status="missing"), reply(status="answer"),
                    reply(claim("榆-7", (1, line(2)))).replace('"slot": 1', '"slot": 2, "slot": 1')):
            with self.subTest(case=str(raw)[:40]):
                self.withheld(self.see(raw))

    def test_real_writer_generated_office_documents_same_batch(self):
        try:
            import docx
            import openpyxl
        except ImportError:
            self.skipTest("optional real fixture producers not installed")
        if (docx.__version__, openpyxl.__version__) != ("1.2.0", "3.1.5"):
            self.skipTest("strict Office source reader pins these stock writer templates")
        doc = docx.Document()
        doc.add_paragraph()
        doc.add_paragraph("釉面：雾白。")
        w = BytesIO()
        doc.save(w)
        b = openpyxl.Workbook()
        b.active.title = "釉料"
        b.active["F12"] = "雾白"
        x = BytesIO()
        b.save(x)
        rows = (row("实际.docx", w.getvalue()), row("实际.xlsx", x.getvalue()),
                row("记录.txt", "备注：雾白。".encode()))
        p = self.see(reply(claim("雾白", (1, word(2)), (2, cell("釉料", "F12")), (3, line(1)))), rows)
        self.assertEqual(p.kind, "source_excerpts")
        self.assertEqual(len(p.receipt()["groups"][0]), 3)
        self.assertIn("工作表「釉料」单元格 F12", p.owner_text)
