"""Count matching uploaded originals, not matching lines or real-world events."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection

from desktop import ClientError, LocalAPI
from literal_fields import requested
from test_server import live
import test_attachment_mentions as fixtures
from unittest import TestCase


class MentionFileCount(TestCase):
    setUp = fixtures.MentionTests.setUp
    file = fixtures.MentionTests.file
    finish = fixtures.MentionTests.finish

    def test_literal_file_count_and_uncertainty_survive_reopen(self):
        question = "有多少份附件提到了「延期」？请给出原文。"
        bodies = ["\ufeff备忘\r\n延期、延期\r\n再次延期", "并未延期。", "只写了推迟。"]
        files = [self.file(f"{n}/延期.txt", body) for n, body in enumerate(bodies)]
        unreadable = self.file("无法核实.txt", "延期\n记录\u2066")
        saved = []
        self.assertIsNone(requested(question))
        with live(self.db, model="available") as port:
            api = LocalAPI(port)
            for batch, unknown in ((files, False), ([files[0], unreadable, files[2]], True)):
                key = api.create(question, 3)["batch_id"]
                for f in batch:
                    api.upload(key, f)
                result = self.finish(api, key)["result"]
                body = result["text"]
                self.assertIn("份原文含「延期」", body)
                if unknown:
                    self.assertIn("至少 1 份原文含「延期」", body)
                    self.assertIn("整批确数未知", body)
                    self.assertNotIn("记录\u2066", body)
                else:
                    self.assertIn("3 份附件中，2 份原文含「延期」", body)
                    self.assertIn("附件 2 · 延期.txt：命中 1 行", body)
                    self.assertIn("原文：并未延期。", body)
                self.assertIn("附件 1 · 延期.txt：命中 2 行", body)
                self.assertIn("附件 3 · 延期.txt：未找到原文片段", body)
                self.assertEqual(result["files"], [{"filename": f.name, "sha256": sha256(f.read_bytes()).hexdigest()} for f in batch])
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    conn.request("GET", api.path(key) + "/result.md")
                    resp = conn.getresponse(); self.assertEqual(resp.status, 200); md = resp.read()
                self.assertIn(body.encode(), md)
                saved.append((key, result, md))
            for bad in (question + "只看最新版", "有几份文件提到了「延期」和「到期」？"):
                with self.assertRaisesRegex(ClientError, "原文片段"):
                    api.create(bad, 3)
        with live(self.db) as port:
            for key, result, md in saved:
                api = LocalAPI(port)
                self.assertEqual(api.task(key)["result"], result)
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    conn.request("GET", api.path(key) + "/result.md")
                    resp = conn.getresponse(); self.assertEqual(resp.status, 200); self.assertEqual(resp.read(), md)
        self.provider.assert_not_called()
