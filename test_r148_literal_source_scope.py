"""Fresh R148 pure offline evidence: three originals, two fields, distinct source types."""
import unittest

from attachment_numeric_comparison import NumericComparison
from attachment_typed_field import MixedFieldValues, check_mixed_field_values, check_mixed_numeric
from test_attachment_typed_field import HEAD, book, cols, src, txt, typed_row, word


def originals(*, fullwidth=True, duplicate=False):
    terms = "-1.993％" if fullwidth else "-1.993%"
    secondary = HEAD + cols(12, "差率" if duplicate else "旧差率", "-3.333％")
    t = txt("\ufeff旧差率：-9.950％\r\n差率：-1.015％\r\n调整额：+8.5250\r\n", "合成·青册.txt")
    w = word("调整额：-11.005", "差率：-2.150％", "旧差率：-99.40％", name="合成·石册.docx")
    b = book(cols(13, "差率", terms), typed_row(17, "调整额", "n", "7.0800"), secondary=secondary)
    return (t, w, src("合成·橙册.xlsx", b[1]))


def run_check(operation, ask, items):
    request = operation.parse(ask)
    assert request is not None
    pins = tuple((filename, digest) for filename, _, digest in items)
    func = check_mixed_numeric if operation is NumericComparison else check_mixed_field_values
    return func(request, items, sealed_manifest=pins)


RANK = "哪份附件的「差率」最低？"
FIELDS = "逐份列出这三份附件中字段「差率」和「调整额」的原文值"


class DistinctEvidence(unittest.TestCase):
    def test_fullwidth_percent_negative_rank_tracks_each_exact_source(self):
        c = run_check(NumericComparison, RANK, originals())
        self.assertEqual(c.kind, "numeric-compare")
        self.assertEqual(c.owner_text.splitlines()[0], '「差率」最低原文数值：附件 2 · "合成·石册.docx"。')
        self.assertEqual(c.owner_text.splitlines()[2:-1], [
            '附件 2 · "合成·石册.docx" · 正文第 2 段：「差率」 = "-2.150％"',
            '附件 3 · "合成·橙册.xlsx" · 工作表 "项目"，字段 A13 / 值 B13：「差率」 = "-1.993％"',
            '附件 1 · "合成·青册.txt" · 第 2 行：「差率」 = "-1.015％"',
        ])
        self.assertEqual(c.xlsx_cells, ((3, "项目", "B13", "-1.993％"),))

    def test_distinct_unformatted_decimal_field_is_not_crosswired(self):
        c = run_check(NumericComparison, "哪份附件的「调整额」最高？", originals())
        self.assertEqual(c.owner_text.splitlines()[0], '「调整额」最高原文数值：附件 1 · "合成·青册.txt"。')
        self.assertEqual(c.owner_text.splitlines()[2:-1], [
            '附件 1 · "合成·青册.txt" · 第 3 行：「调整额」 = "+8.5250"',
            '附件 3 · "合成·橙册.xlsx" · 工作表 "项目"，字段 A17 / 值 B17：「调整额」 = "7.0800"',
            '附件 2 · "合成·石册.docx" · 正文第 1 段：「调整额」 = "-11.005"',
        ])
        self.assertEqual(c.xlsx_cells, ((3, "项目", "B17", "7.0800"),))

    def test_six_per_field_originals_and_literal_types(self):
        c = run_check(MixedFieldValues, FIELDS, originals())
        self.assertEqual(c.kind, "field-values")
        self.assertIn("完整字段 2/2", c.owner_text)
        rows = [line for line in c.owner_text.splitlines() if line.startswith("附件 ")]
        self.assertEqual(rows, [
            '附件 1 · "合成·青册.txt" · 第 2 行："-1.015％"〔原文类型：文本〕',
            '附件 2 · "合成·石册.docx" · 正文第 2 段："-2.150％"〔原文类型：文本〕',
            '附件 3 · "合成·橙册.xlsx" · 工作表 "项目"，字段 A13 / 值 B13："-1.993％"〔原文类型：文本〕',
            '附件 1 · "合成·青册.txt" · 第 3 行："+8.5250"〔原文类型：文本〕',
            '附件 2 · "合成·石册.docx" · 正文第 1 段："-11.005"〔原文类型：文本〕',
            '附件 3 · "合成·橙册.xlsx" · 工作表 "项目"，字段 A17 / 值 B17："7.0800"〔原文类型：数值（未格式化）〕',
        ])
        self.assertEqual(c.field_cells, (("差率", 3, "项目", "B13", "text", "-1.993％"),
                                       ("调整额", 3, "项目", "B17", "number", "7.0800")))

    def assert_no_rank(self, c, reason):
        self.assertTrue(c.owner_text.startswith("未比较数值："))
        self.assertIn(reason, c.owner_text)
        self.assertNotIn(' = "', c.owner_text)
        self.assertFalse(c.xlsx_cells or c.word_rows or c.field_cells or c.field_word_rows)
        for v in ("-1.015", "-2.150", "-1.993", "-3.333", "+8.5250", "7.0800"):
            self.assertNotIn(v, c.owner_text)

    def test_percent_glyph_mismatch_withholds_every_value_and_rank(self):
        self.assert_no_rank(run_check(NumericComparison, RANK, originals(fullwidth=False)), "单位不一致")

    def test_second_sheet_label_collision_withholds_entire_rank(self):
        c = run_check(NumericComparison, RANK, originals(duplicate=True))
        self.assert_no_rank(c, "出现 2 次")
        self.assertIn('工作表 "项目"', c.owner_text)
        self.assertIn('工作表 "记录"', c.owner_text)

    def test_partial_original_value_listing_labels_contaminated_field(self):
        c = run_check(MixedFieldValues, FIELDS, originals(duplicate=True))
        self.assertIn("部分核对（未完成全部字段请求） · 完整字段 1/2", c.owner_text)
        rate, amount = c.owner_text.split("字段 2 · 「调整额」")
        for x in ("-1.015", "-2.150", "-1.993", "-3.333"):
            self.assertNotIn(x, c.owner_text)
        self.assertIn("本字段证据不全，不显示值", rate)
        self.assertIn('"7.0800"〔原文类型：数值（未格式化）〕', amount)
        self.assertEqual(c.field_cells, (("调整额", 3, "项目", "B17", "number", "7.0800"),))
