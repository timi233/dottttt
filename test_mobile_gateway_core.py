"""Integration of real local session state with synthetic bounded status readers."""
from hashlib import sha256
import itertools
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mobile_gateway_core import (MobileGrants, MobileStatus, MobileStatusBackend,
                                 dispatch_mobile_status)
from mobile_sessions import IDLE_SESSION_TTL_S, MobileSessionStore


SCOPE = "owner_scope_fixture"
THREAD_A, THREAD_B = "1" * 32, "2" * 32
TASK_A, TASK_B = "3" * 32, "4" * 32
PROPOSAL_A, PROPOSAL_B = "a" * 43, "b" * 43
OP_ID = "acde4321-dddd-4000-8aaa-bbbbccccdddd"
PRIVATE = "fixture raw backend value must not egress"


def task_row(task_id):
    return {"batch_id": task_id, "state": "complete", "ready": 1, "expected": 1,
            "result": {"mode": "offline", "text": PRIVATE},
            "files": [{"status": "ready", "filename": PRIVATE, "content": PRIVATE}],
            "private_note": PRIVATE}


class GatewayCoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = 100
        counter = itertools.count(1)
        self.sessions = MobileSessionStore(Path(tmp.name) / "mobile.fixture.sqlite", SCOPE,
                                           now=lambda: self.now,
                                           entropy=lambda n: sha256(str(next(counter)).encode()).digest()[:n])
        self.a, self.b = (self.pair() for _ in range(2))
        self.grants = {
            self.a.device_id: MobileGrants(SCOPE, self.a.device_id, frozenset({THREAD_A}),
                                          frozenset({TASK_A}), frozenset({PROPOSAL_A})),
            self.b.device_id: MobileGrants(SCOPE, self.b.device_id, frozenset({THREAD_B}),
                                          frozenset({TASK_B}), frozenset({PROPOSAL_B})),
        }
        self.calls = []
        self.resolutions = []

        def resolve(workspace, device):
            self.resolutions.append((workspace, device))
            return self.grants[device]
        self.resolve = resolve

        def dash(workspace, thread_ids, task_ids):
            self.calls.append(("dash", workspace, thread_ids, task_ids))
            # Simulate a sloppy trusted reader; the view still must not cross
            # scope or expose private fields from any raw result.
            return {"threads": [{"id": t, "title": PRIVATE} for t in (THREAD_A, THREAD_B)],
                    "alerts": [{"id": "task:" + t, "task_id": t, "outcome": "complete",
                                "state": "unread", "text": PRIVATE} for t in (TASK_A, TASK_B)],
                    "memory": [{"text": PRIVATE}]}

        def tasks(workspace, ids):
            self.calls.append(("tasks", workspace, ids))
            return {"tasks": [task_row(TASK_A), task_row(TASK_B)]}

        def task(workspace, uid):
            self.calls.append(("task", workspace, uid))
            return task_row(uid)

        def proposals(workspace, thread, proposal_ids):
            self.calls.append(("proposals", workspace, thread, proposal_ids))
            return {"proposals": [{"thread_id": t, "id": i, "kind": "reminder",
                                   "state": "pending", "payload": {"text": PRIVATE,
                                                                   "due_at": "2026-12-10T10:00:00Z"}}
                                  for t, i in ((THREAD_A, PROPOSAL_A), (THREAD_B, PROPOSAL_B))]}
        self.backend = MobileStatusBackend(dash, tasks, task, proposals)

    def pair(self):
        invite = self.sessions.new_invite()
        claim = self.sessions.claim_invite(invite)
        desktop = self.sessions.pending_pair()
        self.assertTrue(self.sessions.approve_pair(desktop.pair_id, desktop.comparison_code))
        return self.sessions.redeem_claim(claim.claim_secret)

    def get(self, device, target):
        return self.request(device.session_secret, "GET", target)

    def request(self, secret, method, target, body=b"", csrf=None, **kw):
        origin = kw.pop("origin_acceptable", True)
        return dispatch_mobile_status(self.sessions, self.resolve, self.backend, method, target, body,
                                      session_secret=secret, csrf_secret=csrf, origin_acceptable=origin, **kw)

    def test_two_paired_devices_cannot_cross_scopes_or_get_raw_records(self):
        for dev, thread, task, proposal, other_task in (
            (self.a, THREAD_A, TASK_A, PROPOSAL_A, TASK_B),
            (self.b, THREAD_B, TASK_B, PROPOSAL_B, TASK_A),
        ):
            start = len(self.calls)
            proj = self.get(dev, "/api/assistant")
            self.assertIs(type(proj), MobileStatus)
            self.assertEqual(proj.operation, "dashboard_projected")
            self.assertEqual(json.loads(proj.body), {"threads": [{"id": thread}], "alerts": [{
                "task_id": task, "outcome": "complete", "state": "unread"}]})
            self.assertEqual(json.loads(self.get(dev, "/api/tasks").body), {"tasks": [{
                "batch_id": task, "state": "complete", "ready": 1, "expected": 1}]})
            status = self.get(dev, f"/api/tasks/{task}")
            self.assertEqual(json.loads(status.body), {
                "batch_id": task, "state": "complete", "ready": 1, "expected": 1,
                "result": {"mode": "offline"}, "files": [{"index": 0, "status": "ready"}]})
            notices = self.get(dev, f"/api/assistant/threads/{thread}/proposals")
            self.assertEqual(json.loads(notices.body), {"proposals": [
                {"kind": "reminder", "state": "pending", "due_at": "2026-12-10T10:00:00+00:00"}]})
            self.assertIsNone(self.get(dev, f"/api/tasks/{other_task}"))
            other_thread = THREAD_B if thread == THREAD_A else THREAD_A
            self.assertIsNone(self.get(dev, f"/api/assistant/threads/{other_thread}/proposals"))
            self.assertEqual(self.calls[start:], [
                ("dash", SCOPE, frozenset({thread}), frozenset({task})),
                ("tasks", SCOPE, frozenset({task})),
                ("task", SCOPE, task),
                ("proposals", SCOPE, thread, frozenset({proposal})),
            ])
            self.assertEqual(self.resolutions[-6:], [(SCOPE, dev.device_id)] * 6)
            for response in (proj, status, notices):
                self.assertNotIn(PRIVATE.encode(), response.body)
                self.assertNotIn(proposal.encode(), response.body)
                self.assertNotIn(dev.session_secret.encode(), response.body)

    def test_fake_expired_wrong_origin_and_wrong_csrf_never_resolve_or_read(self):
        self.assertIsNone(self.request("x" * 43, "GET", "/api/tasks"))
        self.assertIsNone(self.request(self.a.session_secret, "GET", "/api/tasks", origin_acceptable=False))
        actions = f"/api/assistant/threads/{THREAD_A}/turns"
        payload = json.dumps({"id": OP_ID, "text": "synthetic"}).encode()
        self.assertIsNone(self.request(self.a.session_secret, "POST", actions, payload,
                                       csrf=self.b.csrf_secret, content_type="application/json"))
        self.now += IDLE_SESSION_TTL_S
        self.assertIsNone(self.get(self.a, "/api/tasks"))
        self.assertFalse(self.resolutions)
        self.assertFalse(self.calls)

    def test_no_write_or_other_read_even_with_valid_session_and_csrf(self):
        for target in ("/", "/assistant", "/api/config", f"/api/tasks/{TASK_A}/result.md",
                       f"/api/assistant/threads/{THREAD_A}", "/api/tasks?workspace=x"):
            self.assertIsNone(self.get(self.a, target))
        self.assertIsNone(self.request(self.a.session_secret, "POST", "/api/tasks",
                                       b'{"instruction":"synthetic"}',
                                       csrf=self.a.csrf_secret, content_type="application/json"))
        self.assertIsNone(self.request(self.a.session_secret, "POST", f"/api/tasks/{TASK_A}/sources/0",
                                       b"{}", csrf=self.a.csrf_secret, content_type="application/json"))
        self.assertFalse(self.resolutions)
        self.assertFalse(self.calls)

    def test_revocation_next_request_denied_other_device_keeps_scope(self):
        self.assertIsNotNone(self.get(self.a, f"/api/tasks/{TASK_A}"))
        self.calls.clear()
        self.resolutions.clear()
        self.assertTrue(self.sessions.revoke(self.a.device_id))
        self.assertIsNone(self.get(self.a, "/api/assistant"))
        self.assertFalse(self.calls)
        self.assertFalse(self.resolutions)
        self.assertIsNotNone(self.get(self.b, f"/api/tasks/{TASK_B}"))
        self.assertEqual(self.resolutions, [(SCOPE, self.b.device_id)])

    def test_reject_unbound_grants_before_any_read(self):
        original = self.grants[self.a.device_id]
        for not_bound in (
            self.grants[self.b.device_id],
            MobileGrants("other", self.a.device_id, task_ids=original.task_ids),
            MobileGrants(SCOPE, self.a.device_id, task_ids={TASK_A}),
        ):
            self.grants[self.a.device_id] = not_bound
            self.assertIsNone(self.get(self.a, "/api/assistant"))
        self.assertFalse(self.calls)

    def test_wrong_row_for_exact_task_and_backend_error_are_never_egress(self):
        original = self.backend
        self.grants[self.a.device_id] = MobileGrants(SCOPE, self.a.device_id,
                                                    task_ids=frozenset({TASK_A, TASK_B}))
        self.backend = MobileStatusBackend(original.dashboard, original.tasks,
                                           lambda _ws, _tid: task_row(TASK_B), original.proposals)
        self.assertIsNone(self.get(self.a, f"/api/tasks/{TASK_A}"))

        def fail(*_):
            raise RuntimeError(PRIVATE)

        self.backend = MobileStatusBackend(fail, fail, fail, fail)
        self.assertIsNone(self.get(self.a, "/api/assistant"))


if __name__ == "__main__":
    unittest.main()
