"""One count per original, not a model answer or a real-world inventory merge."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from desktop import ClientError, LocalAPI
from literal_fields import requested
from server import desktop_lookup
from test_server import live
import test_chat_attachment_batches as chat
from test_task_alerts import running_service


Q = "这三份附件的「设备数量」合计是多少？"


def scan(docs, q=Q):
    parsed = desktop_lookup(q, expected=len(docs))
    for i, (name, data) in enumerate(docs, 1):
        raw = data.encode()
        parsed.admit(name, raw, sha256(raw).hexdigest(), i)
    return parsed.report(expected=len(docs))


class CountTotalTests(TestCase):
    def test_reads_the_whole_request_and_keeps_quoted_label_case(self):
        for q, field, count in (
            (Q, "设备数量", 3),
            ("这三份附件里，设备数量一共多少？", "设备数量", 3),
            ('Sum "Count" across the three files.', "Count", 3),
            ("请把这三份文件的设备数量加起来", "设备数量", 3),
            ("请问，所有附件里的件数一共有多少？请注明来源。", "件数", None),
            ('What is the total "Quantity" across the 3 files? Cite sources.', "Quantity", 3),
        ):
            with self.subTest(q=q):
                parsed = desktop_lookup(q, expected=3)
                self.assertEqual((parsed.field, parsed.source_count), (field, count))
                self.assertIsNone(requested(q))
        with self.assertRaisesRegex(ValueError, "问题指定 3 份"):
            desktop_lookup(Q, expected=2)
        for q in (Q + "再发给同事", Q.replace("？","，只算最新文件？"),
                  Q.replace("三份", "三十三份"), Q.replace("设备数量", "总金额"),
                  'What is the total "Quantity" across the files? Drop zeros.'):
            with self.subTest(q=q), self.assertRaises(ValueError):
                desktop_lookup(q)

    def test_blanks_repeats_units_and_different_filenames_with_equal_content_block_entire_sum(self):
        good = ("same.txt", "设备数量：999,999,999,999,999 台")
        ordinary = ("same.txt", "设备数量：1 台")
        for bad, note in (
            (("third.txt", good[1]), "附件 1 和附件 3 原件内容完全相同"),
            (("same.txt", "设备数量：2 件"), "单位不一致"),
            (("same.txt", "设备数量：2"), "单位不一致"),
            (("same.txt", "上期设备数量：77"), "缺少精确字段"),
            (("same.md", "  "), "没有正文"),
            (("same.log", "设备数量：待确认"), "占位"),
            (("same.log", "设备数量：2 台\n设备数量：2 台"), "同一字段出现 2 次"),
            (("same.txt", "设备数量：2 台\n设备数量：3 台"), "文件内有冲突"),
            (("third.csv", "设备数量,2"), "格式不支持"),
        ):
            with self.subTest(note=note):
                output = scan([good, ordinary, bad])
                self.assertTrue(output.startswith("未合计："), output)
                self.assertIn(note, output)
                self.assertNotIn("原文：", output)
                self.assertNotIn("999,999", output)
        for value in ("+2", "-2", "2.5", "０２", "1,00", "2%", "1 万台", "1–3 台", "1.0 台", "2e3"):
            with self.subTest(value=value):
                self.assertIn("不是支持的非负整数计数", scan([good, ordinary, ("same.txt","设备数量："+value)]))
        inputs = [('t.txt', "Quantity: 0"), ('t.txt', "Quantity: 2"), ('t.txt', "quantity: 56")]
        self.assertIn("缺少精确字段", scan(inputs, 'What is the total "Quantity" across the files?'))
        inputs[2] = ("t.txt", "Quantity: 999,999,999,999,999")
        self.assertIn("1,000,000,000,000,001（原文均未标单位）", scan(inputs, 'What is the total "Quantity" across the files?'))

    def test_manifest_errors_withhold_all_totals(self):
        reader = desktop_lookup(Q)
        for i, data in enumerate((b"one", b"two", b"three"), 1):
            reader.admit("source.txt", data, sha256(data).hexdigest() if i < 3 else "0" * 64, i)
        self.assertIn("附件 3 原件或校验值无效", reader.report(expected=3))
        self.assertIn("与任务清单不符", reader.report(expected=2))
        self.assertNotIn("已核对 3 份", reader.report(expected=3))

    def test_real_http_desktop_upload_reopen_and_incomplete_or_duplicate_batch(self):
        # Three distinct original source slots even when all filenames match.
        originals = ("库存点：甲\r\n设备数量：1,200 台", "\ufeff库存点：乙\r\n设备数量：0 台",
                     "库存点：丙\n设备数量：15 台")
        with TemporaryDirectory() as tmp, patch("server.ask_model", side_effect=AssertionError) as model:
            folder = Path(tmp)
            db = folder / 'tasks.sqlite'
            files = []
            for i, body in enumerate(originals):
                parent = folder / str(i)
                parent.mkdir()
                path = parent / "清单.txt"
                path.write_bytes(body.encode())
                files.append(path)
            with live(db, model="unused") as port:
                api = LocalAPI(port)
                batch = api.create(Q, 3)["batch_id"]
                api.upload(batch, files[0])
                self.assertEqual(api.upload(batch, files[0])["ready"], 1)
                with self.assertRaises(ClientError):
                    api.start(batch)
            with live(db, model="unused") as port:
                api = LocalAPI(port)
                api.upload(batch, files[1])
                api.upload(batch, files[2])
                deadline = monotonic() + 5
                while (s := api.task(batch))["state"] not in ('complete','failed') and monotonic() < deadline:
                    sleep(.01)
                self.assertEqual(s["state"], "complete", s)
                result = s["result"]
                self.assertEqual(result["mode"], "literal-fields")
                self.assertIn("「设备数量」合计：1,215 台。", result["text"])
                self.assertEqual(result["text"].count("原文："), 3)
                for i, doc in enumerate(originals, 1):
                    raw = doc.encode()
                    offset = raw.index("设备数量".encode())
                    self.assertIn(f"附件 {i} · 清单.txt · 第 2 行 · UTF-8 字节 [{offset},{len(raw)})", result["text"])
                    self.assertIn(sha256(raw).hexdigest(), result["text"])
            with live(db, model="unused") as port:
                api = LocalAPI(port)
                self.assertEqual(api.task(batch)["result"], result)
                for i, doc in enumerate(originals):
                    self.assertEqual(api.preview_source(batch, i), doc.lstrip("\ufeff"))
                bad = api.create(Q, 3)["batch_id"]
                files[2].write_bytes(files[0].read_bytes())
                for path in files:
                    api.upload(bad, path)
                deadline = monotonic() + 5
                while (s := api.task(bad))["state"] not in ('complete','failed') and monotonic() < deadline:
                    sleep(.01)
                self.assertEqual(s["state"], "complete", s)
                self.assertTrue(s["result"]["text"].startswith("未合计："))
                self.assertIn("附件 1 和附件 3 原件内容完全相同", s["result"]["text"])
                self.assertEqual(api.task(batch)["result"], result)
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM assistant_task_alerts").fetchone(), (2,))
            model.assert_not_called()

    def test_inline_chat_omissions_are_not_zero_and_reply_stays_linked_to_owner(self):
        f = chat.ChatAttachmentBatchTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        originals = ("设备数量：30 台", "旧设备数量：9 台", "设备数量：待确认")
        manifest = [{"filename": "清单.txt", "sha256": sha256(body.encode()).hexdigest()}
                    for body in originals]
        rid = "b" * 32
        with running_service(f.db, model="unused") as port:
            owner, other = f.thread(port), f.thread(port)
            code, receipt = f.create(port, owner, {"instruction": Q, "request_id": rid,
                                                   "expected": 3, "files": manifest})
            self.assertEqual(code, 201, receipt)
            batch = receipt["batch_id"]
            path = f"/api/tasks/{batch}"
            for i, body in enumerate(originals):
                upload = {"event_id": f"{rid}:{i}", "filename": "清单.txt",
                          "data": b64encode(body.encode()).decode()}
                self.assertEqual(f.call(port, path + "/files", upload)[0], 200)
            result = f.finish(port, path)["result"]
            self.assertEqual(result["files"], manifest)
            self.assertIn("附件 2 · 清单.txt：缺少精确字段", result["text"])
            self.assertIn("附件 3 · 清单.txt：第 1 行为空值、占位或过长", result["text"])
            self.assertNotIn("30 台", result["text"])
            self.assertEqual(f.links(port, other), [])
        with running_service(f.db) as port:
            self.assertEqual(f.links(port, owner), [{"task_id": batch, "state": "complete", "inline": True}])
            self.assertEqual(f.links(port, other), [])
            self.assertEqual(f.call(port, path)[1]["result"], result)
            self.assertIn(result["text"].encode(), f.call(port, path + "/result.md")[1])
        f.model.assert_not_called()
