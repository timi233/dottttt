"""Synthetic paired SQLite/workbench result release; no caller's network or documents."""
from contextlib import contextmanager
import json
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from mobile_first_party_attachment_protocol import (
    ATTACHMENT_RESULT_BOOTSTRAP_HEADER, ATTACHMENT_RESULT_BOOTSTRAP_ROUTE,
    ATTACHMENT_RESULT_READ_HEADER, ATTACHMENT_RESULT_READ_ROUTE,
)
from mobile_first_party_attachments import BROWSER_ATTACHMENT_PROOF_SECONDS
from mobile_pairing_owner import PairedPhone
from mobile_readonly_protocol import _DENIED
from server import Problem
import test_mobile_first_party_attachment_protocol as base


class ExactMobileResultTest(TestCase):
    setUp = base.BrowserAttachmentProofTest.setUp
    bound = base.BrowserAttachmentProofTest.bound
    request = base.BrowserAttachmentProofTest.request
    boot = base.BrowserAttachmentProofTest.boot
    token = base.BrowserAttachmentProofTest.token
    doc = staticmethod(base.BrowserAttachmentProofTest.doc)
    upload = base.BrowserAttachmentProofTest.upload
    grant = base.BrowserAttachmentProofTest.grant
    revoke = base.BrowserAttachmentProofTest.revoke

    def sharing(self, phone=None, **overrides):
        args = dict(thread_id=self.case.thread, task_id=self.task, expected=3, confirmed=True) | overrides
        return self.intake.grant_result(PairedPhone((phone or self.phone).device_id), **args)

    def stop_result(self, phone=None):
        return self.intake.revoke_result(PairedPhone((phone or self.phone).device_id),
            thread_id=self.case.thread, task_id=self.task, confirmed=True)

    def result_boot(self, **kwargs):
        return self.request(ATTACHMENT_RESULT_BOOTSTRAP_ROUTE, b"{}",
                            marker=ATTACHMENT_RESULT_BOOTSTRAP_HEADER, **kwargs)

    def result_proof(self):
        reply = self.result_boot()
        self.assertEqual(reply.status, 200)
        self.assertIn(("Cache-Control", "no-store"), reply.headers)
        payload = json.loads(reply.body)
        self.assertEqual(set(payload), {"result_proof", "result_scope", "view_scope", "expires_at"})
        return payload

    def result_read(self, result_proof, **kwargs):
        return self.request(ATTACHMENT_RESULT_READ_ROUTE, b"{}",
                   extra=((ATTACHMENT_RESULT_READ_HEADER, result_proof),), **kwargs)

    def finish(self, docs=None):
        self.grant()
        proof = self.token()["upload_proof"]
        for body in ([self.doc(i) for i in range(3)] if docs is None else docs):
            self.assertEqual(self.upload(proof, body).status, 200)
        self.case.finish(self.task)
        return proof

    def until_failed(self):
        end = monotonic() + 4
        while monotonic() < end:
            task = self.case.workbench.status(self.task)
            if task["state"] != "running" and task["state"] != "queued":
                self.assertEqual(task["state"], "failed")
                return
            sleep(.01)
        self.fail("The fixture never published the failure")

    def test_complete_needs_current_exact_native_result_decision(self):
        none = self.case.pair()
        self.assertIs(self.result_boot(), _DENIED)
        self.assertFalse(self.sharing())
        upload = self.finish()
        self.assertIs(self.result_boot(), _DENIED)
        self.assertFalse(self.sharing(none))
        self.assertFalse(self.sharing(confirmed=1))
        self.assertFalse(self.sharing(thread_id=self.case.other_thread))
        self.assertFalse(self.sharing(task_id=self.case.task()))
        self.assertFalse(self.sharing(expected=2))
        self.assertTrue(self.sharing())
        self.assertFalse(self.sharing())
        first = self.result_proof()
        self.assertIs(self.result_boot(phone=none), _DENIED)
        self.assertIs(self.result_read(first["result_proof"], phone=none), _DENIED)
        self.assertIs(self.result_read(first["result_proof"], protocol=self.bound()), _DENIED)
        self.assertIs(self.result_read(upload), _DENIED)
        self.assertIs(self.upload(first["result_proof"]), _DENIED)
        self.assertIs(self.result_read(first["result_scope"]), _DENIED)
        self.assertIs(self.result_read(first["result_proof"], replace={"Origin": "null"}), _DENIED)
        self.assertIs(self.result_read(first["result_proof"], method="GET"), _DENIED)
        self.assertIs(self.request(ATTACHMENT_RESULT_READ_ROUTE, b'{"task_id":"x"}',
                                   extra=((ATTACHMENT_RESULT_READ_HEADER, first["result_proof"]),)), _DENIED)

        answer = self.result_read(first["result_proof"])
        self.assertEqual(answer.status, 200)
        self.assertEqual(json.loads(answer.body), {"result_scope": first["result_scope"], "fields": [
            {"label": "编号", "value": "A001", "state": "found", "source": {"attachment": 1, "line": 1}},
            {"label": "负责人", "value": "甲", "state": "found", "source": {"attachment": 2, "line": 1}},
            {"label": "截止日期", "value": "周五", "state": "found", "source": {"attachment": 3, "line": 1}},
        ]})
        for secret in (self.phone.session_secret, self.phone.csrf_secret, self.phone.device_id, self.task,
                       self.case.thread, first["result_proof"], "第一份.txt", "附件2.log", "SHA"):
            self.assertNotIn(secret, json.dumps(json.loads(answer.body), ensure_ascii=False))
        self.assertEqual(self.result_read(first["result_proof"]), answer)
        self.assertEqual(self.case.count(self.task), (3, 1, 1, 1))
        self.assertEqual(self.case.app.history(self.case.thread), [])

    def test_incomplete_running_and_failed_batches_never_mint_result(self):
        self.grant()
        proof = self.token()["upload_proof"]
        self.assertEqual(self.upload(proof, self.doc(0)).status, 200)
        self.assertFalse(self.sharing())
        self.assertIs(self.result_boot(), _DENIED)
        work = self.case.workbench
        reading, release = Event(), Event()

        def rejected(*_args):
            reading.set()
            if not release.wait(3):
                raise AssertionError("fixture did not release the worker")
            raise Problem(500, "must-not-be-disclosed")

        with patch.object(work.core, "read_bytes", side_effect=rejected):
            try:
                for i in (1, 2):
                    self.assertEqual(self.upload(proof, self.doc(i)).status, 200)
                self.assertTrue(reading.wait(2))
                self.assertEqual(work.status(self.task)["state"], "running")
                self.assertFalse(self.sharing())
                self.assertIs(self.result_boot(), _DENIED)
            finally:
                release.set()
            self.until_failed()
        self.assertFalse(self.sharing())
        self.assertIs(self.result_boot(), _DENIED)
        self.assertEqual(self.case.count(self.task), (3, 1, 1, 1))
        with work.lock:
            self.assertEqual(work.db.execute("SELECT count(*) FROM workbench_mobile_literal_results").fetchone()[0], 0)

    def test_projection_that_fails_to_commit_cannot_publish_an_alert_of_success(self):
        work = self.case.workbench
        with work.lock:
            work.db.execute("""CREATE TRIGGER reject_fixture_projection
                BEFORE INSERT ON workbench_mobile_literal_results
                BEGIN SELECT RAISE(ABORT, 'isolated fixture'); END""")
        self.grant()
        proof = self.token()["upload_proof"]
        for i in range(3):
            self.assertEqual(self.upload(proof, self.doc(i)).status, 200)
        self.until_failed()
        self.assertTrue(work.worker.is_alive())
        self.assertFalse(self.sharing())
        with work.lock:
            result = work.db.execute("SELECT result FROM workbench_tasks WHERE id=?", (self.task,)).fetchone()
            self.assertIsNone(result[0])
            alert = work.db.execute("SELECT outcome FROM assistant_task_alerts WHERE task_id=?", (self.task,)).fetchone()
            self.assertEqual(alert[0], "failed")
            self.assertEqual(work.db.execute("SELECT count(*) FROM workbench_mobile_literal_results").fetchone()[0], 0)

    def test_native_revoke_between_result_read_and_publication_and_regrant_do_not_replay(self):
        self.finish()
        self.assertTrue(self.sharing())
        initial = self.result_proof()
        sections = []
        original = self.intake._section

        @contextmanager
        def revoke_in_gap():
            sections.append(1)
            if len(sections) == 2:
                self.assertTrue(self.stop_result())
            with original() as section:
                yield section

        with patch.object(self.intake, "_section", new=revoke_in_gap):
            self.assertIs(self.result_read(initial["result_proof"]), _DENIED)
        self.assertEqual(len(sections), 2)
        self.assertIs(self.result_boot(), _DENIED)
        self.assertTrue(self.sharing())
        later = self.result_proof()
        self.assertNotEqual(initial["result_scope"], later["result_scope"])
        self.assertEqual(initial["view_scope"], later["view_scope"])
        self.assertIs(self.result_read(initial["result_proof"]), _DENIED)
        self.assertEqual(self.result_read(later["result_proof"]).status, 200)
        self.assertTrue(self.revoke())  # underlying upload revoke invalidates this exact release, not desktop output
        self.assertIs(self.result_boot(), _DENIED)
        self.assertIs(self.result_read(later["result_proof"]), _DENIED)
        self.assertFalse(self.sharing())
        self.assertEqual(self.case.count(self.task), (3, 1, 1, 1))

    def test_proof_expires_in_45_seconds_without_renewing_session_idle(self):
        self.finish()
        sessions = self.case.workspace._sessions
        time = [sessions._read_clock()]

        def idle():
            with sessions._tx() as db:
                return db.execute("SELECT idle_expires_at FROM mobile_device WHERE device_id=?",
                                  (self.phone.device_id,)).fetchone()[0]

        with patch.object(sessions, "_now", side_effect=lambda: time[0]):
            before = idle()
            self.assertTrue(self.sharing())
            initial = self.result_proof()
            self.assertEqual(initial["expires_at"], time[0] + BROWSER_ATTACHMENT_PROOF_SECONDS)
            time[0] += 44
            self.assertEqual(self.result_read(initial["result_proof"]).status, 200)
            self.assertEqual(idle(), before)
            time[0] += 1
            self.assertIs(self.result_read(initial["result_proof"]), _DENIED)
            fresh = self.result_proof()
            self.assertEqual(initial["result_scope"], fresh["result_scope"])
            self.assertEqual(self.result_read(fresh["result_proof"]).status, 200)

    def test_thread_selection_revoke_is_permanent_for_the_original_result_generation(self):
        self.finish()
        self.assertTrue(self.sharing())
        initial = self.result_proof()
        workspace = self.case.workspace
        self.assertTrue(workspace.replace_status_scope(self.phone.device_id,
            thread_ids=frozenset({self.case.other_thread}), confirmed=True))
        self.assertIs(self.result_boot(), _DENIED)
        self.assertIs(self.result_read(initial["result_proof"]), _DENIED)
        self.assertTrue(workspace.replace_status_scope(self.phone.device_id,
            thread_ids=frozenset({self.case.thread}), confirmed=True))
        self.assertIs(self.result_boot(), _DENIED)
        self.assertFalse(self.sharing())
        self.assertEqual(self.case.count(self.task), (3, 1, 1, 1))

    def test_read_near_deadline_does_not_publish_after_expiry(self):
        self.finish()
        sessions = self.case.workspace._sessions
        time = [sessions._read_clock()]
        with patch.object(sessions, "_now", side_effect=lambda: time[0]):
            self.assertTrue(self.sharing())
            initial = self.result_proof()
            time[0] = initial["expires_at"] - 1
            actual = self.intake._read_completed_result

            def late(*args):
                rows = actual(*args)
                self.assertIsNotNone(rows)
                time[0] = initial["expires_at"]
                return rows

            with patch.object(self.intake, "_read_completed_result", new=late):
                self.assertIs(self.result_read(initial["result_proof"]), _DENIED)
            self.assertEqual(self.result_read(self.result_proof()["result_proof"]).status, 200)

    def test_withholds_unsafe_or_empty_values_and_precise_other_states(self):
        from base64 import b64encode
        self.task = self.case.task(instruction="查原文字段：地点、空值、负责人、遗漏、私有/字段")
        self.protocol = self.bound()
        lines = ("地点：/home/fixture/private.txt\n空值： \n负责人：甲\n私有/字段：保密\n",
                 "负责人：乙\n普通行：无关\n", "普通备注：不要暴露本行\n")
        docs = [self.doc(i, data=b64encode(line.encode()).decode()) for i, line in enumerate(lines)]
        self.finish(docs)
        self.assertTrue(self.sharing())
        answer = self.result_read(self.result_proof()["result_proof"])
        fields = json.loads(answer.body)["fields"]
        self.assertEqual([(e["label"], e["state"]) for e in fields], [
            ("地点", "not-shared"), ("空值", "not-shared"), ("负责人", "ambiguous"),
            ("遗漏", "missing"), ("字段 5", "not-shared")])
        self.assertTrue(all(row["value"] is row["source"] is None for row in fields))
        self.assertIn("private.txt", self.case.finish(self.task)["result"]["text"])
        self.assertNotIn(b"private", answer.body)
