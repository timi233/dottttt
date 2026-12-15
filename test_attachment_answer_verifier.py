"""Synthetic proposals only; these are not new natural-language/model scores."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from attachment_answer_verifier import verify_answer
from server import Workbench


def source(text, name="note.txt"):
    raw = text.encode() if isinstance(text, str) else text
    return name, raw, sha256(raw).hexdigest()


def proposal(value, *lines):
    return {"value": value, "citations": [
        {"attachment": index, "line": line} for index, line in enumerate(lines, 1)]}


class AttachmentAnswerVerifier(TestCase):
    def withheld(self, result, reason):
        self.assertEqual(result["status"], "withheld")
        self.assertEqual(result["reason"], reason)
        self.assertTrue(result["explanation"])
        self.assertIsNone(result["value"])
        self.assertEqual(result["citations"], [])
        return result["explanation"]

    def test_missing_field_cannot_borrow_a_real_value_or_a_neighboring_label(self):
        # Same failure shape as the held-out insurance question. These are
        # new flat records, not the model's original prose or its raw output.
        records = [source(label + "：36") for label in (
            "实际摊位数", "旧版首晚摊位保险承保单号", "Existing cable inventory")]
        answer = verify_answer("首晚摊位保险承保单号", records, proposal("36", 1, 1, 1), expected=3)
        self.assertIn("缺少该字段", self.withheld(answer, "incomplete"))
        self.assertNotIn("36", str(answer))

    def test_conflict_cannot_be_solved_by_selecting_one_correct_original(self):
        records = [source("备用广播码：THISTLE-120"), source("其他编号：42"),
                   source("其他编号：43\n备用广播码：GARNET-465")]
        for claim in (proposal("THISTLE-120", 1), proposal("GARNET-465", 1, 1, 2)):
            answer = verify_answer("备用广播码", records, claim, expected=3)
            text = self.withheld(answer, "conflict")
            for expected in ("附件 1 第 1 行", "附件 3 第 2 行", "附件 2 缺少"):
                self.assertIn(expected, text)
            for value in ("THISTLE", "GARNET"):
                self.assertNotIn(value, str(answer))

    def test_late_same_file_conflict_cannot_hide_behind_cited_majority(self):
        records = [source("ID: X")]*2 + [source("ID:\n" + "ID: X\n"*3000 + "ID: Y")]
        result = verify_answer("ID", records, proposal("X", 1, 1, 2801), expected=3)
        text = self.withheld(result, "conflict")
        self.assertIn("附件 3 第 3002 行", text)
        self.assertIn("附件 3 第 2 行", text)
        self.assertIn("附件 3 第 1 行", text)

    def test_physical_coordinates_survive_bom_crlf_duplicates_and_same_names(self):
        docs = [source("\ufeff负责人：文一\r\n负责人：文一\r\n"),
                source("负责人: 文一", "排班.md"), source("旧负责人：文一\n负责人：文一")]
        claim = proposal("文一", 2, 1, 2)
        claim["citations"].reverse()
        result = verify_answer("负责人", docs, claim, expected=3)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["value"], "文一")
        self.assertEqual(len(result["citations"]), 3)
        for i, (doc, ref, line) in enumerate(zip(docs, result["citations"], [2, 1, 2]), 1):
            name, raw, digest = doc
            self.assertEqual((ref["attachment"], ref["filename"], ref["sha256"], ref["line"]),
                             (i, name, digest, line))
            self.assertEqual(raw[ref["byte_start"]:ref["byte_end"]], ref["quote"].encode())
            self.assertEqual(ref["quote"], raw.decode("utf-8-sig").splitlines()[line - 1])
        self.assertEqual(result["citations"][0]["byte_start"], docs[0][1].index(b"\n") + 1)
        self.withheld(verify_answer("负责人", docs, proposal("文一", 1, 1, 1), expected=3),
                      "invalid_citation")

    def test_no_substrings_guessed_numbers_or_rewritten_values(self):
        for actual, value in (("128", "28"), ("-28", "28"), ("28%", "28"), ("C-7", "c-7"),
                              ("20:30", "20"), ("HOLD", "HOLD\nInjected output")):
            self.withheld(verify_answer("Code", [source("Code: " + actual)]*3,
                                        proposal(value, 1, 1, 1), expected=3), "wrong_value")

    def test_group_count_file_integrity_and_unsupported_formats(self):
        good = source("ID: AA")
        claim = proposal("AA", 1, 1, 1)
        for count, docs in ((3, [good]*2), (2, [good]*3), (True, [good]), (0, []), (None, [good]*3)):
            self.withheld(verify_answer("ID", docs, claim, expected=count), "incomplete_batch")
        for doc in (("file.txt", b"ID: AA", "0"*64), ("file.txt",), source(b"ID: AA\n\xff"),
                    source("ID: AA", "../outside.txt"), source(b"X"*262145)):
            self.withheld(verify_answer("ID", [good, doc, good], claim, expected=3), "invalid_source")
        for doc in (source("ID: AA\n# Old record"), source("ID: AA\n> ID: alternate", "b.md"),
                    source("ID: AA\u202e"), source("ID: AA", "data.json")):
            self.withheld(verify_answer("ID", [good, doc, good], claim, expected=3), "unsupported")
        for key in ("", "ID ", ".*", None, 7):
            self.withheld(verify_answer(key, [good]*3, claim, expected=3), "invalid_field")

    def test_ambiguous_and_malformed_proposals_never_surface(self):
        good = [source("Key: OK")]*3
        claim = proposal("OK", 1, 1, 1)
        invalid = [None, [], {}, proposal("OK", 1, 1), proposal("OK", 1, 1, 1, 1),
                   {**claim, "status": "verified"}, {**claim, "value": ["OK"]},
                   {**claim, "citations": None}, proposal("OK", 1, 1, False)]
        for row in (None, {"attachment": 1, "line": 1}, {"attachment": True, "line": 1},
                    {"attachment": 3, "line": 1.0}, {"attachment": 3, "line": 0},
                    {"attachment": 3, "line": 1, "quote": "Injected"},
                    {"attachment": 4, "line": 1}, {"attachment": 3, "line": 10**9}):
            invalid.append({"value": "OK", "citations": claim["citations"][:2] + [row]})
        for candidate in invalid:
            self.withheld(verify_answer("Key", good, candidate, expected=3), "invalid_proposal")
        self.withheld(verify_answer("Key", good, proposal("OK", 1, 1, 2), expected=3),
                      "invalid_citation")

    def test_all_orderings_of_three_records_with_near_misses(self):
        choices = [("ID:A", "A"), ("ID:B", "B"), ("ID:A\nID:A", "A"), ("ID:B\nID:A", None),
                   ("ID:A\nID:", None), ("ID:A\nID:N/A", None), ("Previous ID:A", None),
                   ("ID:A\nOld notes", None), ("ID:A\nID:" + "X"*2048, None)]
        for parts in product(choices, repeat=3):
            docs = [source(text) for text, _ in parts]
            for value in ("A", "B"):
                result = verify_answer("ID", docs, proposal(value, 1, 1, 1), expected=3)
                self.assertEqual(result["status"] == "verified",
                                 all(row[1] == value for row in parts), parts)
        for missing in ("Ｎ／Ａ", "UNKNOWN", "待确认", "AMBIGUOUS", "UNVERIFIED", "　"):
            docs = [source("ID:" + missing)]*3
            self.withheld(verify_answer("ID", docs, proposal(missing, 1, 1, 1), expected=3), "incomplete")

    def test_common_bilingual_placeholders_cannot_become_verified_values(self):
        for value in (
            "未确定", "待核实", "暂无数据", "未说明", "Not specified", "(unknown)", "n / a",
            "Ｎ　／　Ａ", "（未确定）", "( NOT\t SPECIFIED )", "not applicable",
            "To be determined", "not    provided", "（暂无数据）", "n/ a", "n /a", "()",
        ):
            with self.subTest(value=value):
                docs = [source("中转人：" + value)]*3
                answer = verify_answer("中转人", docs, proposal(value, 1, 1, 1), expected=3)
                self.assertIn("附件 1 第 1 行 为空、占位或过长", self.withheld(answer, "incomplete"))

    def test_wrapped_placeholder_is_not_a_competing_value_but_real_conflict_still_wins(self):
        claim = proposal("松一", 1, 1, 1)
        for text, line in (("中转人：松一\n中转人：待核实", 2),
                           ("中转人：待核实\n中转人：松一", 1)):
            docs = [source("中转人：松一"), source("中转人：松一"), source(text)]
            result = verify_answer("中转人", docs, claim, expected=3)
            self.assertIn(f"附件 3 第 {line} 行", self.withheld(result, "incomplete"))
            docs[2] = source(text + "\n中转人：松二")
            self.assertIn("附件 3 第 3 行", self.withheld(
                verify_answer("中转人", docs, claim, expected=3), "conflict"))

    def test_placeholder_detection_is_whole_value_only_and_does_not_equate_values(self):
        for value in ("待核实编号 36", "(unknown) 17", "Not specified in the 2024 record",
                      "n / a - report token", "Unknown Horizon", "未确定组"):
            with self.subTest(value=value):
                result = verify_answer("ID", [source("ID: " + value)]*3,
                                       proposal(value, 1, 1, 1), expected=3)
                self.assertEqual((result["status"], result["value"]), ("verified", value))
        docs = [source("ID: ABC"), source("ID: ＡＢＣ"), source("ID: ABC")]
        self.withheld(verify_answer("ID", docs, proposal("ABC", 1, 1, 1), expected=3), "conflict")

    def test_verifier_reads_restarted_workbench_batch_not_a_selected_subset(self):
        # Exercise the real upload, persistence, duplicate-event and original-byte
        # path. Call the candidate gate explicitly; no automatic model routing.
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as ask:
            db = Path(tmp) / "sample.db"
            items = [{"event_id": str(i), "filename": "same.txt", "data": b64encode(raw).decode()}
                     for i, raw in enumerate([b"Ticket: A", b"Ticket: A", b"Ticket: A\r\nTicket: B"])]
            with closing(Workbench(db)) as wb:
                task = wb.new({"instruction": "附件里的「Ticket」一致吗？", "expected": 3})["batch_id"]
                for item in items[:2]:
                    wb.upload(task, item)
            with closing(Workbench(db)) as wb:
                self.assertEqual(wb.upload(task, items[1])["ready"], 2)
                wb.upload(task, items[2])
            with closing(Workbench(db)) as wb:
                state = wb.status(task)
                scope = wb._web_scope(task)
                docs = [(entry["filename"], wb.core.read_bytes(scope, task, entry["event_id"]),
                         entry["sha256"]) for entry in state["files"]]
                claim = proposal("A", 1, 1, 1)
                self.withheld(verify_answer("Ticket", docs[:2], claim, expected=state["expected"]),
                              "incomplete_batch")
                self.withheld(verify_answer("Ticket", docs, claim, expected=state["expected"]),
                              "conflict")
            ask.assert_not_called()
