"""Pure composer candidates; new synthetic text, no files/model/transport."""
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch

from attachment_row_witness import (
    RowWitnessPlan, build_row_relation_query, derive_row_witness, propose_row_relation,
)

SCHEMA = "relation-plan-proposal/1"
POSITIVE = (
    ("帮我查一下「资产编号」是「Finch-41」的「停放区」原文是什么？", 2,
     ("资产编号", "Finch-41", "停放区")),
    ("请核对一下这些附件里，“登记序号”等于“苍鹭 29”时，“仓位”的原文值是什么", 3,
     ("登记序号", "苍鹭 29", "仓位")),
    ('看看这批附件中 "Unit ID"为"Raven-7"时,"Storage Bay"原文值是多少?', 8,
     ("Unit ID", "Raven-7", "Storage Bay")),
    ("「收样点」为「青组-06」的「封签号码」的原文写的是什么。", 4,
     ("收样点", "青组-06", "封签号码")),
    ("请帮我看看这些附件中「箱号」等于「Blue_001」时「架位」原文是多少", 5,
     ("箱号", "Blue_001", "架位")),
)

NEGATIVE = (
    # Explicit old production query does not need to be converted.
    "逐份核对这2份附件中「资产编号」为「Finch-41」的「停放区」原文值",
    "帮我看看「资产编号」是「Finch-41」的「停放区」", # missing question/operation
    "帮我看看资产编号是「Finch-41」的「停放区」原文是什么？",
    "帮我看看「资产编号」是「Finch-41」的停放区原文是什么？",
    "帮我看看「资产编号」是Finch-41的「停放区」原文是什么？",
    "帮我看看「资产编号」是「Finch-41」的「停放区」是什么？", # not explicitly literal
    "请问最新「资产编号」是「Finch-41」的「停放区」原文是什么？",
    "帮我看看「资产编号」是「Finch-41」的最新「停放区」原文是什么？",
    "只看第一份附件中「资产编号」是「Finch-41」的「停放区」原文是什么？",
    "只看「资产编号」是「Finch-41」的「停放区」原文是什么？",
    "帮我看看「资产编号」不等于「Finch-41」的「停放区」原文是什么？",
    "帮我看看「资产编号」不是「Finch-41」的「停放区」原文是什么？",
    "帮我比较「资产编号」是「Finch-41」时「停放区」原文是什么？",
    "帮我查一下「资产编号」是「Finch-41」和「Finch-42」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「Finch-41」的「停放区」和「位置」原文是什么？",
    "帮我查一下「资产编号」是「Finch-41」的「停放区」原文是什么？再生成总结",
    "帮我查一下「资产编号」是「Finch-41」的「停放区」原文是什么？\n",
    " 帮我查一下「资产编号」是「Finch-41」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是“Finch-41”的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「Finch-41」的“停放区”原文是什么？",
    "帮我查一下「资产编号」是「Finch-41 」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「 Finch-41」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「Finch\u200b-41」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「Finch\n41」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「http://invalid.test」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「a/b.txt」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「../file」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「」的「停放区」原文是什么？",
    "帮我查一下「资产编号」是「Finch-41」的「资产编号」原文是什么？",
    "",
)

BAD_COUNTS = (0, 1, 9, True, False, 2.0, "2", None)
VALID = {"schema":SCHEMA, "entity_field":"资产编号", "entity":"Finch-41", "target_field":"停放区"}


class RelationPlanProposalTests(TestCase):
    def test_fresh_natural_questions_and_exact_round_trip(self):
        for draft,count,slots in POSITIVE:
            with self.subTest(count=count):
                a,b,c=slots
                candidate=propose_row_relation(draft,count)
                self.assertEqual(candidate,{"schema":SCHEMA,"entity_field":a,"entity":b,"target_field":c})
                exact=build_row_relation_query(candidate,count)
                self.assertEqual(exact,f"逐份核对这{count}份附件中「{a}」为「{b}」的「{c}」原文值")
                self.assertEqual(RowWitnessPlan.parse(exact),RowWitnessPlan(count,a,b,c))
                self.assertIsNone(RowWitnessPlan.parse(draft))
                self.assertIsNone(propose_row_relation(exact,count))

    def test_no_unquoted_missing_extra_condition_or_ambiguous_guesses(self):
        for index,draft in enumerate(NEGATIVE):
            with self.subTest(index=index):
                self.assertIsNone(propose_row_relation(draft,2))
        for count in BAD_COUNTS:
            self.assertIsNone(propose_row_relation(POSITIVE[0][0],count))
            self.assertIsNone(build_row_relation_query(VALID,count))
        for draft in (None,12,b"literal",[],{}, "x"*1025, "\ud800"):
            self.assertIsNone(propose_row_relation(draft,2))

    def test_edited_visible_candidate_fails_closed_on_any_nonliteral_or_extra_field(self):
        self.assertIsNotNone(build_row_relation_query({**VALID,"target_field":"目标列 2"},7))
        for extra in ("count","expected_count","files","filename","path","url","answer",
                      "value","scope","sha256","provider","instructions"):
            self.assertIsNone(build_row_relation_query({**VALID,extra:"not proposal"},2))
        for missing in VALID:
            self.assertIsNone(build_row_relation_query({k:v for k,v in VALID.items() if k!=missing},2))
        for candidate in (None,[], True, "literal", {**VALID,"schema":"relation-plan-proposal/2"},
                {**VALID,"schema":1},{**VALID,"entity":False},{**VALID,"entity":1},
                {**VALID,"entity":{"literal":"Finch"}},{**VALID,"entity":["Finch"]},
                {**VALID,"entity":"Finch\n41"},{**VALID,"entity":"Finch\u200f41"},
                {**VALID,"entity":" Finch"},{**VALID,"entity":"Finch "},
                {**VALID,"entity":"ssh://host/path"},{**VALID,"entity":"foo.txt"},
                {**VALID,"entity":"A/B"},{**VALID,"entity":"A.B"},
                {**VALID,"entity":"\ud800"},{**VALID,"entity":"X"*65},
                {**VALID,"target_field":VALID["entity_field"]}):
            self.assertIsNone(build_row_relation_query(candidate,2))
        self.assertIsNotNone(build_row_relation_query({**VALID,"entity":"青"*64},2))
        self.assertIsNone(build_row_relation_query({**VALID,"entity":"青"*65},2))

    def test_old_exact_parser_still_accepts_its_original_wider_label_grammar(self):
        old = "逐份核对这两份附件中「Module.ID」为「A/B-72」的「目标位置」原文值。"
        expected=RowWitnessPlan(2,"Module.ID","A/B-72","目标位置")
        self.assertEqual(RowWitnessPlan.parse(old),expected)
        self.assertIsNone(propose_row_relation(old,2))
        self.assertIsNone(build_row_relation_query({**VALID,"entity":"A/B-72"},2))

    def test_candidate_is_not_authority_or_a_model_or_file_operation(self):
        draft,count,_=POSITIVE[0]
        with patch("attachment_row_witness._pack",side_effect=AssertionError("must not inspect files")),\
             patch("attachment_row_witness.sha256",side_effect=AssertionError("no hash or proof")):
            candidate=propose_row_relation(draft,count)
            self.assertIsNotNone(candidate)
            exact=build_row_relation_query(candidate,count)
            self.assertIsNotNone(exact)
        # Neither the raw natural question nor a candidate dictionary can be
        # used as the exact registered question or supply an original proof.
        with patch("attachment_row_witness._pack",side_effect=AssertionError("no admission")):
            q=draft.encode()
            self.assertIsNone(derive_row_witness(q,(),sealed_manifest=(),question_sha256=sha256(q).hexdigest()))
            self.assertIsNone(derive_row_witness(candidate,(),sealed_manifest=(),question_sha256="0"*64))
