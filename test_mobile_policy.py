"""Deterministic offline tests; no service, sockets, or credentials."""
import base64
import json
import unittest

from mobile_policy import MAX_BODY_BYTES, MAX_FILE_BYTES, MobilePlan, plan_request


THREAD = "1" * 32
TASK = "2" * 32
OP = "acde4321-dddd-4000-8aaa-bbbbccccdddd"


class TestMobilePolicy(unittest.TestCase):
    def call(self, method, path, payload=None, **kwargs):
        state = {"session_verified": True, "origin_acceptable": True, "csrf_verified": True,
                 "content_type": "application/json",
                 "thread_allowed": lambda context_id: context_id == THREAD,
                 "task_allowed": lambda context_id: context_id == TASK}
        state.update(kwargs)
        raw = b"" if payload is None else payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return plan_request(method, path, raw, **state)

    def test_defaults_deny_and_auth_flags_are_strict_booleans(self):
        self.assertIsNone(plan_request("GET", "/assistant"))
        for kwargs in ({"session_verified": False}, {"session_verified": 1},
                       {"origin_acceptable": False}):
            self.assertIsNone(self.call("GET", "/api/tasks", **kwargs))
        for kwargs in ({"csrf_verified": False}, {"csrf_verified": 1},
                       {"content_type": "text/plain"}, {"content_type": None}):
            self.assertIsNone(self.call("POST", "/api/tasks", {"instruction": "整理"}, **kwargs))

    def test_read_routes_yield_named_projected_ops(self):
        expected = {"/": "page_tasks", "/assistant": "page_assistant",
                    "/api/assistant": "dashboard_projected", "/api/tasks": "tasks_projected"}
        for route, operation in expected.items():
            self.assertEqual(self.call("GET", route), MobilePlan(operation))
        self.assertEqual(self.call("GET", f"/api/assistant/threads/{THREAD}/turns"),
                         MobilePlan("thread_turns", THREAD))
        self.assertEqual(self.call("GET", f"/api/tasks/{TASK}/result.md"),
                         MobilePlan("task_download", TASK))
        self.assertIsNone(self.call("GET", "/assistant", b"{}"))

    def test_writes_use_fixed_route_and_body(self):
        cases = [
            ("/api/assistant/threads", {"title": "试用"}, "thread_new"),
            (f"/api/assistant/threads/{THREAD}/turns", {"id": OP, "text": "看看周报"}, "thread_send"),
            (f"/api/assistant/threads/{THREAD}/turns",
             {"id": OP, "retry": True, "expected_attempts": 2}, "thread_send"),
            (f"/api/assistant/threads/{THREAD}/proposals",
             {"text": "十分钟后提醒我", "timezone": "Asia/Shanghai"}, "proposal_preview"),
            ("/api/tasks", {"instruction": "整理", "expected": 2}, "task_new"),
            (f"/api/tasks/{TASK}/files", {"event_id": OP, "filename": "周报.txt", "data": "YQ=="}, "task_file"),
            (f"/api/tasks/{TASK}/start", {}, "task_start"),
            (f"/api/tasks/{TASK}/sources/0", {}, "task_source"),
        ]
        for path, body, operation in cases:
            with self.subTest(operation=operation):
                plan = self.call("POST", path, body)
                self.assertEqual(plan.operation, operation)
                self.assertEqual(json.loads(plan.json_body), body)
        self.assertEqual(self.call("POST", f"/api/tasks/{TASK}/sources/31", {}).source_index, 31)
        self.assertIsNone(self.call("POST", f"/api/tasks/{TASK}/sources/32", {}))

    def test_object_check_including_reads_is_mandatory(self):
        self.assertIsNone(plan_request("GET", f"/api/tasks/{TASK}/result.md",
                                       session_verified=True, origin_acceptable=True))
        self.assertIsNone(self.call("GET", f"/api/tasks/{TASK}/result.md", task_allowed=lambda _: 1))
        self.assertIsNone(self.call("GET", f"/api/tasks/{THREAD}/result.md"))
        self.assertIsNone(self.call("GET", f"/api/assistant/threads/{TASK}"))
        self.assertIsNone(self.call("POST", f"/api/tasks/{THREAD}/sources/0", {}))

    def test_deny_noncanonical_synthetic_targets_and_methods(self):
        for method in ("get", "DELETE", "HEAD", "PUT", "TRACE"):
            self.assertIsNone(self.call(method, "/api/tasks"))
        for path in ("assistant", "//assistant", "/%61ssistant", "/assistant/",
                     "/assistant?profile=B", "/assistant#section", "/assistant\n",
                     "/api/../assistant", "/api/./assistant", "/api\\tasks",
                     "https://fixture.invalid/assistant", "/Ａssistant",
                     f"/api/tasks/{TASK}/sources/01"):
            with self.subTest(target=path):
                self.assertIsNone(self.call("GET", path))
        self.assertIsNone(self.call("GET", f"/api/tasks/{TASK}/sources/0"))

    def test_no_desktop_side_effect_routes_or_approval_payloads(self):
        for path in ("/api/assistant/actions", "/api/assistant/file-watch",
                     "/api/assistant/memory", "/api/assistant/drafts",
                     "/api/assistant/reminders", "/api/assistant/followups",
                     "/api/assistant/artifacts/" + OP, "/api/feishu"):
            self.assertIsNone(self.call("GET", path))
            self.assertIsNone(self.call("POST", path, {}))
        path = f"/api/assistant/threads/{THREAD}/proposals"
        self.assertIsNone(self.call("POST", path, {"id": OP, "decision": "approve"}))
        self.assertIsNone(self.call("POST", path, {"text": "提醒", "timezone": "UTC", "decision": "approve"}))

    def test_body_is_strict_size_type_and_unique_json_fields(self):
        for body in (
            b'{"instruction":"a","instruction":"b"}', b'{"instruction":"a","expected":NaN}',
            b'{"instruction":"a","expected":true}', b'{"instruction":"a","expected":0}',
            b'{"instruction":"a","unexpected":"b"}', b'{"instruction":"\\ud800"}',
            b'{"instruction":"\xff"}', b'["a"]', b" " * (MAX_BODY_BYTES + 1),
            b" " * (64 * 1024) + b'{"instruction":"x"}',
        ):
            self.assertIsNone(self.call("POST", "/api/tasks", body))
        self.assertIsNone(self.call("POST", f"/api/tasks/{TASK}/start", {"instruction": "replace"}))
        self.assertIsNone(self.call("POST", f"/api/tasks/{TASK}/sources/0", {"index": 1}))

    def test_attachment_requires_safe_basename_exact_binary_bound_and_text(self):
        path = f"/api/tasks/{TASK}/files"
        def upload(name, raw):
            return self.call("POST", path,
                             {"event_id": OP, "filename": name, "data": base64.b64encode(raw).decode()})
        self.assertIsNotNone(upload("日报.txt", b"a" * MAX_FILE_BYTES))
        self.assertIsNone(upload("日报.txt", b"a" * (MAX_FILE_BYTES + 1)))
        self.assertIsNone(upload("日报.txt", b"\x00"))
        self.assertIsNone(upload("日报.txt", b"\xff"))
        for name in ("../x.txt", "dir/x.md", "dir\\x.txt", "x:stream.txt", "x.png", "x\n.txt"):
            self.assertIsNone(upload(name, b"text"))


if __name__ == "__main__":
    unittest.main()
