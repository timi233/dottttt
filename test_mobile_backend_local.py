"""Synthetic one-workspace stores, two separately paired device scopes."""
from datetime import datetime, timezone
from hashlib import sha256
from itertools import count
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from mobile_backend_local import bind_local_status_backend
from mobile_gateway_core import MobileGrants, dispatch_mobile_status
from mobile_sessions import MobileSessionStore
from server import Workbench


PRIVATE = "PRIVATE synthetic fixture text is never projected"
SCOPE = "local_owner_fixture"
WHEN = datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc)


class MobileLocalBackendTests(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.db = Path(d.name) / "workspace.fixture.sqlite"
        self.owner = AssistantStore(str(self.db))
        self.addCleanup(self.owner.close)
        self.workbench = Workbench(self.db)
        self.addCleanup(self.workbench.close)
        self.backend = self.bind(self.owner)
        numbers = count()
        self.sessions = MobileSessionStore(Path(d.name) / "sessions.fixture.sqlite", SCOPE,
                                           now=lambda: 100,
                                           entropy=lambda n: sha256(str(next(numbers)).encode()).digest()[:n])
        self.grants = {}

    def bind(self, assistant):
        return bind_local_status_backend(workspace_scope=SCOPE, assistant=assistant,
                                         workbench=self.workbench, project_now=lambda: WHEN)

    def fixture(self):
        thread = self.owner.new_thread(PRIVATE)["id"]
        # Caller/managers hold these grants; they are never body fields.
        with patch("assistant_store.utc", return_value=WHEN.isoformat(timespec="microseconds")):
            note = self.owner.append(thread, "user", "十分钟后提醒我核对" + PRIVATE)
        proposal = self.owner.create_proposal(thread, note["id"], tz=timezone.utc, now=WHEN)["proposal"]["id"]
        task = self.workbench.new({"instruction": PRIVATE, "expected": None})["batch_id"]
        self.workbench.upload(task, {"event_id": "synthetic", "filename": PRIVATE + ".txt", "data": "YQ=="})
        with self.workbench.lock:
            self.workbench.db.execute("UPDATE workbench_tasks SET outcome='running' WHERE id=?", (task,))
            self.workbench.db.execute("UPDATE workbench_tasks SET outcome='complete' WHERE id=?", (task,))
        invite = self.sessions.new_invite()
        claim = self.sessions.claim_invite(invite)
        pending = self.sessions.pending_pair()
        self.sessions.approve_pair(pending.pair_id, pending.comparison_code)
        cred = self.sessions.redeem_claim(claim.claim_secret)
        self.grants[cred.device_id] = MobileGrants(SCOPE, cred.device_id, frozenset({thread}),
                                                   frozenset({task}), frozenset({proposal}))
        return cred, thread, task

    def read(self, session, path):
        result = dispatch_mobile_status(self.sessions, lambda scope, dev: self.grants[dev],
                                        self.backend, "GET", path,
                                        session_secret=session.session_secret, origin_acceptable=True)
        if result is None:
            return None
        self.assertNotIn(PRIVATE.encode(), result.body)
        return json.loads(result.body)

    def test_actual_store_rows_are_isolated_and_only_safe_columns_leave(self):
        a, b = self.fixture(), self.fixture()
        for (cred, thread, task), (_, other_thread, other_task) in ((a, b), (b, a)):
            self.assertEqual(self.read(cred, "/api/assistant"), {"threads": [{"id": thread}],
                "alerts": [{"task_id": task, "outcome": "complete", "state": "unread"}]})
            status = {"batch_id": task, "state": "complete", "ready": 1}
            self.assertEqual(self.read(cred, "/api/tasks"), {"tasks": [status]})
            self.assertEqual(self.read(cred, f"/api/tasks/{task}"),
                             {**status, "files": [{"index": 0, "status": "ready"}]})
            self.assertEqual(self.read(cred, f"/api/assistant/threads/{thread}/proposals"),
                             {"proposals": [{"kind": "reminder", "state": "pending",
                                             "due_at": "2026-12-10T16:10:00+00:00"}]})
            self.assertIsNone(self.read(cred, f"/api/tasks/{other_task}"))
            self.assertIsNone(self.read(cred, f"/api/assistant/threads/{other_thread}/proposals"))

    def test_same_live_database_with_different_path_spelling_binds(self):
        path_component = self.db.parent / "path_fixture"
        path_component.mkdir()
        alias = str(path_component / ".." / self.db.name)
        self.assertNotEqual(os.path.normcase(alias), os.path.normcase(str(self.db)))
        # Exercise the live binding with equivalent raw filename spellings,
        # independently of whether this SQLite build normalizes them first.
        with patch("mobile_backend_local._main_database", side_effect=[alias, str(self.db)]):
            self.backend = self.bind(self.owner)
        cred, _, task = self.fixture()
        self.assertEqual(self.read(cred, f"/api/tasks/{task}")["batch_id"], task)

    def test_anonymous_database_and_distinct_hard_link_name_do_not_bind(self):
        anonymous = AssistantStore(":memory:")
        self.addCleanup(anonymous.close)
        with self.assertRaisesRegex(ValueError, "same workspace"):
            self.bind(anonymous)
        hard_link = self.db.with_name("sidecar-name.fixture.sqlite")
        try:
            os.link(self.db, hard_link)
        except OSError as e:
            self.skipTest(f"Hard links unavailable in test temporary directory: {e.winerror if os.name == 'nt' else e.errno}")
        self.assertTrue(hard_link.samefile(self.db))
        with patch("mobile_backend_local._main_database", side_effect=[str(hard_link), str(self.db)]):
            with self.assertRaisesRegex(ValueError, "same workspace"):
                self.bind(self.owner)

    def test_wrong_database_workspace_or_batch_scope_fails_closed(self):
        other = AssistantStore(str(self.db.with_name("other.sqlite")))
        self.addCleanup(other.close)
        with self.assertRaisesRegex(ValueError, "same workspace"):
            self.bind(other)
        cred, _, task = self.fixture()
        self.assertIsNone(self.backend.task("other_scope", task))
        with self.workbench.lock:
            self.workbench.db.execute("UPDATE batches SET scope=? WHERE id=?", ("[]", task))
        self.assertIsNone(self.read(cred, f"/api/tasks/{task}"))
        self.assertEqual(self.read(cred, "/api/tasks"), {"tasks": []})

    def test_feishu_batch_and_over_limit_local_files_do_not_surface(self):
        a, _, first = self.fixture()
        b, _, second = self.fixture()
        with self.workbench.lock:
            db = self.workbench.db
            db.execute("INSERT INTO workbench_feishu_jobs (id,scope) VALUES (?,?)", (first, "synthetic_import"))
            scope = db.execute("SELECT scope FROM batches WHERE id=?", (second,)).fetchone()[0]
            for i in range(32):  # deliberately over the local maximum of 32 total
                db.execute("""INSERT INTO files (scope,event_id,batch_id,filename,digest,content)
                              VALUES (?,?,?,?,?,?)""",
                           (scope, str(i), second, PRIVATE, "d" * 64, b"fixture"))
        self.assertIsNone(self.read(a, f"/api/tasks/{first}"))
        self.assertEqual(self.read(a, "/api/assistant")["alerts"], [])
        self.assertIsNone(self.read(b, f"/api/tasks/{second}"))
        self.assertEqual(self.read(b, "/api/tasks"), {"tasks": []})


if __name__ == "__main__":
    unittest.main()
