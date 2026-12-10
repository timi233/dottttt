"""Verification-tool contract using only synthetic input and actual local storage."""
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from assistant_store import AssistantStore
from feishu_intake import FeishuIntake, IntakeRejected
from server import Workbench
from test_feishu_intake import ROUTE, envelope
from verify_counts import COMMAND_TEXT, FIXTURES, Mismatch, verify


class PilotEvidenceTests(unittest.TestCase):
    def test_restart_and_exact_receipts(self):
        files = Path(__file__).with_name("fixtures")
        calls = []

        def fetch(resource, _max_bytes):
            calls.append(resource.file_name)
            return (files / resource.file_name).read_bytes()

        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "isolated.sqlite"
            wb = Workbench(path, None, 11434)
            try:
                with FeishuIntake(path, ROUTE, fetch) as bridge:
                    disallowed = envelope(9)
                    disallowed["event"]["sender"]["sender_id"]["open_id"] = "ou_other_fixture"
                    with self.assertRaises(IntakeRejected):
                        bridge.stage_authenticated(disallowed)
                    bridge.submit_authenticated(envelope(0, text="/collect 3 " + COMMAND_TEXT))
                    for i, name in enumerate(FIXTURES[:2], 1):
                        bridge.submit_authenticated(envelope(i, kind="file", filename=name))
                    wb.register_feishu_jobs(bridge)
            finally:
                wb.close()
            before = path.read_bytes()
            self.assertEqual(2, verify(path, "partial")["ready_files"])
            self.assertEqual(before, path.read_bytes())
            wb = Workbench(path, None, 11434)
            try:
                with FeishuIntake(path, ROUTE, fetch) as bridge:
                    for i in (2, 3):
                        bridge.submit_authenticated(envelope(i, kind="file", filename=FIXTURES[i-1]))
                    key = bridge.queued_jobs()[0]["batch_id"]
                    wb.register_feishu_jobs(bridge)
                deadline = time.monotonic() + 5
                while wb.status(key)["state"] != "complete" and time.monotonic() < deadline:
                    time.sleep(.025)
                self.assertEqual("complete", wb.status(key)["state"])
            finally:
                wb.close()
            before = path.read_bytes()
            self.assertEqual(1, verify(path, "complete", "unread")["alerts"])
            self.assertEqual(before, path.read_bytes())
            store = AssistantStore(path)
            try:
                store.dismiss("task:" + key)
            finally:
                store.close()
            with FeishuIntake(path, ROUTE, fetch) as bridge:
                bridge.submit_authenticated(envelope(3, kind="file", filename=FIXTURES[2], event_id="ev_repeated"))
            self.assertEqual(list(FIXTURES), calls)
            self.assertEqual(1, verify(path, "after-read", "dismissed")["alerts"])
            # Spoofing an intact manifest is insufficient if persisted bytes differ.
            with sqlite3.connect(path) as db:
                db.execute("UPDATE files SET content=? WHERE seq=1", (b"x" * 41,))
            with self.assertRaisesRegex(Mismatch, "^original_bytes$"):
                verify(path, "after-read", "dismissed")
            with sqlite3.connect(path) as db:
                db.execute("UPDATE files SET digest=? WHERE seq=1", ("f" * 64,))
            with self.assertRaisesRegex(Mismatch, "^attachment_manifest$"):
                verify(path, "after-read", "dismissed")
