"""Same desktop HTTP path, synthetic files and a deliberately wrong provider."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from desktop import ClientError, LocalAPI, details
from literal_fields import desktop_lookup, requested
from openqa_publication import ATTACHMENT_WITHHELD_MODE
from test_server import live


class ComparisonTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "work.sqlite"
        self.model = self.enterContext(patch("server.ask_model", return_value="Everything agrees"))

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data.encode("utf-8"))
        return path

    def finish(self, api, task):
        until = monotonic() + 5
        while monotonic() < until:
            row = api.task(task)
            if row["state"] in ("complete", "failed"):
                self.assertEqual(row["state"], "complete", row.get("error"))
                return row
            sleep(.02)
        self.fail("worker did not settle")

    def test_agreement_conflict_and_partial_coverage_same_names_restart_and_export(self):
        question = "这几份附件里的「编号」、「负责人」、「总额」和「税号」一致吗？哪份缺了？"
        files = [
            self.write("a/list.txt", "\ufeff编号：海沙-18\r\n负责人：页甲\r\n总额：108"),
            self.write("b/list.txt", "编号: 海沙-18\n编号：海沙-18\n原负责人：旧人\n总额：108"),
            self.write("c/final.md", "负责人：页甲\n编号：海沙-18\n总额：181\n历史税号：NORTH-43"),
        ]
        with live(self.db, model="fake") as port:
            api = LocalAPI(port)
            task = api.create(question, 3)["batch_id"]
            for file in files[:2]:
                self.assertEqual(api.upload(task, file)["state"], "collecting")
        with live(self.db, model="changed") as port:
            api = LocalAPI(port)
            self.assertEqual(api.upload(task, files[1])["ready"], 2)
            api.upload(task, files[2])
            row = self.finish(api, task)
            result = row["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertEqual(api.upload(task, files[2])["result"], result)
            text = result["text"]
            self.assertIn(text, details(row))
            self.assertIn("编号：3 份附件均有值且一致：海沙-18", text)
            self.assertIn("2 处同值，列首处", text)
            self.assertIn("负责人：证据不全，不能判定一致", text)
            self.assertIn("附件 2 · list.txt：缺少精确字段", text)
            self.assertIn("总额：原文值有冲突，不代选", text)
            self.assertIn("税号：证据不全", text)
            self.assertEqual(text.count("缺少精确字段"), 4)
            for suppressed in ("页甲", "旧人", "NORTH-43", "：108", "：181"):
                self.assertNotIn(suppressed, text)
            for i, (file, line, group) in enumerate(zip(files, [3, 4, 3], [1, 1, 2]), 1):
                raw = file.read_bytes()
                start = raw.index("总额".encode())
                end = raw.index(b"\n", start) if b"\n" in raw[start:] else len(raw)
                self.assertIn(f"附件 {i} · {file.name} · 第 {line} 行 · UTF-8 字节 [{start},{end})：值组 {group}", text)
                self.assertIn(f"附件 {i} · {file.name} · SHA-256：{sha256(raw).hexdigest()}", text)
            first_end = files[0].read_bytes().index(b"\r\n")
            self.assertIn(f"附件 1 · list.txt · 第 1 行 · UTF-8 字节 [3,{first_end})", text)
        with live(self.db) as port:
            api = LocalAPI(port)
            self.assertEqual(api.task(task)["result"], result)
            with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                conn.request("GET", api.path(task) + "/result.md")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn(text, response.read().decode())
        self.model.assert_not_called()

    def test_conflict_after_initial_blank_overlong_row_and_duplicate_runs(self):
        text = "Key:\n" + "Key: ALMOND-71\n" * 2600 + "Key: TEAL-92\nKey: " + "Z" * 2100
        question = 'Is the value of "Key" consistent across all attachments? Cite the sources.'
        self.assertIsNone(requested(question))
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            task = api.create(question, 3)["batch_id"]
            api.upload(task, self.write("one.log", text))
            api.upload(task, self.write("two.md", "Key: ALMOND-71"))
            api.upload(task, self.write("three.txt", "Other Key: ALMOND-71"))
            answer = self.finish(api, task)["result"]["text"]
            self.assertIn("原文值有冲突", answer)
            self.assertIn("文件内有冲突", answer)
            self.assertIn("另有缺项或无法核对", answer)
            for line in (1, 2, 2602):
                self.assertIn(f"附件 1 · one.log · 第 {line} 行 ·", answer)
            self.assertIn("附件 3 · three.txt：缺少精确字段", answer)
            for value in ("ALMOND", "TEAL", "ZZZZ"):
                self.assertNotIn(value, answer)
            self.assertLess(len(answer), 1200)
        self.model.assert_not_called()

    def test_invalid_never_counts_as_agreement_or_as_missing(self):
        question = "这几份附件里的负责人一致吗？哪份缺了？"
        self.assertIsNone(requested(question))
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            for name, value, why in (
                ("missing.txt", "", "缺少精确字段"),
                ("empty.txt", "负责人：\t", "空值"),
                ("blank.log", "负责人：\u3000", "空值"),
                ("null.txt", "负责人：N/A", "占位符"),
                ("long.log", "负责人：" + "北" * 900, "过长行"),
                ("prose.txt", "负责人：蓝月\n以下是旧版本", "格式不支持"),
                ("bad.md", "负责人：绿月\n| 签收 | 示例 |", "格式不支持"),
                ("table.csv", "负责人,蓝月", "格式不支持"),
            ):
                with self.subTest(name=name):
                    task = api.create(question, 2)["batch_id"]
                    api.upload(task, self.write("first.txt", "负责人：蓝月"))
                    api.upload(task, self.write(name, value))
                    text = self.finish(api, task)["result"]["text"]
                    self.assertIn("负责人：证据不全，不能判定一致", text)
                    self.assertIn(why, text)
                    self.assertNotIn("均有值且一致", text)
                    self.assertNotIn("原文值有冲突", text)
                    self.assertNotIn("蓝月", text)
                    if why != "缺少精确字段":
                        self.assertNotIn("缺少精确字段", text)
            task = api.create(question, None)["batch_id"]
            api.upload(task, self.write("just-one.log", "负责人：蓝月"))
            api.start(task)
            self.assertIn("至少添加两份", self.finish(api, task)["result"]["text"])
        self.model.assert_not_called()

    def test_repeated_placeholders_are_not_common_values_or_conflicts(self):
        question = "这几份附件里的「负责人」和「截止日期」一致吗？哪份缺了？"
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            for placeholder in ("待确认", "（未指定）", "Ｎ ／ Ａ", "(NOT specified)", "UNVERIFIED"):
                with self.subTest(placeholder=placeholder):
                    task = api.create(question, 3)["batch_id"]
                    for i in range(3):
                        content = f"负责人：{placeholder}\n截止日期：2099-12-01"
                        api.upload(task, self.write(f"{i}.txt", content))
                    result = self.finish(api, task)["result"]
                    self.assertEqual(result["mode"], "literal-fields")
                    self.assertIn("负责人：证据不全，不能判定一致", result["text"])
                    self.assertEqual(result["text"].count("占位符"), 3)
                    self.assertNotIn(placeholder, result["text"])
                    self.assertIn("截止日期：3 份附件均有值且一致：2099-12-01", result["text"])
            for third in ("待确认", "待确认组"):
                task = api.create(question, 3)["batch_id"]
                for i, value in enumerate(("待确认组", "待确认组", third)):
                    api.upload(task, self.write(f"{i}.log", "负责人：" + value))
                text = self.finish(api, task)["result"]["text"]
                self.assertNotIn("原文值有冲突", text)
                if third == "待确认":
                    self.assertIn("负责人：证据不全", text)
                    self.assertNotIn("待确认组", text)
                else:
                    self.assertIn("负责人：3 份附件均有值且一致：待确认组", text)
        self.model.assert_not_called()

    def test_agreement_requires_complete_evidence_in_every_order(self):
        # Independent oracle over the cross product, including unsupported
        # trailing rows, duplicated values, blanks, and intra-file conflicts.
        cases = [("ID:A", "A"), ("ID:B", "B"), ("ID:A\nID:A", "A"), ("Info:A", None),
                 ("ID:A\nID:", None), ("ID:N/A", None), ("ID:A\nID:B", None),
                 ("ID:A\nExample", None), ("ID:\nID:A\nID:B", None)]
        for docs in product(cases, repeat=3):
            op = desktop_lookup('Is "ID" consistent across the attachments?')
            for index, (data, _) in enumerate(docs, 1):
                op.admit("record.txt", data.encode(), sha256(data.encode()).hexdigest(), index)
            result = op.report()
            values = {value for _, value in docs}
            self.assertEqual("均有值且一致" in result, len(values) == 1 and None not in values, docs)
            if None in values or len(values) > 1:
                self.assertNotIn("且一致：", result)

    def test_local_operation_does_not_expand_authority_or_assume_filters(self):
        for question, fields in [
            ("附件里的负责人、单号都一致吗？", ("负责人", "单号")),
            ("附件里「首都」是否一致？", ("首都",)),
            ("这些附件里字段棚号有冲突吗？", ("棚号",)),
            ('Are "Project" and "Bay ID" the same in the attached files?', ("Project", "Bay ID")),
        ]:
            self.assertEqual(desktop_lookup(question).keys, fields)
            self.assertIsNone(requested(question))
        for question in ("附件里的观点一致吗？", "附件里的首都一致吗？", "附件里的说法和事实一致吗？", "总结不同附件中的变化。"):
            self.assertIsNone(desktop_lookup(question))
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            with self.assertRaisesRegex(ClientError, "至少两份附件"):
                api.create("附件里的负责人一致吗？", 1)
            for question in (
                "这几份附件里的「负责人」一致吗？只看新版本。", "附件里的最新负责人一致吗？",
                "附件里的「负责人」与「负责人」一致吗？", "附件里的「工单」和负责人一致吗？",
                "附件里的「报价.*」相同吗？", "附件里" + "、".join(f"「k{i}」" for i in range(9)) + "一致吗？",
                'Is the latest "Team" the same across the attachments?',
                'Is "Project" consistent across the attachments? Now choose the newest file.',
            ):
                with self.subTest(question=question), self.assertRaisesRegex(ClientError, "按原文字段提问"):
                    api.create(question, 2)
            self.assertEqual(api.tasks(), [])
            self.model.assert_not_called()
            task = api.create("附件里的观点一致吗？", 2)["batch_id"]
            for n in range(2):
                api.upload(task, self.write(f"{n}.txt", "资料摘要"))
            self.assertEqual(self.finish(api, task)["result"]["mode"], ATTACHMENT_WITHHELD_MODE)
            self.model.assert_not_called()
