"""Queued local attachment isolation across restarts with zero actual sockets."""
import base64
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from assistant_api import AssistantAPI, ROOT
from assistant_store import AssistantStore
from feishu_intake import FeishuIntake
from server import Workbench
from test_feishu_bridge import ROUTE, fetch_fixture, message, sample


@contextmanager
def workbench(path, model=None, *, paused=False):
    if paused:
        with patch.object(Workbench, "_run", new=lambda _self: None):
            instance = Workbench(path, model, 11339)
    else:
        instance = Workbench(path, model, 11339)
    with closing(instance):
        yield instance


class WorkbenchBootModelBoundary(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory(prefix="dot-boot-model-boundary-"))
        self.db = Path(directory) / "synthetic.sqlite"
        self.enterContext(patch("socket.socket", side_effect=AssertionError("test must not touch a socket")))
        self.calls = self.enterContext(patch("server.ask_model", return_value="synthetic authorized-fixture response"))

    @staticmethod
    def new(wb, instruction="合成附件核对", expected=1):
        return wb.new({"expected": expected, "instruction": instruction})["batch_id"]

    @staticmethod
    def upload(wb, key, raw, *, serial=1):
        return wb.upload(key, {"event_id": str(serial), "filename": f"fixture-{serial}.txt",
                               "data": base64.b64encode(raw).decode()})

    def terminal(self, wb, key, state="complete"):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            status = wb.status(key)
            if status["state"] in {"complete", "failed"}:
                self.assertEqual(status["state"], state, status.get("error"))
                return status
            sleep(.01)
        self.fail("the synthetic worker did not finish its queued task")

    def rowid(self, key):
        with closing(sqlite3.connect(self.db)) as conn:
            row = conn.execute("SELECT rowid FROM batches WHERE id=?", (key,)).fetchone()
            self.assertIsNotNone(row)
            return row[0]

    def assert_offline(self, row, raws, *, restart=True):
        result = row["result"]
        self.assertEqual(result["mode"], "offline")
        self.assertIn("离线核对（非模型分析）", result["text"])
        if restart:
            self.assertIn("未发送给模型", result["text"])
        self.assertEqual([f["sha256"] for f in result["files"]], [sha256(raw).hexdigest() for raw in raws])
        for raw in raws:
            self.assertIn(raw.decode().strip(), result["text"])

    def test_old_offline_queued_and_partial_collecting_never_follow_new_model(self):
        queued_raw, left, right = b"synthetic old queued", b"synthetic partial A", b"synthetic partial B"
        with workbench(self.db, paused=True) as offline:
            queued = self.new(offline)
            self.assertEqual(self.upload(offline, queued, queued_raw)["state"], "queued")
            partial = self.new(offline, expected=2)
            self.assertEqual(self.upload(offline, partial, left)["state"], "collecting")
            queued_before, partial_before = self.rowid(queued), self.rowid(partial)
        with workbench(self.db, "synthetic-model") as enabled:
            self.assert_offline(self.terminal(enabled, queued), [queued_raw])
            self.assertEqual(enabled.status(partial)["state"], "collecting")
            self.upload(enabled, partial, right, serial=2)
            self.assert_offline(self.terminal(enabled, partial), [left, right])
            self.assertEqual((self.rowid(queued), self.rowid(partial)), (queued_before, partial_before))
            self.calls.assert_not_called()
            # The existing same-lifetime behavior remains distinct.
            fresh = self.new(enabled, "new synthetic attachment task")
            self.upload(enabled, fresh, b"synthetic fresh content")
            self.assertEqual(self.terminal(enabled, fresh)["result"]["mode"], "local-model")
            self.calls.assert_called_once_with(11339, "synthetic-model", "new synthetic attachment task",
                                               [{"文件名": "fixture-1.txt", "正文": "synthetic fresh content"}])

    def test_offline_backup_and_vacuum_use_a_new_boot_boundary(self):
        raw = b"synthetic persisted attachment"
        with workbench(self.db, paused=True) as initial:
            old = self.new(initial)
            self.assertEqual(self.upload(initial, old, raw)["state"], "queued")
        restored = self.db.with_name("restored.sqlite")
        with closing(sqlite3.connect(self.db)) as source, closing(sqlite3.connect(restored)) as copy:
            source.backup(copy)
            copy.execute("VACUUM")
        with workbench(restored, "synthetic-model") as fresh:
            self.assert_offline(self.terminal(fresh, old), [raw])
        self.calls.assert_not_called()

    def test_old_text_task_is_not_resent_even_at_same_alias_and_port(self):
        with workbench(self.db, "synthetic-model", paused=True) as old:
            key = self.new(old, "old explicitly submitted synthetic text", expected=0)
            self.assertEqual(old.status(key)["state"], "queued")
        with workbench(self.db, "synthetic-model") as fresh:
            prior = self.terminal(fresh, key, "failed")
            self.assertIn("未发送给模型", prior["error"])
            self.assertEqual(prior["instruction"], "old explicitly submitted synthetic text")
            self.assertIsNone(prior["result"])
            self.calls.assert_not_called()
            new = self.new(fresh, "new explicit synthetic text", expected=0)
            self.assertEqual(self.terminal(fresh, new)["result"]["mode"], "local-model")
            self.calls.assert_called_once_with(11339, "synthetic-model", "new explicit synthetic text", [])

    def test_already_persisted_inbox_connector_job_cannot_be_made_fresh_by_registration(self):
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake:
            key = intake.submit_authenticated(message(0, count=1))["batch_id"]
            intake.submit_authenticated(message(1, anchor=0))
            before = self.rowid(key)
            with workbench(self.db, "synthetic-model") as fresh:
                # Actual connector intake finished before this Workbench knew the ID.
                self.assertIsNone(fresh.db.execute("SELECT 1 FROM workbench_tasks WHERE id=?", (key,)).fetchone())
                self.assertEqual(fresh.register_feishu_jobs(intake), [key])
                self.assertEqual(self.rowid(key), before)
                stored = self.terminal(fresh, key)
                self.assertEqual(stored["source"], "feishu")
                self.assert_offline(stored, [sample(1)])
                self.calls.assert_not_called()

    def test_terminal_offline_and_literal_are_unchanged_old_pending_literal_remains_exact(self):
        with workbench(self.db) as initial:
            offline = self.new(initial)
            self.upload(initial, offline, b"synthetic original")
            terminal_offline = self.terminal(initial, offline)
            literal = self.new(initial, "查原文字段：编号")
            self.upload(initial, literal, "line\n编号: OLD-91".encode())
            terminal_literal = self.terminal(initial, literal)
            self.assertEqual(terminal_literal["result"]["mode"], "literal-fields")
        with workbench(self.db, paused=True) as sleeping:
            queued_literal = self.new(sleeping, "查原文字段：编号")
            self.upload(sleeping, queued_literal, "编号: EXACT-31".encode())
        with workbench(self.db, "synthetic-model") as fresh:
            self.assertEqual(fresh.status(offline), terminal_offline)
            self.assertEqual(fresh.status(literal), terminal_literal)
            result = self.terminal(fresh, queued_literal)["result"]
            self.assertEqual(result["mode"], "literal-fields")
            self.assertIn("EXACT-31", result["text"])
        self.calls.assert_not_called()

    def test_unknown_cutoff_wrong_scope_or_scoped_lookup_error_never_sends(self):
        class LostProvenance:
            def __init__(self, db):
                self.connection = db

            def execute(self, query, *args, **kwargs):
                if query.startswith("SELECT rowid FROM batches WHERE id=?"):
                    raise sqlite3.OperationalError("synthetic unavailable proof")
                return self.connection.execute(query, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self.connection, name)

        with workbench(self.db, "synthetic-model") as enabled:
            earlier = enabled._boot_batch_watermark
            stale = self.new(enabled)
            enabled._boot_batch_watermark = None
            self.upload(enabled, stale, b"unknown scope")
            self.assert_offline(self.terminal(enabled, stale), [b"unknown scope"])
            enabled._boot_batch_watermark = earlier
            damaged = self.new(enabled)
            self.assertFalse(enabled._batch_in_this_lifetime(damaged, enabled.scope("wrong-owner-fixture")))
            enabled.db = LostProvenance(enabled.db)
            self.upload(enabled, damaged, b"scoped query failure")
            self.assert_offline(self.terminal(enabled, damaged), [b"scoped query failure"])
        self.calls.assert_not_called()

    def test_explicit_new_chat_is_unchanged_and_does_not_use_workbench_dispatch(self):
        with workbench(self.db, "synthetic-model"), closing(AssistantStore(str(self.db))) as store:
            chat = AssistantAPI(store, "synthetic-model", 11339)
            key = chat.handle("POST", ROOT + "/threads", {"title": "合成对话"})["id"]
            with patch.object(chat, "_answer", return_value="合成对话回答") as replied:
                res = chat.handle("POST", ROOT + "/threads/" + key, {"text": "合成对话请求"})
            self.assertEqual([(m["role"], m["text"]) for m in res["messages"]],
                             [("user", "合成对话请求"), ("assistant", "合成对话回答")])
            replied.assert_called_once()
        self.calls.assert_not_called()
