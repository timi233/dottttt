"""Deterministic synthetic coverage for single-workspace startup ordering."""

import base64
from contextlib import closing
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import server
from test_task_alerts import running_httpd


class WorkbenchStartupOrdering(unittest.TestCase):
    def test_first_claim_after_all_sqlite_schema_initializers(self):
        first_claim = threading.Event()
        assistant_done, actions_done = threading.Event(), threading.Event()
        observed, start_wait = [], []
        real_assistant = server.AssistantStore._initialize_schema
        real_actions = server.MarkdownActions._initialize_schema
        real_claim = server.Workbench._claim
        real_start = threading.Thread.start

        def assistant_schema(owner):
            real_assistant(owner)
            assistant_done.set()

        def actions_schema(owner):
            real_actions(owner)
            actions_done.set()

        def claim(workbench):
            if not first_claim.is_set():
                observed.append((assistant_done.is_set(), actions_done.is_set()))
                first_claim.set()
            return real_claim(workbench)

        def start(thread):
            real_start(thread)
            if thread.name == "local-assistant":
                # Force the first claim to be observed before returning to
                # serve(). No timing race or platform-specific SQLite lock.
                start_wait.append(first_claim.wait(10))

        with tempfile.TemporaryDirectory() as home:
            db = Path(home) / "order.sqlite"
            with (patch.object(server.AssistantStore, "_initialize_schema", assistant_schema),
                  patch.object(server.MarkdownActions, "_initialize_schema", actions_schema),
                  patch.object(server.Workbench, "_claim", claim),
                  patch.object(threading.Thread, "start", start),
                  running_httpd(db) as app):
                self.assertTrue(app.workbench.worker.is_alive())
            self.assertEqual(start_wait, [True])
            self.assertEqual(observed, [(True, True)])

    def test_schema_failure_never_starts_worker_and_releases_workspace(self):
        started = []
        real_start = threading.Thread.start

        def broken_schema(_actions):
            raise RuntimeError("synthetic Markdown schema failure")

        def start(thread):
            if thread.name == "local-assistant":
                started.append(thread)
            real_start(thread)

        with tempfile.TemporaryDirectory() as home:
            db = Path(home) / "fail.sqlite"
            with (patch.object(server.MarkdownActions, "_initialize_schema", broken_schema),
                  patch.object(threading.Thread, "start", start)):
                with self.assertRaisesRegex(RuntimeError, "synthetic Markdown schema failure"):
                    with running_httpd(db):
                        self.fail("schema failure must prevent HTTP readiness")
            with running_httpd(db) as app:
                self.assertTrue(app.workbench.worker.is_alive())
            self.assertEqual(started, [])

    def test_queued_task_completes_once_after_successful_schema_start(self):
        finished = threading.Event()
        executions = []
        original_process = server.Workbench._process
        original_settle = server.Workbench._settle_terminal

        def process(owner, key, scope):
            executions.append(key)
            return original_process(owner, key, scope)

        def settle(owner, *args):
            result = original_settle(owner, *args)
            finished.set()
            return result

        with tempfile.TemporaryDirectory() as home:
            db = Path(home) / "queued.sqlite"
            with (patch.object(server.Workbench, "_claim", return_value=None),
                  closing(server.Workbench(db)) as wb):
                key = wb.new({"instruction": "合成引文", "expected": 1})["batch_id"]
                data = base64.b64encode(b"synthetic line").decode("ascii")
                self.assertEqual(wb.upload(key, {"filename": "original.txt", "event_id": "one",
                                                 "data": data})["state"], "queued")
            with (patch.object(server.Workbench, "_process", process),
                  patch.object(server.Workbench, "_settle_terminal", settle),
                  patch.object(server, "ask_model", side_effect=AssertionError("no real model")) as model):
                with running_httpd(db) as app:
                    self.assertTrue(finished.wait(6), "previously queued synthetic task did not complete")
                    self.assertEqual(app.workbench.status(key)["state"], "complete")
                with running_httpd(db) as app:
                    self.assertEqual(app.workbench.status(key)["state"], "complete")
                    with app.workbench.lock:
                        alerts = app.workbench.db.execute(
                            "SELECT outcome FROM assistant_task_alerts WHERE task_id=?", (key,)).fetchall()
                    self.assertEqual([row[0] for row in alerts], ["complete"])
                self.assertEqual(executions, [key])
                model.assert_not_called()

    def test_standalone_workbench_still_starts_its_worker(self):
        with tempfile.TemporaryDirectory() as home:
            with closing(server.Workbench(Path(home) / "standalone.sqlite")) as wb:
                self.assertTrue(wb.worker.is_alive())


if __name__ == "__main__":
    unittest.main()
