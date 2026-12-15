"""Local user-entry tests. Synthetic original files, no device or model."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from desktop import ClientError, LocalAPI, details
from literal_fields import desktop_question, requested
from openqa_publication import ATTACHMENT_WITHHELD_MODE
from test_server import live


class AttachmentQuestions(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "fixture.sqlite"
        self.model = self.enterContext(patch("server.ask_model", return_value="ordinary model path"))

    def file(self, name, text):
        path = self.root / name
        path.write_bytes(text.encode())
        return path

    def terminal(self, api, task):
        until = monotonic() + 5
        while monotonic() < until:
            state = api.task(task)
            if state["state"] in {"complete", "failed"}:
                self.assertEqual(state["state"], "complete", state.get("error"))
                return state
            sleep(.02)
        self.fail("worker did not settle")

    def test_questions_do_not_change_mobile_literal_command_or_guess_unquoted_conjunctions(self):
        examples = [
            ("请问，这些附件里的字段联系人、棚号分别是什么？请注明来源。", ["联系人", "棚号"]),
            ("附件中字段负责人是谁？", ["负责人"]),
            ("附件里的「当前负责人」是谁？请注明出处。", ["当前负责人"]),
            ('What is the value of "Current Lead" in the attachments?', ["Current Lead"]),
            ("附件里的采样站、风速分别是多少？请注明出处", ["采样站", "风速"]),
            ("附件里的“工单编号”与「和解日期」分别在哪一行？", ["工单编号", "和解日期"]),
            ('What are "Bay", "Band ID", and "Hatch No." in the attachments? Cite the sources.',
             ["Bay", "Band ID", "Hatch No."]),
            ("What is the value of 'AB-04/Ref' in the attached files?", ["AB-04/Ref"]),
        ]
        for question, fields in examples:
            self.assertEqual(desktop_question(question), fields)
            self.assertIsNone(requested(question))
        self.assertIsNone(desktop_question("查原文字段：年月、地点"))
        self.assertIsNone(desktop_question('What is "carbon"?'))
        self.assertIsNone(desktop_question("附件里的字段按字母排序"))
        self.assertIsNone(desktop_question("附件里的工作重点是什么？"))
        self.assertIsNone(desktop_question("附件里的最新工作进展是什么？"))
        self.assertIsNone(desktop_question("What is the latest status across the attachments?"))
        self.assertIsNone(desktop_question("比较附件里的「工单编号」，请从头到尾总结差异。"))

    def test_unsupported_qualifier_duplicate_or_compound_request_stops_before_upload(self):
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            for question in (
                "附件里的「人员」是谁？只看最后一份。", "附件里“员工编号」是多少？",
                "附件里的负责人目前是谁？请注明出处。", "附件里的当前负责人是谁？请给出文件名和行号。",
                "附件里的最新版本负责人是谁？请注明出处。", "附件里的负责人是谁？只看最新版本。",
                "附件中字段当前负责人是谁？", "附件里的人员是谁？只看最后一份附件。请注明出处。",
                "附件里的人员是谁？只看第三份。", "附件里的最新版本中「签发处」在哪里？请给出来源。",
                'What is the latest "Owner" in the attachments? Cite the sources.',
                'What is the most recent value of "Bay" in the attached files?',
                "附件里「工序」和「工序」分别是什么？", "附件中的「票号.*」是什么？",
                "附件中字段负责人和联系人是谁？", "附件里字段产地、日期、分别是什么？",
                "附件里的「单位」是多少？\n请再总结。",
                "附件里的「检\u202e测」是什么？",
                "附件里的" + "、".join(f"「k{i}」" for i in range(9)) + "分别是什么？",
                'What is "Team" in the attachments? Only consider the newer one.',
                'What is "Site" in the second file?',
            ):
                with self.subTest(question=question), self.assertRaisesRegex(ClientError, "暂不支持这种字段问法"):
                    api.create(question, 3)
            self.assertEqual(api.tasks(), [])
        self.model.assert_not_called()

    def test_three_originals_one_claim_across_restart_and_replay(self):
        question = "附件里的「签发处」、「运单」、「座号」和「税号」分别是什么？请注明出处。"
        first = self.file("manifest.txt", "运单：TWIN-20\n签发处：北仓\n座号：差异甲\n")
        other = self.file("handoff.log", "运单: TWIN-20\r\n境外税号：忽略邻项\r\n")
        third = self.file("final.md", "\ufeff" + "座号：差异甲\r\n" * 900 + "座号：差异乙")
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)
            task = api.create(question, 3)["batch_id"]
            api.upload(task, first)
            self.assertEqual(api.upload(task, other)["ready"], 2)
        with live(self.db, model="changed") as port:
            api = LocalAPI(port)
            self.assertEqual(api.upload(task, other)["ready"], 2)
            api.upload(task, third)
            row = self.terminal(api, task)
            result = row["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertEqual(api.upload(task, third)["result"], result)
            text = result["text"]
            self.assertIn(text, details(row))
            original = first.read_bytes()
            start = original.index("签发处".encode())
            end = original.index(b"\n", start)
            self.assertIn(f"签发处：北仓\n来源：附件 1 · manifest.txt · 第 2 行 · UTF-8 字节 [{start},{end})"
                          f"\n原文：签发处：北仓\nSHA-256：{sha256(original).hexdigest()}", text)
            self.assertIn("运单：TWIN-20（共 2 处同值", text)
            self.assertIn("税号：未找到精确匹配", text)
            self.assertIn("座号：有多处匹配（共 902 处），原文值不一致", text)
            self.assertIn("附件 1 · manifest.txt · 第 3 行", text)
            self.assertIn("附件 3 · final.md · 第 901 行", text)
            for withheld in ("差异甲", "差异乙", "忽略邻项"):
                self.assertNotIn(withheld, text)
        with live(self.db) as port:
            api = LocalAPI(port)
            self.assertEqual(api.task(task)["result"], result)
            with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                conn.request("GET", api.path(task) + "/result.md")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn(text, response.read().decode())
        self.model.assert_not_called()

    def test_unsupported_file_is_not_missing_or_partial_and_controls_are_unchanged(self):
        question = 'What are "Dock" and "Time" in the attachments? Cite the sources.'
        first = self.file("record.log", "Dock: LILAC-411\nOld Time: 2011\n")
        with live(self.db, model="synthetic") as port:
            api = LocalAPI(port)

            def run(prompt, *paths):
                task = api.create(prompt, len(paths))["batch_id"]
                for path in paths:
                    api.upload(task, path)
                return self.terminal(api, task)["result"]

            result = run(question, first)
            self.assertIn("Dock：LILAC-411", result["text"])
            self.assertIn("Time：未找到精确匹配", result["text"])
            self.assertNotIn("2011", result["text"])
            for name, content in (("notes.txt", "Example\nDock: CORD-912"),
                                  ("old.log", "> Dock: CORD-912"),
                                  ("more.md", "| Dock | CORD-912 |"),
                                  ("data.csv", "Dock,CORD-912")):
                answer = run(question, first, self.file(name, content))
                self.assertEqual(answer["mode"], "literal-fields")
                self.assertIn("未做字段核对", answer["text"])
                for withheld in ("未找到精确匹配", "LILAC-411", "CORD-912"):
                    self.assertNotIn(withheld, answer["text"])
            self.assertIn("未找到精确匹配", run("附件中字段dock是什么？", first)["text"])
            self.model.assert_not_called()
            self.assertEqual(run("写一份交接摘要", first)["mode"], ATTACHMENT_WITHHELD_MODE)
            self.assertEqual(run(question)["mode"], "local-model")  # explicitly pure text
            self.model.assert_called_once()
