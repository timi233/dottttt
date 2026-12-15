"""Real local Workbench entry, disposable synthetic files and no inference."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from desktop import ClientError, LocalAPI, details
from literal_fields import requested
from openqa_publication import ATTACHMENT_WITHHELD_MODE
from test_server import live


class MentionTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "work.sqlite"
        self.provider = self.enterContext(patch("server.ask_model", return_value="unguarded answer"))

    def file(self, name, data):
        source = self.root / name
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(data.encode())
        return source

    def finish(self, api, task):
        until = monotonic() + 5
        while monotonic() < until:
            row = api.task(task)
            if row["state"] in ("complete", "failed"):
                self.assertEqual(row["state"], "complete", row.get("error"))
                return row
            sleep(.02)
        self.fail("worker did not settle")

    def test_three_prose_files_late_and_negated_mentions_restart_and_export(self):
        question = "哪些附件提到了「延期」？请给出原文。"
        self.assertIsNone(requested(question))  # no change to mobile grants
        first = "不是延期，而是按期交付。"
        last = "另一条记录：建议延期。"
        files = [
            self.file("a/记录.txt", "\ufeff前言\r\n" + first + "\r\n尾注"),
            self.file("b/记录.txt", "内部备注\r" * 4000 + last),
            self.file("延期.md", "标题只在文件名中出现，正文写的是推迟。"),
        ]
        with live(self.db, model="available") as port:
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
            self.assertEqual(result["mode"], "offline")
            self.assertEqual(api.upload(task, files[2])["result"], result)
            body = result["text"]
            self.assertIn(body, details(row))
            self.assertIn("附件 3 · 延期.md：未找到原文片段", body)
            for i, (file, quote, n) in enumerate(zip(files, [first, last], [2, 4001]), 1):
                raw = file.read_bytes()
                left = raw.index(quote.encode())
                self.assertIn(f"附件 {i} · 记录.txt：命中 1 行", body)
                self.assertIn(f"第 {n} 行 · UTF-8 字节 [{left},{left + len(quote.encode())})\n原文：{quote}", body)
                self.assertIn("SHA-256：" + sha256(raw).hexdigest(), body)
            for other in ("前言", "尾注", "内部备注", "推迟"):
                self.assertNotIn(other, body)
        with live(self.db) as port:
            api = LocalAPI(port)
            self.assertEqual(api.task(task)["result"], result)
            with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                conn.request("GET", api.path(task) + "/result.md")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn(body, response.read().decode())
        self.provider.assert_not_called()

    def test_literal_terms_long_lines_and_controls(self):
        query = 'Which attachments mention "shipping delay"? Quote the original lines.'
        phrase = "shipping delay"
        long_line = "场" * 2000 + phrase + "序" * 3000
        files = [
            self.file("one.json", long_line),
            self.file("two.csv", "shipping\ndelay\nShipping delay\nshipping delay,shipping delay\n" +
                      "shipping delay\n" * 1000 + "no shipping delay after all"),
            self.file("three.tsv", "shipping delay\tprivate\nunsafe\u202e"),
        ]
        with live(self.db, model="available") as port:
            api = LocalAPI(port)
            task = api.create(query, None)["batch_id"]
            for file in files:
                api.upload(task, file)
            api.start(task)
            body = self.finish(api, task)["result"]["text"]
            self.assertIn("附件 1 · one.json：命中 1 行", body)
            self.assertIn("附件 2 · two.csv：命中 1002 行", body)
            self.assertIn("第 4 行", body)
            self.assertIn("第 1005 行", body)
            self.assertIn("no shipping delay after all", body)
            self.assertIn("附件 3 · three.tsv：无法核对", body)
            self.assertNotIn("private", body)
            self.assertNotIn("Shipping delay", body)
            self.assertLess(len(body), 1700)
            offsets = body.partition("UTF-8 字节 [")[2].partition(")")[0]
            left, right = map(int, offsets.split(","))
            excerpt = body.partition("原文节选：")[2].splitlines()[0]
            self.assertIn(phrase, excerpt)
            self.assertEqual(files[0].read_bytes()[left:right].decode(), excerpt)
        self.provider.assert_not_called()

    def test_recognized_filters_mixed_requests_and_bad_quotes_never_go_to_model(self):
        with live(self.db, model="available") as port:
            api = LocalAPI(port)
            for query in ("哪些附件提到了「延期」和「验收」？", "哪些附件提到延期或验收？",
                          "哪些文件提到了延期及退款？", "哪些附件提到了延期与退款？",
                          "哪些附件包含延期吗？", "哪份文件里提到验收呢？", "哪些附件提及整改么？",
                          "哪些附件提到了「退款」？只看最新版本。", "哪份附件提到了「退款”？",
                          "哪份附件里提到「延期\n之后」？", "哪份附件里提到「验收\u2066」？",
                          'Which files mention "cutoff"? Only consider the latest.',
                          'Which attachments contain "time" and "date"?', 'Which file contains ""?'):
                with self.subTest(query=query), self.assertRaisesRegex(ClientError, "原文片段"):
                    api.create(query, 3)
            self.assertEqual(api.tasks(), [])
            self.provider.assert_not_called()

    def test_literal_not_regex_or_semantic_summary_no_change_to_plain_text(self):
        with live(self.db, model="available") as port:
            api = LocalAPI(port)
            file = self.file("memo.log", "first A*B\nother AAAAB\n延期未定")
            for query, yes, no in (("哪份附件里提到延期？", "延期未定", "first"),
                                   ("哪些附件有提到延期？", "延期未定", "first"),
                                   ('Which file contains "A*B"?', "first A*B", "other AAAAB"),
                                   ("哪份文件中提及「签字」？", "未找到原文片段", "延期未定")):
                self.assertIsNone(requested(query))
                task = api.create(query, 1)["batch_id"]
                api.upload(task, file)
                text = self.finish(api, task)["result"]["text"]
                self.assertIn(yes, text)
                self.assertNotIn(no, text)
            self.provider.assert_not_called()
            summary = api.create("总结一下附件里关于延期的原因。", 1)["batch_id"]
            api.upload(summary, file)
            plain = api.create("哪些附件提到了延期？", 0)["batch_id"]
            self.assertEqual(self.finish(api, summary)["result"]["mode"], ATTACHMENT_WITHHELD_MODE)
            self.assertEqual(self.finish(api, plain)["result"]["mode"], "local-model")
            self.provider.assert_called_once()
