import copy
import json
import unittest

from mobile_projection import (
    MAX_PROPOSALS, MAX_ROWS, MAX_SCAN, MobileProjectionScope, dashboard_projected,
    proposals_projected, task_projected, tasks_projected,
)


A = "a" * 32
B = "b" * 32
C = "c" * 32
D = "d" * 32
P = "X" * 43
Q = "Y" * 43
SECRET = r"sample-not-a-key sk-private /mnt/owner xxxxx C:\private\file"
REMOTE = "om_fictional_external"
CHECK = "7" * 64
SCOPE = MobileProjectionScope(
    session_verified=True, thread_ids=frozenset({A, B}),
    task_ids=frozenset({A, C}), proposal_ids=frozenset({P, Q}),
)


def task(key=A, **changes):
    return {
        "batch_id": key, "state": "complete", "ready": 2, "expected": 3,
        "instruction": SECRET, "files": [
            {"event_id": REMOTE, "filename": SECRET, "sha256": CHECK, "status": "ready"},
            {"status": SECRET},
            {"event_id": REMOTE, "status": "failed", "absolute_path": SECRET},
        ], "result": {"mode": "offline", "text": SECRET, "files": [{"file_key": REMOTE}]},
        "error": SECRET, "source": "feishu", "scope": REMOTE, **changes,
    }


def proposal(uid=P, thread=A, **changes):
    return {
        "id": uid, "thread_id": thread, "message_id": REMOTE, "state": "pending",
        "kind": "reminder", "payload": {"text": SECRET, "due_at": "2026-12-10T08:14:22.100000+00:00",
                                        "next_step": SECRET}, "preview_local_time": SECRET,
        "receipt": None, "nonce": SECRET, **changes,
    }


class MobileProjectionTests(unittest.TestCase):
    def assert_no_leak(self, value):
        found = json.dumps(value)
        for word in (SECRET, "sk-private", REMOTE, CHECK, "absolute_path", "path", "receipt",
                     "actions", "drafts", "file_watch", "scope", "approve", P, Q):
            self.assertNotIn(word, found)

    def test_absent_false_and_untrusted_scope_fail_closed(self):
        functions = (
            (dashboard_projected, {"threads": [{"id": A}], "actions": [SECRET]}, {}),
            (tasks_projected, {"tasks": [task()]}, {}),
            (task_projected, task(), {"task_id": A}),
            (proposals_projected, {"proposals": [proposal()]}, {"thread_id": A}),
        )
        for fn, raw, args in functions:
            for scope in (None, {"session_verified": True}, MobileProjectionScope(),
                          MobileProjectionScope(session_verified=1),
                          MobileProjectionScope(True, task_ids={A}),
                          MobileProjectionScope(True, task_ids=frozenset({REMOTE})),
                          MobileProjectionScope(True, task_ids=frozenset(f"{i:032x}"
                                                                         for i in range(MAX_SCAN + 1)))):
                with self.subTest(projector=fn.__name__, scope=type(scope)):
                    self.assertIsNone(fn(raw, scope=scope, **args))
            for raw_data in (None, [], SECRET):
                self.assertIsNone(fn(raw_data, scope=SCOPE, **args))

    def test_dashboard_scopes_rows_and_whitelists_task_alerts(self):
        raw = {
            "threads": [{"id": B, "title": SECRET, "created_at": SECRET}, {"id": D},
                        {"id": B}, {"id": REMOTE}, {"id": [A]}],
            "alerts": [
                {"id": "task:" + A, "task_id": A, "state": "unread", "outcome": "complete",
                 "text": SECRET, "next": REMOTE},
                {"id": "task:" + A, "task_id": A, "state": "unread", "outcome": "complete"},
                {"id": "task:" + D, "task_id": D, "state": "unread", "outcome": "failed"},
                {"id": "task:" + C, "task_id": C, "state": "unread", "outcome": "complete",
                 "kind": "file-watch", "rule_id": REMOTE},
                {"id": REMOTE, "task_id": C, "state": "unread", "outcome": "complete"},
                {"id": "task:" + C, "task_id": C, "state": "dismissed", "outcome": "complete"},
                {"id": REMOTE, "state": "unread", "text": SECRET},
            ],
            "memory": [SECRET], "reminders": [SECRET], "actions": [SECRET],
            "drafts": [SECRET], "file_watch": {"path": SECRET},
        }
        original = copy.deepcopy(raw)
        view = dashboard_projected(raw, scope=SCOPE)
        self.assertEqual(view, {"threads": [{"id": B}],
                               "alerts": [{"task_id": A, "outcome": "complete", "state": "unread"}]})
        self.assertEqual(raw, original)
        self.assert_no_leak(view)
        self.assertEqual(dashboard_projected(raw, scope=MobileProjectionScope(True)),
                         {"threads": [], "alerts": []})

    def test_task_list_validation_and_individual_exact_binding(self):
        raw = {"tasks": [task(), task(B), task(), task(C, state="collected"),
                         task(C, state="queued", expected=1, ready=4), task(REMOTE)]}
        result = tasks_projected(raw, scope=SCOPE)
        self.assertEqual(result, {"tasks": [
            {"batch_id": A, "state": "complete", "ready": 2, "expected": 3},
            {"batch_id": C, "state": "queued", "expected": 1},
        ]})
        self.assert_no_leak(result)
        # C is also authorized, but a plan for C may not project A's response.
        for key in (None, B, C, REMOTE, A.upper(), "/" + A):
            self.assertIsNone(task_projected(task(A), task_id=key, scope=SCOPE))
        only_a = task_projected(task(), task_id=A, scope=SCOPE)
        self.assertEqual(only_a, {"batch_id": A, "state": "complete", "ready": 2, "expected": 3,
                                  "result": {"mode": "offline"}, "files": [
                                      {"index": 0, "status": "ready"},
                                      {"index": 2, "status": "failed"},
                                  ]})
        self.assert_no_leak(only_a)
        unusual = task(files=[{}] * 33, result={"mode": SECRET}, ready=True, expected=4.)
        self.assertEqual(task_projected(unusual, task_id=A, scope=SCOPE),
                         {"batch_id": A, "state": "complete"})
        self.assertNotIn("result", task_projected(task(state="running"), task_id=A, scope=SCOPE))

    def test_proposal_status_has_two_independent_authorization_checks(self):
        raw = {"proposals": [
            proposal(thread=B),  # That thread is allowed but not the dispatch target.
            proposal(uid="Z" * 43),  # Authorized thread alone is insufficient.
            proposal(state="approved", receipt={"id": SECRET}),
            proposal(receipt={"id": SECRET}),  # Malformed pending-with-receipt.
            proposal(kind="dangerous_unknown"),
            proposal(),
            proposal(),  # Repeated backend row is counted once.
            proposal(uid=Q, state="expired", kind="followup", payload={"due_at": "2026-02-30T08:14:22Z"}),
        ], "drafts": [SECRET]}
        self.assertEqual(proposals_projected(raw, thread_id=A, scope=SCOPE), {"proposals": [
            {"kind": "reminder", "state": "pending", "due_at": "2026-12-10T08:14:22+00:00"},
            {"kind": "followup", "state": "expired"},
        ]})
        self.assertEqual(proposals_projected(raw, thread_id=B, scope=SCOPE),
                         {"proposals": [{"kind": "reminder", "state": "pending",
                                         "due_at": "2026-12-10T08:14:22+00:00"}]})
        self.assertIsNone(proposals_projected(raw, thread_id=D, scope=SCOPE))
        self.assert_no_leak(proposals_projected(raw, thread_id=A, scope=SCOPE))
        self.assertEqual(proposals_projected(raw, thread_id=A,
                                             scope=MobileProjectionScope(True, thread_ids=frozenset({A}))),
                         {"proposals": []})

    def test_limits_and_noncoercion(self):
        ids = [f"{i:032x}" for i in range(MAX_ROWS + 3)]
        scope = MobileProjectionScope(True, frozenset(ids), frozenset(ids))
        self.assertEqual(len(tasks_projected({"tasks": [task(i) for i in ids]}, scope=scope)["tasks"]),
                         MAX_ROWS)
        self.assertEqual(len(dashboard_projected({"threads": [{"id": i} for i in ids]},
                                                 scope=scope)["threads"]), MAX_ROWS)
        self.assertEqual(tasks_projected({"tasks": [None] * MAX_SCAN + [task()]}, scope=SCOPE),
                         {"tasks": []})
        keys = [f"{i:043d}" for i in range(MAX_PROPOSALS + 7)]
        scope = MobileProjectionScope(True, thread_ids=frozenset({A}), proposal_ids=frozenset(keys))
        self.assertEqual(len(proposals_projected({"proposals": [proposal(uid=i) for i in keys]},
                                                 thread_id=A, scope=scope)["proposals"]), MAX_PROPOSALS)
        raw = {"threads": {"id": A}, "alerts": (), "tasks": {"batch_id": A}, "proposals": "[]" }
        self.assertEqual(dashboard_projected(raw, scope=SCOPE), {})
        self.assertEqual(tasks_projected(raw, scope=SCOPE), {})
        self.assertEqual(proposals_projected(raw, scope=SCOPE, thread_id=A), {})


if __name__ == "__main__":
    unittest.main()
