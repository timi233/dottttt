import csv
import hashlib
import io
import json
import unittest

from structured_attachment_replay import ADMITTED_FIXTURE, MAX_FILE_BYTES, extract, replay


class ExactAttachmentReplayTests(unittest.TestCase):
    def assert_refused(self, sources, selector, reason):
        self.assertEqual(extract(sources, selector), {"status": "refused", "reason": reason})

    def test_actual_bilingual_fixture_extraction_and_refusals(self):
        evidence = replay()
        self.assertEqual(evidence["exact_csv"]["value"], "19")
        self.assertEqual(evidence["exact_json"]["value_type"], "number")
        self.assertEqual(evidence["exact_json"]["value"], "19.00")
        self.assertEqual(evidence["pinned_status"]["value"], "待复核")
        self.assertEqual(evidence["ambiguous_status"]["reason"], "ambiguous_exact_field")
        self.assertEqual(evidence["absent"]["reason"], "exact_field_absent")
        self.assertEqual(evidence["natural_language_only"]["reason"], "explicit_selector_required")

    def test_pinned_csv_positional_reference_reopens_exact_cell(self):
        result = extract(ADMITTED_FIXTURE, {"format": "csv", "column": "备料箱数", "row_index": 1})
        ref = result["source"]
        kind, raw = ADMITTED_FIXTURE[ref["file_index"]]
        self.assertEqual(ref["sha256"], hashlib.sha256(raw).hexdigest())
        rows = list(csv.reader(io.StringIO(raw.decode(), newline="")))
        self.assertEqual(kind, "csv")
        self.assertEqual(rows[ref["row_index"] + 1][ref["column_index"]], result["value"])

    def test_json_positional_path_reconstructs_numeric_member(self):
        result = extract(ADMITTED_FIXTURE, {"format": "json", "path": ["备料", 0, "数量"]})
        ref = result["source"]
        kind, raw = ADMITTED_FIXTURE[ref["file_index"]]
        self.assertEqual(ref["sha256"], hashlib.sha256(raw).hexdigest())
        obj = json.loads(raw, parse_float=str)
        self.assertEqual(kind, "json")
        self.assertEqual(ref["path"], [{"member_index": 2}, {"item_index": 0}, {"member_index": 1}])
        for step in ref["path"]:
            if "member_index" in step:
                obj = list(obj.values())[step["member_index"]]
            else:
                obj = obj[step["item_index"]]
        self.assertEqual(obj, result["value"])

    def test_equal_and_conflicting_values_across_files_are_both_ambiguous(self):
        wanted = {"format": "json", "path": ["State"]}
        for v in (b'{"State":"READY"}', b'{"State":"HOLD"}'):
            sources = [("json", b'{"State":"READY"}'), ("json", v)]
            self.assert_refused(sources, wanted, "ambiguous_exact_field")
        for v in (b'Count\n19\n', b'Count\n21\n'):
            sources = [("csv", b"Count\n19\n"), ("csv", v)]
            selector = {"format": "csv", "column": "Count", "row_index": 0}
            self.assert_refused(sources, selector, "ambiguous_exact_field")
        mixed = [("json", b'{"State":"READY"}'), ("json", b'{"State":["READY"]}')]
        self.assert_refused(mixed, wanted, "ambiguous_exact_field")

    def test_multiple_rows_with_same_or_different_value_still_ambiguous(self):
        for raw in (b"Count\n19\n19\n", b"Count\n19\n21\n"):
            self.assert_refused([("csv", raw)], {"format": "csv", "column": "Count"},
                                "ambiguous_exact_field")

    def test_duplicate_headers_and_json_members_rejected_even_equal(self):
        for raw in (b"Count,Count\n19,19\n", b"Count,Count\n19,21\n"):
            self.assert_refused([("csv", raw)], {"format": "csv", "column": "Count", "row_index": 0},
                                "malformed_selected_source")
        for raw in (b'{"Scope":{"Count":19,"Count":19}}', b'{"Scope":{"Count":19,"Count":21}}',
                    b'{"Count":19,"other":{"dup":0,"dup":0}}'):
            self.assert_refused([("json", raw)], {"format": "json", "path": ["Count"]},
                                "malformed_selected_source")

    def test_no_case_fold_synonym_normalization_or_implicit_language(self):
        requests = (
            {"format": "csv", "column": "state", "row_index": 1},
            {"format": "csv", "column": "备用数量", "row_index": 1},
            {"format": "json", "path": ["批准", "reviewer"], "file_index": 1},
            {"format": "json", "path": ["备料", "0", "数量"]},
            {"format": "csv", "column": "备料箱数", "row_index": 2},
            {"format": "json", "path": ["批准", "Reviewer"], "file_index": 1, "row_index": 0},
        )
        for selector in requests[:-1]:
            with self.subTest(selector=selector):
                self.assert_refused(ADMITTED_FIXTURE, selector, "exact_field_absent")
        self.assert_refused(ADMITTED_FIXTURE, requests[-1], "explicit_selector_required")
        self.assert_refused(ADMITTED_FIXTURE, "Is it okay to open the hall?", "explicit_selector_required")
        self.assert_refused([("json", '{"café":"where"}'.encode())],
                            {"format": "json", "path": ["café"]}, "exact_field_absent")

    def test_explicit_wrong_file_index_never_falls_back(self):
        for index in (0, 9999):
            self.assert_refused(ADMITTED_FIXTURE, {"format": "json", "path": ["批准", "状态"], "file_index": index},
                                "source_not_admitted_for_selector")
        self.assert_refused(ADMITTED_FIXTURE, {"format": "json", "path": ["备料", 0, "数量"], "file_index": 2},
                            "exact_field_absent")
        self.assert_refused(ADMITTED_FIXTURE, {"format": "json", "path": ["批准"], "file_index": True},
                            "explicit_selector_required")
        self.assert_refused(ADMITTED_FIXTURE, {"format": "csv", "column": "State", "row_index": -1},
                            "explicit_selector_required")
        self.assert_refused(ADMITTED_FIXTURE, {"format": "json", "path": ["备料", False, "数量"]},
                            "explicit_selector_required")

    def test_malformed_file_in_selected_scope_is_never_silently_ignored(self):
        scope = [("json", b'{"State":"READY"}'), ("json", b'{"State":"no closing quote}')]
        self.assert_refused(scope, {"format": "json", "path": ["State"]}, "malformed_selected_source")
        pinned = extract(scope, {"format": "json", "path": ["State"], "file_index": 0})
        self.assertEqual(pinned["value"], "READY")
        for raw in (b"Name,Count\nChair\n", b'Name,Count\n"Chair,19\n', b"Name,Count\nChair,19,1\n", b"\xff"):
            self.assert_refused([("csv", raw)], {"format": "csv", "column": "Count", "row_index": 0},
                                "malformed_selected_source")
        for constant in (b"NaN", b"Infinity", b"-Infinity"):
            self.assert_refused([("json", b'{"x":'+constant+b"}")], {"format": "json", "path": ["x"]},
                                "malformed_selected_source")

    def test_csv_quoted_delimiter_and_multiline_cell_are_one_record(self):
        raw = b'Part,Note\r\n"mic,stand","line A\r\nline B"\r\nsecond,value\r\n'
        one = extract([("csv", raw)], {"format": "csv", "column": "Note", "row_index": 0})
        self.assertEqual(one["value"], "line A\r\nline B")
        two = extract([("csv", raw)], {"format": "csv", "column": "Part", "row_index": 1})
        self.assertEqual(two["value"], "second")
        self.assertEqual(two["source"]["row_index"], 1)

    def test_null_boolean_empty_and_exact_number_are_not_coerced(self):
        raw = b'{"empty":"","missing":null,"approved":false,"num":-1.000e+10,"obj":{"n":2}}'
        for key, expected_type, value in (
            ("empty", "string", ""), ("missing", "null", None), ("approved", "boolean", False),
            ("num", "number", "-1.000e+10"),
        ):
            result = extract([("json", raw)], {"format": "json", "path": [key]})
            self.assertEqual((result["value_type"], result["value"]), (expected_type, value))
        self.assert_refused([("json", raw)], {"format": "json", "path": ["obj"]},
                            "value_not_supported_scalar")

    def test_return_only_selected_value_and_coordinates_not_raw_input(self):
        raw = b'{"requested":"safe example","other":"unrelated private information"}'
        result = extract([("json", raw)], {"format": "json", "path": ["requested"]})
        encoded = json.dumps(result)
        self.assertNotIn("unrelated private information", encoded)
        self.assertNotIn("other", encoded)
        with self.assertRaises(ValueError):
            extract([("csv", b"x" * (MAX_FILE_BYTES + 1))], {"format": "csv", "column": "x"})


if __name__ == "__main__":
    unittest.main()
