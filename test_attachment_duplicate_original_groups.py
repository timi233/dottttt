"""Owner can locate every repeated original without guessing from its name or value."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_attachment_typed_field import book, cols, txt, word
from test_task_alerts import running_service
import test_word_table_source_preview as fixtures


class DuplicateOriginalGroups(TestCase):
    start = fixtures.WordTableSourcePreview.start
    call = fixtures.WordTableSourcePreview.call
    field = "设备数量"

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory()))/"evidence.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        self.addCleanup(self.model.assert_not_called)
        a = txt("设备数量：859 台", name="清单.txt")
        b = word("交付区：东仓", "设备数量：704 台", name="清单.docx")
        c = book(cols(19, self.field, "913 台"))
        # Two byte-identity groups; slot 6 is same basename AND same field value
        # as slot 1 but a different original. Slot 7 is a third name for slot 1.
        self.rows = (a,b,c,("备份.txt",*a[1:]),("另一原名.docx",*b[1:]),
                     txt("备注：西仓\n设备数量：859 台",name=a[0]),("第三份.txt",*a[1:]))

    def check_refusal(self, prompt, refusal):
        with running_service(self.db) as port:
            task, _, result = self.start(port, self.rows, prompt=prompt)
            self.assertEqual(result["mode"], "literal-fields")
            self.assertEqual(result["files"], [{"filename":n,"sha256":h} for n,_,h in self.rows])
            body = result["text"]
            self.assertIn(refusal,body)
            labels = [line for line in body.splitlines() if line.startswith("重复原件：")]
            self.assertEqual(labels,[
                "重复原件：附件 1、附件 4、附件 7（SHA-256："+self.rows[0][2]+"）。",
                "重复原件：附件 2、附件 5（SHA-256："+self.rows[1][2]+"）。",
            ])
            for partial in ("859 台","704 台","913 台","最低原文数值","每份计一次"):
                self.assertNotIn(partial, body)
            status,md = self.call(port,task+"/result.md")
            self.assertEqual(status,200)
            self.assertIn(body.encode(),md)
        with running_service(self.db) as port:
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.assertEqual(self.call(port,task+"/result.md"),(200,md))
            self.assertEqual(self.call(port,task+"/sources/2/cell",{"sheet":"项目","cell":"B19"})[0],409)

    def test_count_locates_two_groups_without_a_subtotal(self):
        self.check_refusal("这七份附件的设备数量合计是多少？","未合计")

    def test_sort_locates_two_groups_without_a_ranking(self):
        self.check_refusal("请把这七份附件按「设备数量」升序排序。","未比较数值")

    def test_original_value_listing_locates_groups_without_values(self):
        self.check_refusal("逐份列出这七份附件中「设备数量」的原文值。","完整字段 0/1")

    def test_same_names_and_values_still_have_independent_exact_sources(self):
        a,b,c,_,_,d,_ = self.rows
        with running_service(self.db) as port:
            task,_,result = self.start(port,(a,b,c,d),prompt="这四份附件的设备数量合计是多少？")
            body = result["text"]
            self.assertIn("「设备数量」合计：3,335 台",body)
            for ref in ('附件 1 · "清单.txt" · 第 1 行','正文第 2 段','字段 A19 / 值 B19',
                        '附件 4 · "清单.txt" · 第 2 行'):
                self.assertIn(ref,body)
            self.assertNotIn("重复原件",body)
            self.assertEqual(self.call(port,task+"/sources/2/cell",{"sheet":"项目","cell":"B19"})[0],200)
