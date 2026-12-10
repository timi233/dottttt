"""Exact mobile-source consent over the real local SQLite app, no network."""
import base64
from hashlib import sha256
from itertools import count
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from mobile_grants import MobileGrantStore
from mobile_sessions import MobileSessionStore
from mobile_source_preview import LocalMobileSourcePreview, MAX_TEXT_BYTES
from server import Workbench


SCOPE = "synthetic_attachment_scope"
ORIGINAL = "原件甲\r\n<em>作为原文，不是 HTML</em>\n"
SECOND = "同名但不同的合成附件乙"


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


class MobileSourcePreviewTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.local = Path(temp) / "local.sqlite"
        self.mobile = Path(temp) / "mobile.sqlite"
        self.assistant = AssistantStore(str(self.local))
        self.addCleanup(self.assistant.close)
        self.workbench = Workbench(self.local)
        self.addCleanup(self.workbench.close)
        self.entropy = count(1)
        self.now = 100
        self.sessions, self.grants, self.lane = self.open()
        self.a, self.b = self.device(), self.device()
        self.task = self.batch([b"\xef\xbb\xbf" + ORIGINAL.encode(), SECOND.encode()])
        self.other = self.batch([ORIGINAL.encode()])
        for device in (self.a, self.b):
            self.assertTrue(self.grants.replace(device.device_id, task_ids=frozenset({self.task, self.other})))

    def open(self):
        sessions = MobileSessionStore(self.mobile, SCOPE, now=lambda: self.now,
            entropy=lambda n: sha256(str(next(self.entropy)).encode()).digest()[:n])
        grants = MobileGrantStore(sessions)
        lane = LocalMobileSourcePreview(grants, assistant=self.assistant, workbench=self.workbench)
        return sessions, grants, lane

    def device(self):
        claim = self.sessions.claim_invite(self.sessions.new_invite())
        pending = self.sessions.pending_pair()
        self.assertTrue(self.sessions.approve_pair(pending.pair_id, pending.comparison_code))
        return self.sessions.redeem_claim(claim.claim_secret)

    def batch(self, contents):
        key = self.workbench.new({"instruction": "synthetic only", "expected": len(contents)})["batch_id"]
        for i, blob in enumerate(contents):
            self.workbench.upload(key, {"filename": "synthetic-same-name.txt", "event_id": f"synthetic-{i}",
                                        "data": base64.b64encode(blob).decode()})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.workbench.status(key)["state"] not in {"complete", "failed"}:
            time.sleep(.02)
        self.assertEqual(self.workbench.status(key)["state"], "complete")
        return key

    def show(self, device=None, task=None, index=0, origin=True, *, lane=None):
        return (self.lane if lane is None else lane).preview(
            (self.a if device is None else device).session_secret, self.task if task is None else task,
            index, trusted_origin=origin)

    def allow(self, index=0, text=ORIGINAL):
        self.assertTrue(self.lane.approve(self.a.device_id, self.task, index, digest(text), confirmed=True))

    def test_requires_confirmed_exact_source_not_just_task_status(self):
        with patch.object(self.workbench, "preview_source", side_effect=AssertionError) as read:
            self.assertIsNone(self.show())
            self.assertIsNone(self.show(self.b))
            read.assert_not_called()
        self.assertFalse(self.lane.approve(self.a.device_id, self.task, 0, digest(ORIGINAL)))
        self.assertFalse(self.lane.approve(self.a.device_id, self.task, 0, digest(SECOND), confirmed=True))
        self.assertFalse(self.lane.approve(self.a.device_id, self.task, 0, digest("\ufeff" + ORIGINAL), confirmed=True))
        self.allow()
        before = self.workbench.db.total_changes
        self.assertEqual(self.show(), {"text": ORIGINAL})
        self.assertEqual(self.workbench.db.total_changes, before)
        for other in (self.show(self.b), self.show(task=self.other), self.show(index=1),
                      self.show(index=0, origin=False), self.show(index="0"), self.show(index=False),
                      self.show(index=32), self.show(index="synthetic-same-name.txt")):
            self.assertIsNone(other)
        _, _, reopened = self.open()
        self.assertEqual(self.show(lane=reopened), {"text": ORIGINAL})

    def test_revocation_and_status_regrant_never_resurrect_old_consent(self):
        self.allow()
        self.allow(1, SECOND)
        self.assertTrue(self.lane.revoke(self.a.device_id, self.task, 0))
        self.assertIsNone(self.show())
        self.assertEqual(self.show(index=1), {"text": SECOND})
        self.assertTrue(self.grants.revoke(self.a.device_id))
        self.assertTrue(self.grants.replace(self.a.device_id, task_ids=frozenset({self.task})))
        self.assertEqual(self.now, 100)  # no elapsed time / timestamps to save us
        with patch.object(self.workbench, "preview_source", side_effect=AssertionError) as read:
            self.assertIsNone(self.show())
            self.assertIsNone(self.show(index=1))
            read.assert_not_called()
        self.allow()
        # Atomic replacement with the exact same task set also retires consent.
        self.assertTrue(self.grants.replace(self.a.device_id, task_ids=frozenset({self.task})))
        self.assertIsNone(self.show())
        self.allow()
        self.assertTrue(self.sessions.revoke(self.a.device_id))
        self.assertIsNone(self.show())
        with self.sessions._tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mobile_source_grant").fetchone()[0], 0)

    def test_new_valid_contents_and_current_desktop_manifest_are_not_old_consent(self):
        self.allow()
        changed = "已全部替换的文本，仍是 UTF-8"
        with self.workbench.lock:
            db = self.workbench.db
            result = json.loads(db.execute("SELECT result FROM workbench_tasks WHERE id=?",
                                           (self.task,)).fetchone()[0])
            result["files"][0]["sha256"] = digest(changed)
            db.execute("""UPDATE files SET content=?,digest=? WHERE seq=(
                         SELECT seq FROM files WHERE batch_id=? ORDER BY seq LIMIT 1)""",
                       (changed.encode(), digest(changed), self.task))
            db.execute("UPDATE workbench_tasks SET result=? WHERE id=?", (json.dumps(result), self.task))
        self.assertEqual(self.workbench.preview_source(self.task, 0), {"text": changed})
        self.assertIsNone(self.show())
        self.allow(text=changed)
        self.assertEqual(self.show(), {"text": changed})

    def test_large_text_other_workspace_non_local_batch_and_expired_session_deny(self):
        large = "文" * (MAX_TEXT_BYTES // 3 + 1)
        key = self.batch([large.encode()])
        self.assertTrue(self.grants.replace(self.a.device_id, task_ids=frozenset({key, self.task})))
        self.assertFalse(self.lane.approve(self.a.device_id, key, 0, digest(large), confirmed=True))
        self.assertIsNone(self.show(task=key))
        self.allow()
        # Eligibility is current, not derived just from task ID or prior grant.
        with self.workbench.lock:
            scope = self.workbench.db.execute("SELECT scope FROM batches WHERE id=?", (self.task,)).fetchone()[0]
            self.workbench.db.execute("INSERT INTO workbench_feishu_jobs VALUES(?,?)", (self.task, scope))
        self.assertEqual(self.workbench.preview_source(self.task, 0), {"text": ORIGINAL})
        self.assertIsNone(self.show())
        self.assertFalse(self.lane.approve(self.a.device_id, self.task, 0, digest(ORIGINAL), confirmed=True))
        with self.workbench.lock:
            self.workbench.db.execute("DELETE FROM workbench_feishu_jobs WHERE id=?", (self.task,))
        with self.assertRaises(ValueError):
            MobileSessionStore(self.mobile, "different_workspace", now=lambda: 100)
        self.now += 31 * 60
        self.assertIsNone(self.show())

    def test_stale_session_context_cannot_use_recycled_device_id(self):
        self.allow()
        saved = self.sessions.authorize_read(self.a.session_secret)
        self.assertTrue(self.sessions.revoke(self.a.device_id))
        with patch.object(self.sessions, "_random",
                          side_effect=lambda n: bytes.fromhex(self.a.device_id) if n == 16 else
                          sha256(str(next(self.entropy)).encode()).digest()[:n]):
            replacement = self.device()
        self.assertEqual(replacement.device_id, self.a.device_id)
        self.assertTrue(self.grants.replace(replacement.device_id, task_ids=frozenset({self.task})))
        self.assertIsNone(self.show(replacement))
        self.allow()
        self.assertEqual(self.show(replacement), {"text": ORIGINAL})
        with patch.object(self.sessions, "authorize_read", return_value=saved):
            self.assertIsNone(self.show())


if __name__ == "__main__":
    unittest.main()
