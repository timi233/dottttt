"""Verified Feishu -> Workbench handoff, with synthetic fixtures and loopback HTTP only."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from copy import deepcopy
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

from feishu_intake import FeishuIntake, OwnerRoute
from openqa_publication import ATTACHMENT_WITHHELD_MODE, ATTACHMENT_WITHHELD_TEXT
from server import AssistantStore, Workbench
from test_task_alerts import running_httpd


ROUTE = OwnerRoute("cli_bridge_fixture", "tenant_bridge_fixture", "oc_bridge_fixture", "ou_bridge_fixture")


def message(number, *, count=None, anchor=None):
    kind = "text" if count is not None else "file"
    text = {"text": f"/collect {count} 合成附件任务 {number}"} if kind == "text" else {
        "file_key": f"file_bridge_{number}", "file_name": f"fixture-{number}.txt",
    }
    msg = {"message_id": f"om_bridge_{number}", "chat_id": ROUTE.chat_id, "chat_type": "p2p",
           "message_type": kind, "create_time": str(1_760_000_001_000 + number),
           "content": json.dumps(text)}
    if anchor is not None:
        msg["parent_id"] = f"om_bridge_{anchor}"
    return {"schema": "2.0", "header": {
        "event_id": f"ev_bridge_{number}", "event_type": "im.message.receive_v1",
        "tenant_key": ROUTE.tenant_key, "app_id": ROUTE.app_id,
    }, "event": {"sender": {"sender_type": "user", "tenant_key": ROUTE.tenant_key,
                            "sender_id": {"open_id": ROUTE.owner_open_id}}, "message": msg}}


def sample(n):
    return f"synthetic line {n}\n".encode()


def fetch_fixture(resource, limit):
    return sample(int(resource.message_id.rsplit("_", 1)[-1]))


@contextmanager
def service(db, *, _startup_timeout=10, **kwargs):
    with running_httpd(db, _startup_timeout=_startup_timeout, _shutdown_timeout=10, **kwargs) as httpd:
        yield httpd, httpd.workbench


@contextmanager
def gated_worker():
    entered, release, scopes = Event(), Event(), []
    process = Workbench._process

    def gate(wb, key, scope):
        scopes.append((key, scope))
        entered.set()
        if not release.wait(8):
            raise AssertionError("synthetic worker not released")
        return process(wb, key, scope)

    with patch.object(Workbench, "_process", gate), patch("server.ask_model") as provider:
        yield entered, release, scopes, provider


class FeishuBridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "workspace.sqlite3"

    def test_late_start_cannot_keep_workspace_open_after_timeout(self):
        entered, release = Event(), Event()

        def delayed_store(path):
            # A real Workbench already owns the synthetic SQLite service lease.
            entered.set()
            if not release.wait(5):
                raise AssertionError("test did not release the late startup")
            return AssistantStore(path)

        class ReleaseWhenJoining(Thread):
            def join(worker, timeout=None):
                if not entered.wait(5):
                    raise AssertionError("test did not reach the startup boundary")
                release.set()
                return super().join(timeout)

        with FeishuIntake(self.db, ROUTE, fetch_fixture), \
                patch("server.AssistantStore", side_effect=delayed_store), \
                patch("test_task_alerts.Thread", new=ReleaseWhenJoining):
            with self.assertRaisesRegex(TimeoutError, "startup timed out; worker stack:"):
                with service(self.db, _startup_timeout=0):
                    self.fail("late service cannot be published")

        # No retries inside the failed fixture. This is a separate, real HTTP
        # lifetime on the same DB; Windows additionally refuses unlink if a
        # startup-owned SQLite handle was left behind.
        with FeishuIntake(self.db, ROUTE, fetch_fixture), service(self.db) as (app, _):
            self.assertEqual(self.request(app, "/api/tasks")["tasks"], [])
        self.db.unlink()

    def request(self, httpd, path, data=None, expected=200):
        with closing(HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)) as conn:
            conn.request("POST" if data is not None else "GET", path,
                         None if data is None else json.dumps(data).encode(),
                         {"Content-Type": "application/json"})
            res = conn.getresponse()
            body = json.loads(res.read())
            self.assertEqual(expected, res.status, body)
            return body

    def outcome(self, httpd, key, state="complete"):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = self.request(httpd, f"/api/tasks/{key}")
            if row["state"] in ("complete", "failed"):
                self.assertEqual(state, row["state"], row)
                return row
            time.sleep(.02)
        self.fail("task did not reach a terminal state")

    def alerts(self, httpd):
        return self.request(httpd, "/api/assistant")["alerts"]

    def start_fixture(self, intake, anchor=0, count=1):
        return intake.submit_authenticated(message(anchor, count=count))["batch_id"]

    def test_actual_adapter_requires_all_three_and_explicit_registration_before_processing(self):
        with gated_worker() as (entered, release, scopes, provider), \
                FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, \
                service(self.db, model="fixture") as (httpd, wb):
            key = self.start_fixture(intake, count=3)
            try:
                for n in (1, 2):
                    intake.submit_authenticated(message(n, anchor=0))
                    self.assertEqual([], wb.register_feishu_jobs(intake))
                    self.assertEqual([], self.alerts(httpd))
                    self.request(httpd, f"/api/tasks/{key}", expected=404)
                intake.submit_authenticated(message(3, anchor=0))
                self.assertEqual([], self.request(httpd, "/api/tasks")["tasks"])
                self.assertFalse(entered.is_set(), "an unregistered Feishu job must not be processed")
                with ThreadPoolExecutor(max_workers=2) as pool:
                    outcomes = list(pool.map(lambda _: wb.register_feishu_jobs(intake), (1, 2)))
                self.assertCountEqual([[], [key]], outcomes)
                self.assertTrue(entered.wait(5))
                self.assertEqual("running", self.request(httpd, f"/api/tasks/{key}")["state"])
                self.assertEqual([], self.alerts(httpd))
            finally:
                release.set()
            result = self.outcome(httpd, key)
            self.assertEqual("feishu", result["source"])
            self.assertEqual(ATTACHMENT_WITHHELD_MODE, result["result"]["mode"])
            self.assertEqual(ATTACHMENT_WITHHELD_TEXT, result["result"]["text"])
            self.assertEqual([sha256(sample(n)).hexdigest() for n in (1, 2, 3)],
                             [f["sha256"] for f in result["result"]["files"]])
            self.assertEqual(scopes, [(key, ROUTE.scope("om_bridge_0"))])
            self.assertEqual([f["filename"] for f in result["result"]["files"]],
                             ["fixture-1.txt", "fixture-2.txt", "fixture-3.txt"])
            for n in (1, 2, 3):
                self.assertEqual(wb.preview_source(key, n - 1), {"text": sample(n).decode()})
            provider.assert_not_called()
            [alert] = self.alerts(httpd)
            self.assertEqual((f"task:{key}", key, "complete"), (alert["id"], alert["task_id"], alert["outcome"]))
            for private in (ROUTE.owner_open_id, ROUTE.chat_id, "om_bridge_0", "om_bridge_1"):
                self.assertNotIn(private, json.dumps([result, alert]))

    def test_restart_replay_and_dismissal_do_not_requeue_or_regenerate_notice(self):
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, service(self.db) as (httpd, wb):
            key = self.start_fixture(intake)
            intake.submit_authenticated(message(1, anchor=0))
            self.assertEqual([key], wb.register_feishu_jobs(intake))
            self.assertIn(sample(1).decode().strip(), self.outcome(httpd, key)["result"]["text"])
            original, = self.alerts(httpd)
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, service(self.db) as (httpd, wb):
            intake.submit_authenticated(message(1, anchor=0))
            self.assertEqual([], wb.register_feishu_jobs(intake))
            [original_result] = self.request(httpd, "/api/tasks")["tasks"]
            self.assertEqual((key, "complete", "feishu"),
                             (original_result["batch_id"], original_result["state"], original_result["source"]))
            self.assertEqual([original], self.alerts(httpd))
            self.request(httpd, "/api/assistant/alerts", {"id": original["id"], "dismiss": True})
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, service(self.db) as (httpd, wb):
            self.assertEqual([], wb.register_feishu_jobs(intake))
            self.assertEqual([], self.alerts(httpd))
            self.assertEqual(original_result, self.outcome(httpd, key))

    def test_web_can_read_but_not_change_feishu_intake_or_register(self):
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, service(self.db) as (httpd, wb):
            key = self.start_fixture(intake)
            scope = ROUTE.scope("om_bridge_0")
            upload = {"event_id": "om_bridge_1", "filename": "fixture-1.txt",
                      "data": base64.b64encode(sample(1)).decode(), "scope": scope}
            self.request(httpd, f"/api/tasks/{key}/files", upload, expected=404)
            local = self.request(httpd, "/api/tasks", {
                "instruction": "单独的本机任务", "expected": 1, "source": "feishu",
                "batch_id": key, "thread": "om_bridge_0", "scope": scope,
            }, expected=201)
            self.assertNotEqual(key, local["batch_id"])
            self.assertNotIn("source", local)
            self.request(httpd, f"/api/tasks/{local['batch_id']}/files", upload)
            self.outcome(httpd, local["batch_id"])
            self.assertEqual("collecting", intake.inbox.status(scope, key)["state"])
            self.request(httpd, "/api/feishu/register", {"batch_id": key}, expected=404)
            intake.submit_authenticated(message(1, anchor=0))
            self.assertEqual([key], wb.register_feishu_jobs(intake))
            original = self.outcome(httpd, key)
            self.request(httpd, f"/api/tasks/{key}/files", upload, expected=403)
            self.request(httpd, f"/api/tasks/{key}/start", {}, expected=403)
            self.assertEqual(original, self.outcome(httpd, key))

    def test_wrong_scope_instruction_files_or_workspace_rejected_atomically(self):
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, service(self.db) as (httpd, wb):
            first = self.start_fixture(intake)
            intake.submit_authenticated(message(1, anchor=0))
            second = self.start_fixture(intake, anchor=2)
            intake.submit_authenticated(message(3, anchor=2))
            one, two = intake.queued_jobs()
            self.assertEqual((first, second), (one["batch_id"], two["batch_id"]))
            changed_files = deepcopy(two["files"])
            changed_files[0]["sha256"] = "0" * 64
            variants = ({"scope": ROUTE.scope("om_wrong_anchor")},
                        {"scope": ("feishu", ROUTE.account, "oc_other", "om_bridge_2", ROUTE.owner_open_id)},
                        {"instruction": "伪造指令"}, {"files": changed_files}, {"batch_id": "f" * 32})
            for changes in variants:
                with self.subTest(changes=changes), \
                        patch.object(intake, "queued_jobs", return_value=[one, {**two, **changes}]):
                    with self.assertRaises(ValueError):
                        wb.register_feishu_jobs(intake)
                    self.assertEqual([], self.request(httpd, "/api/tasks")["tasks"])
            # A different DB with byte-identical queued rows is not the same workspace.
            copy = self.db.with_name("a-copy.sqlite3")
            with closing(sqlite3.connect(self.db)) as src, closing(sqlite3.connect(copy)) as dst:
                src.backup(dst)
            with FeishuIntake(copy, ROUTE, fetch_fixture) as foreign:
                self.assertEqual([one, two], foreign.queued_jobs())
                with self.assertRaises(ValueError):
                    wb.register_feishu_jobs(foreign)
            self.assertEqual([], self.alerts(httpd))
            self.assertEqual([first, second], wb.register_feishu_jobs(intake))
            self.outcome(httpd, first)
            self.outcome(httpd, second)

    def test_worker_integrity_failure_notifies_just_once(self):
        with FeishuIntake(self.db, ROUTE, fetch_fixture) as intake, service(self.db) as (httpd, wb):
            key = self.start_fixture(intake)
            intake.submit_authenticated(message(1, anchor=0))
            # Corrupt only a synthetic BLOB without touching its manifests: the
            # ordinary Workbench worker must detect the changed bytes, not use them.
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE files SET content=? WHERE batch_id=?", (b"wrong fixture", key))
            self.assertEqual([key], wb.register_feishu_jobs(intake))
            task = self.outcome(httpd, key, "failed")
            self.assertIsNone(task["result"])
            self.assertIn("完整性", task["error"])
            [alert] = self.alerts(httpd)
            self.assertEqual((key, "failed"), (alert["task_id"], alert["outcome"]))
            self.assertNotIn("fixture-1.txt", alert["text"])
            self.assertEqual([], wb.register_feishu_jobs(intake))
            self.assertEqual([alert], self.alerts(httpd))


if __name__ == "__main__":
    unittest.main()
