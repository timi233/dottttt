"""Local Workbench field evidence, not general model or real-device QA."""
import base64
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from desktop import LocalAPI, details
from literal_fields import Lookup
from test_server import live


def check(field, *files, desktop=True):
    lookup = Lookup([field], desktop=desktop)
    for i, (name, raw) in enumerate(files, 1):
        lookup.admit(name, raw, sha256(raw).hexdigest(), i)
    return lookup


class AttachmentSufficiency(unittest.TestCase):
    def test_late_conflict_after_many_identical_occurrences_keeps_two_real_witnesses(self):
        first = ("owner.txt", b"Desk: WALNUT-724\n" * 1024)
        other = ("owner.txt", b"\xef\xbb\xbf# Shift\r\nDesk: SUMMER-543\r\nDesk: WALNUT-724")
        output = check("Desk", first, other).report()
        self.assertIn("共 1026 处", output)
        self.assertIn("原文值不一致", output)
        self.assertIn("附件 1 · owner.txt · 第 1 行 · UTF-8 字节 [0,16)", output)
        self.assertIn("附件 2 · owner.txt · 第 2 行 · UTF-8 字节 [12,28)", output)
        self.assertNotIn("SUMMER-543", output)
        self.assertNotIn("WALNUT-724", output)
        self.assertLess(len(output), 600)

    def test_nearest_labels_are_not_answers_and_blank_or_overlong_rows_block_agreement(self):
        for neighbor in (b"Previous credit", b"Current credit limit", b"current credit", b"Future credit"):
            result = check("Current credit", ("index.md", neighbor + b": 77")).report()
            self.assertIn("未找到精确匹配", result)
            self.assertNotIn("77", result)
        for invalid in (b"ID:", b"ID: " + b"Y" * 2048):
            for data in (b"ID: CLAY-42\nID: CLAY-42\n" + invalid, invalid + b"\nID: CLAY-42"):
                report = check("ID", ("log.txt", data)).report()
                self.assertIn("含空值或过长行", report)
                self.assertNotIn("CLAY-42", report)
                self.assertNotIn("YYYY", report)

    def test_markdown_not_a_general_parser_and_does_not_expand_phone_projection(self):
        ordinary = ("t.txt", b"Room: TABLE-9\n")
        for markdown in (b"```text\nRoom: X\n```", b"~~~\nRoom: X", b"  > Room: X", b"  - Room: X",
                         b"1. Room: X", b"**Room**: X", b"<!--\nRoom: X\n-->", b"| Room | X |",
                         b"    Room: X", b" \tRoom: X", b"Room: X\rRoom: Y",
                         "Room：X\u202eY".encode(), b"Room: X\n# hidden: note"):
            lookup = check("Room", ordinary, ("other.md", markdown))
            self.assertIn("未做字段核对", lookup.report())
            self.assertNotIn("TABLE-9", lookup.report())
        same = ("same.MD", b"# Booking\nRoom: TABLE-9")
        self.assertIn("未做字段核对", check("Room", same, desktop=False).report())
        self.assertIn("2 处同值", check("Room", ordinary, same).report())
        for documents, desktop, state in [([ordinary, ordinary], False, "ambiguous"),
                                          ([same], False, "not-shared"),
                                          ([same], True, "not-shared"),
                                          ([ordinary], True, "not-shared")]:
            self.assertEqual(check("Room", *documents, desktop=desktop).mobile_rows(),
                             [dict(label="Room", state=state, value=None, source=None)])

    def test_desktop_three_uploads_two_restarts_replay_and_download(self):
        entries = [
            ("plan.txt", "原预算：8\n确认数量：17\n门禁码：SNOW-761".encode()),
            ("second.log", "确认数量: 17\r\n门禁码：SNOW-761\r\n保单申请号：VELVET-990".encode()),
            ("合成表.md", b"\xef\xbb\xbf" + "# 交班\r\n门禁码：PAPER-644\r\n车位：七号\r\n".encode()),
        ]
        def send(api, key, n):
            name, raw = entries[n]
            return api.request(api.path(key) + "/files", {"event_id": f"scan-{n}", "filename": name,
                               "data": base64.b64encode(raw).decode()})
        with TemporaryDirectory() as temp, patch("server.ask_model", side_effect=AssertionError("model")) as model:
            db = Path(temp) / "fixture.sqlite"
            with live(db, model="synthetic") as port:
                api = LocalAPI(port)
                key = api.create("查原文字段：确认数量、门禁码、车位、保单号", 3)["batch_id"]
                self.assertEqual(send(api, key, 0)["state"], "collecting")
                self.assertEqual(send(api, key, 1)["state"], "collecting")
            with live(db, model="different-synthetic") as port:
                api = LocalAPI(port)
                self.assertEqual(send(api, key, 1)["ready"], 2)
                send(api, key, 2)
                deadline = time.monotonic() + 5
                while (row := api.task(key))["state"] not in ("complete", "failed") and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(row["state"], "complete", row.get("error"))
                self.assertEqual(row["result"]["mode"], "literal-fields")
                text = row["result"]["text"]
                self.assertIn("确认数量：17（共 2 处同值", text)
                self.assertIn("门禁码：有多处匹配（共 3 处），原文值不一致", text)
                self.assertIn("附件 1 · plan.txt · 第 3 行", text)
                self.assertIn("附件 3 · 合成表.md · 第 2 行", text)
                self.assertIn("保单号：未找到精确匹配", text)
                for hidden in ("PAPER-644", "SNOW-761", "VELVET-990"):
                    self.assertNotIn(hidden, text)
                raw = entries[2][1]
                line = "车位：七号"
                start = raw.index(line.encode())
                self.assertIn(f"附件 3 · 合成表.md · 第 3 行 · UTF-8 字节 [{start},{start+len(line.encode())})"
                              f"\n原文：{line}\nSHA-256：{sha256(raw).hexdigest()}", text)
                self.assertIn(text, details(row))
                self.assertEqual(send(api, key, 2)["result"], row["result"])
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    conn.request("GET", api.path(key) + "/result.md")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    document = response.read()
                    self.assertIn(text, document.decode())
            with live(db, model="different-synthetic") as port:
                api = LocalAPI(port)
                self.assertEqual(api.task(key)["result"], row["result"])
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    conn.request("GET", api.path(key) + "/result.md")
                    self.assertEqual(conn.getresponse().read(), document)
            model.assert_not_called()
