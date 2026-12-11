"""Explicit local lookup through the same HTTP entry as native + Web clients."""
import base64
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from desktop import LocalAPI, details
from literal_fields import FIELD_LABEL, Lookup, requested
from test_server import live


class LiteralLookupTests(unittest.TestCase):
    def test_exact_command_and_fail_closed_scope(self):
        self.assertIsNone(requested("普通任务中提到查原文字段：编号"))
        self.assertEqual(requested("查原文字段:Case ID，温度"), ["Case ID", "温度"])
        for bad in ("查原文字段：", "查原文字段：x、x", "查原文字段：x.*", "查原文字段：x\n求总结",
                    "查原文字段：" + "、".join("x" + str(i) for i in range(9))):
            with self.assertRaises(ValueError):
                requested(bad)
        for name, data in (("ok.json", b'{"owner":"A"}'),
                           ("one.txt", "owner:A\u202eB".encode()), ("one.log", b"owner:A\rnot a new line")):
            lookup = Lookup(["owner"])
            lookup.admit("prior.txt", b"owner:PRIVATE", sha256(b"owner:PRIVATE").hexdigest(), 1)
            lookup.admit(name, data, sha256(data).hexdigest(), 2)
            self.assertIn("未做字段核对", lookup.report())
            self.assertNotIn("PRIVATE", lookup.report())

    def test_repeated_empty_or_long_fields_do_not_default_to_other_values(self):
        def report(data):
            obj = Lookup(["Amount", "amount"])
            obj.admit("same.txt", data, sha256(data).hexdigest(), 1)
            return obj.report()
        self.assertIn("多处匹配", report(b"Amount:\nAmount:50"))
        self.assertIn("amount：未找到", report(b"Amount:1"))
        self.assertIn("不能给出完整引文", report(b"Amount:" + b"X" * 2048))
        self.assertNotIn("XXX", report(b"Amount:" + b"X" * 2048))

    def test_real_task_three_files_restart_and_download_without_provider(self):
        entries = [
            ("交接.txt", b"\xef\xbb\xbf" + "说明：合成\r\n  负责人：林青  \r\n状态：旧记录".encode()),
            ("现场.log", "说明：未核验的记录\n交付号: WK-370\n状态：已归档".encode()),
            ("采购.txt", "说明：第三份文件\n预算：13.00 元\n原值不能推出税率".encode())
        ]
        query = "查原文字段：负责人、交付号、预算、状态、税率"
        with TemporaryDirectory() as temp, patch("server.ask_model", side_effect=AssertionError("unexpected inference")) as provider:
            path = Path(temp) / "synthetic.sqlite"
            with live(path, model="configured-test-provider") as port:
                api = LocalAPI(port)
                task = api.create(query, 3)["batch_id"]
                for i, (name, raw) in enumerate(entries):
                    api.request(api.path(task) + "/files", {"event_id": "example-" + str(i), "filename": name,
                                                           "data": base64.b64encode(raw).decode()})
                    if i < 2:
                        self.assertEqual(api.task(task)["state"], "collecting")
                until = time.monotonic() + 5
                while (row := api.task(task))["state"] not in ("complete", "failed") and time.monotonic() < until:
                    time.sleep(.02)
                self.assertEqual(row["state"], "complete", row.get("error"))
                result = row["result"]
                self.assertEqual(result["mode"], "literal-fields")
                self.assertIn(FIELD_LABEL, details(row))
                self.assertIn("状态：有多处匹配", result["text"])
                self.assertIn("税率：未找到精确匹配", result["text"])
                self.assertNotIn("旧记录", result["text"])
                self.assertNotIn("已归档", result["text"])
                self.assertEqual(len(result["files"]), 3)
                for idx, ((name, raw), line) in enumerate(zip(entries, ["  负责人：林青  ", "交付号: WK-370", "预算：13.00 元"]), 1):
                    start = raw.index(line.encode())
                    end = start + len(line.encode())
                    self.assertEqual(raw[start:end].decode(), line)
                    self.assertIn(f"附件 {idx} · {name} · 第 2 行 · UTF-8 字节 [{start},{end})\n原文：{line}\n", result["text"])
                    self.assertIn("SHA-256：" + sha256(raw).hexdigest(), result["text"])
            with live(path, model="configured-test-provider") as port:
                self.assertEqual(LocalAPI(port).task(task)["result"], result)
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as http:
                    http.request("GET", "/api/tasks/" + task + "/result.md")
                    res = http.getresponse()
                    self.assertEqual(res.status, 200)
                    document = res.read().decode()
                    self.assertIn(FIELD_LABEL, document)
                    self.assertIn(result["text"], document)
            provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
