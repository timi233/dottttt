"""Synthetic Feishu fixtures. Never connects to a messaging platform."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from feishu_intake import (FeishuIntake, IntakeRejected, MAX_FILE_BYTES, OwnerRoute,
                           ResourceUnavailable, normalize_authenticated)
from inbox import Inbox


ROUTE = OwnerRoute("cli_synthetic", "tenant_synthetic", "oc_private_fixture", "ou_owner_fixture")


def envelope(i, *, kind="text", text=None, filename=None, file_key=None, time=None, reply=None,
             root=None, event_id=None, route=ROUTE):
    mid = f"om_synth_{i}"
    content = {"text": text or "/collect 3 Compare the synthetic inputs"} if kind == "text" else {
        "file_key": file_key or f"file_v2_fixture_{i}", "file_name": filename or f"file-{i}.txt"
    }
    msg = {"message_id": mid, "chat_id": route.chat_id, "chat_type": "p2p",
           "message_type": kind, "create_time": str(time if time is not None else 1_760_000_000_000 + i),
           "content": json.dumps(content)}
    if reply is not None:
        msg["parent_id"] = reply
    if root is not None:
        msg["root_id"] = root
    return {"schema": "2.0", "header": {"event_id": event_id or f"ev_synth_{i}",
            "event_type": "im.message.receive_v1", "tenant_key": route.tenant_key, "app_id": route.app_id},
            "event": {"sender": {"sender_type": "user", "tenant_key": route.tenant_key,
                                  "sender_id": {"open_id": route.owner_open_id}}, "message": msg}}


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "isolated.db"
        self.calls = []
        self.responses = {}

    def fetch(self, resource, cap):
        self.calls.append(resource)
        self.assertEqual(cap, MAX_FILE_BYTES)
        v = self.responses.get(resource.message_id, f"synthetic content {resource.file_key}".encode())
        if isinstance(v, Exception):
            raise v
        return v

    def fresh(self):
        return FeishuIntake(self.db, ROUTE, self.fetch)

    def test_three_separate_dm_files_restarts_dedup_and_real_inbox_bytes(self):
        with self.fresh() as io:
            batch = io.submit_authenticated(envelope(0))
            self.assertEqual("collecting", batch["batch_state"])
            self.assertEqual(1, io.submit_authenticated(envelope(1, kind="file"))["ready"])
            self.assertEqual([], io.queued_jobs())
        with self.fresh() as io:
            # Vendor replay with a regenerated callback ID still points to the same message.
            self.assertEqual(1, io.submit_authenticated(envelope(1, kind="file", event_id="ev_retry_1"))["ready"])
            self.assertEqual(2, io.submit_authenticated(envelope(2, kind="file"))["ready"])
            end = io.submit_authenticated(envelope(3, kind="file"))
            self.assertEqual(batch["batch_id"], end["batch_id"])
            self.assertEqual("queued", end["batch_state"])
            self.assertEqual(3, len(self.calls))
        with self.fresh() as io:
            io.submit_authenticated(envelope(0, event_id="ev_retry_begin"))
            io.submit_authenticated(envelope(3, kind="file"))
            job, = io.queued_jobs()
            self.assertEqual("Compare the synthetic inputs", job["instruction"])
            self.assertEqual(["om_synth_1", "om_synth_2", "om_synth_3"],
                             [r["event_id"] for r in job["files"]])
            for f in job["files"]:
                data = io.inbox.read_bytes(job["scope"], job["batch_id"], f["event_id"])
                self.assertEqual(f["sha256"], sha256(data).hexdigest())
            self.assertEqual(3, len(self.calls))

    def test_callback_stages_durably_before_downloader_runs(self):
        with self.fresh() as io:
            self.assertEqual("pending", io.stage_authenticated(envelope(0, text="/collect 1 staged"))["status"])
            pending = io.stage_authenticated(envelope(1, kind="file"))
            self.assertEqual("pending", pending["status"])
            self.assertEqual([], self.calls)
            self.assertEqual([], io.queued_jobs())
        with self.fresh() as io:
            first, = io.drain(limit=1)
            self.assertEqual("collecting", first["batch_state"])
            second, = io.drain(limit=1)
            self.assertEqual("queued", second["batch_state"])
            self.assertEqual([], io.drain())
            self.assertEqual(1, len(self.calls))

    def test_slow_downloader_does_not_block_next_callback_staging(self):
        entered, released = Event(), Event()
        def download(resource, cap):
            if resource.message_id == "om_synth_1":
                entered.set()
                if not released.wait(4):
                    raise AssertionError("test did not release synthetic download")
            return self.fetch(resource, cap)
        with FeishuIntake(self.db, ROUTE, download) as io, ThreadPoolExecutor(2) as pool:
            io.submit_authenticated(envelope(0, text="/collect 2 independent callbacks"))
            io.stage_authenticated(envelope(1, kind="file"))
            applying = pool.submit(io.drain)
            try:
                self.assertTrue(entered.wait(1))
                staged = pool.submit(io.stage_authenticated, envelope(2, kind="file"))
                self.assertEqual("pending", staged.result(timeout=1)["status"])
            finally:
                released.set()
            self.assertEqual(1, applying.result(timeout=1)[0]["ready"])
            self.assertEqual("queued", io.drain()[0]["batch_state"])

    def test_download_failure_waits_for_retry_of_same_slot_after_restart(self):
        self.responses["om_synth_1"] = ResourceUnavailable()
        with self.fresh() as io:
            io.submit_authenticated(envelope(0, text="收集 2 份：合成核验"))
            self.assertEqual("retry", io.submit_authenticated(envelope(1, kind="file"))["status"])
            r = io.submit_authenticated(envelope(2, kind="file"))
            self.assertEqual(("collecting", 1), (r["batch_state"], r["ready"]))
            self.assertEqual([], io.queued_jobs())
            self.assertEqual("ignored", io.submit_authenticated(envelope(3, kind="file"))["status"])
        self.responses["om_synth_1"] = b"recovered"
        with self.fresh() as io:
            finished, = io.retry_files()
            self.assertEqual(("queued", 2), (finished["batch_state"], finished["ready"]))
            self.assertEqual([], io.retry_files())
            job, = io.queued_jobs()
            self.assertEqual(sha256(b"recovered").hexdigest(), job["files"][0]["sha256"])
        self.assertEqual(["om_synth_1", "om_synth_2", "om_synth_1"], [r.message_id for r in self.calls])

    def test_owner_tenant_app_chat_and_scope_are_pinned_before_fetch(self):
        variants = [
            ("header", "app_id", "cli_other"),
            ("header", "tenant_key", "tenant_other"),
            ("sender", "tenant_key", "tenant_other"),
            ("sender", "sender_type", "app"),
            ("sender_id", "open_id", "ou_other"),
            ("message", "chat_type", "group"),
            ("message", "chat_id", "oc_other"),
        ]
        with self.fresh() as io:
            io.submit_authenticated(envelope(0, text="/collect 1 durable"))
            for where, key, value in variants:
                e = envelope(1, kind="file")
                if where == "header":
                    obj = e["header"]
                elif where == "sender_id":
                    obj = e["event"]["sender"]["sender_id"]
                else:
                    obj = e["event"][where]
                obj[key] = value
                with self.subTest(where=where, key=key), self.assertRaises(IntakeRejected):
                    io.submit_authenticated(e)
            self.assertEqual([], self.calls)
            self.assertEqual([], io.queued_jobs())

    def test_same_event_or_message_with_conflicting_payload_rejected(self):
        with self.fresh() as io:
            io.submit_authenticated(envelope(0, text="/collect 1 durable"))
            io.submit_authenticated(envelope(1, kind="file"))
            with self.assertRaises(IntakeRejected):
                io.submit_authenticated(envelope(1, kind="file", filename="another.txt"))
            with self.assertRaises(IntakeRejected):
                io.submit_authenticated(envelope(2, kind="file", event_id="ev_synth_1"))
            self.assertEqual(1, len(self.calls))

    def test_late_and_replied_upload_never_mix_two_collections(self):
        with self.fresh() as io:
            self.assertEqual("ignored", io.submit_authenticated(envelope(1, kind="file", time=1))["status"])
            first = io.submit_authenticated(envelope(10, text="/collect 1 old"))
            with self.assertRaises(IntakeRejected):
                io.submit_authenticated(envelope(11, text="/collect 1 cannot overwrite"))
            io.submit_authenticated(envelope(12, kind="file", reply="om_synth_10"))
            second = io.submit_authenticated(envelope(20, text="/collect 1 new"))
            self.assertNotEqual(first["batch_id"], second["batch_id"])
            self.assertEqual("ignored", io.submit_authenticated(envelope(21, kind="file", reply="om_synth_10"))["status"])
            self.assertEqual("ignored", io.submit_authenticated(envelope(22, kind="file", time=1_760_000_000_019))["status"])
            self.assertEqual("ignored", io.submit_authenticated(envelope(23, kind="file", reply="om_unknown"))["status"])
            io.submit_authenticated(envelope(24, kind="file", reply="om_synth_20"))
            self.assertEqual([["om_synth_12"], ["om_synth_24"]],
                             [[f["event_id"] for f in j["files"]] for j in io.queued_jobs()])
            self.assertEqual(2, len(self.calls))

    def test_unsafe_names_and_binary_are_not_loaded_or_counted(self):
        with self.fresh() as io:
            io.submit_authenticated(envelope(0, text="/collect 1 safe"))
            for filename in ("../secrets.txt", "C:escape.txt", "a\\b.txt", "malicious.zip", ".txt"):
                with self.subTest(filename=filename), self.assertRaises(IntakeRejected):
                    io.submit_authenticated(envelope(1, kind="file", filename=filename))
            self.assertEqual([], self.calls)
            self.responses["om_synth_2"] = b"\x00fixture"
            self.responses["om_synth_3"] = b"x" * (MAX_FILE_BYTES + 1)
            self.assertEqual("rejected", io.submit_authenticated(envelope(2, kind="file"))["status"])
            self.assertEqual("rejected", io.submit_authenticated(envelope(3, kind="file"))["status"])
            self.assertEqual([], io.queued_jobs())
            self.assertEqual("queued", io.submit_authenticated(envelope(4, kind="file"))["batch_state"])

    def test_crash_after_begin_then_after_file_commit_does_not_duplicate(self):
        with self.fresh() as io:
            original_begin = io.inbox.begin
            def begin_and_crash(*args):
                original_begin(*args)
                raise RuntimeError("synthetic interruption after Inbox.begin")
            with patch.object(io.inbox, "begin", begin_and_crash), self.assertRaises(RuntimeError):
                io.submit_authenticated(envelope(0, text="/collect 1 durable"))
        with self.fresh() as io:
            io.submit_authenticated(envelope(0, text="/collect 1 durable"))
            with patch.object(io, "_set_status", side_effect=RuntimeError("synthetic interrupted record")), self.assertRaises(RuntimeError):
                io.submit_authenticated(envelope(1, kind="file"))
        with self.fresh() as io:
            self.assertEqual("queued", io.submit_authenticated(envelope(1, kind="file"))["batch_state"])
            self.assertEqual(1, len(io.queued_jobs()))
            self.assertEqual(1, len(self.calls))

    def test_excludes_unrelated_existing_inbox_work_and_locks_adapter(self):
        with self.fresh() as io:
            with self.assertRaises(RuntimeError):
                self.fresh()
            inbox = Inbox(str(self.db))
            self.addCleanup(inbox.close)
            inbox.begin_text(("web","local","workspace","thread","owner"), "unrelated")
            self.assertEqual([], io.queued_jobs())

    def test_content_boundaries_and_timestamp(self):
        self.assertIsNone(normalize_authenticated(envelope(0, text="ordinary conversation"), ROUTE))
        self.assertIsNone(normalize_authenticated(envelope(0, kind="image"), ROUTE))
        with self.assertRaises(IntakeRejected):
            normalize_authenticated(envelope(0, text="/collect 33 too many"), ROUTE)
        e = envelope(0, kind="file")
        e["event"]["message"]["content"] = '{"file_key":"file_a","file_key":"file_b","file_name":"note.txt"}'
        with self.assertRaises(IntakeRejected):
            normalize_authenticated(e, ROUTE)
        e = envelope(0, kind="file"); e["event"]["message"]["create_time"] = True
        with self.assertRaises(IntakeRejected):
            normalize_authenticated(e, ROUTE)
        e = envelope(0, kind="file", file_key="https://example.com/file")
        with self.assertRaises(IntakeRejected):
            normalize_authenticated(e, ROUTE)


if __name__ == "__main__":
    unittest.main()
