"""Python's authentic mobile projections exercise the browser ES module in Node.

No network, user devices, external credentials, or genuine data. The real
projection is called with two different synthetic scopes, not a made-up JSON
success response. The browser transport still must authenticate independently.
"""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from mobile_projection import (
    MobileProjectionScope, dashboard_projected, task_projected, tasks_projected,
)

NODE = shutil.which("node")
A, B, THREAD = "a" * 32, "b" * 32, "c" * 32
PRIVATE = "合成正文和路径不得进入手机状态"
NODE_SCRIPT = r"""
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";

const {source, groups, scenario} = JSON.parse(readFileSync(0, "utf8"));
const {createMobileStatusViewAdapter} = await import(
  "data:text/javascript;base64," + Buffer.from(source).toString("base64")
);
const {a, b, empty, A, B} = groups;
const closed = {connection: "disconnected", task: null};
const readyA = {connection: "ready", task: {state: "complete", received: 1, expected: 2}};
const readyB = {connection: "ready", task: {state: "running", received: 0, expected: null}};
const app = createMobileStatusViewAdapter();
const apply = (id, replies) => app.commit(app.begin(id), replies);

switch (scenario) {
  case "authorized":
    assert.deepEqual(app.getView(), closed);
    assert.deepEqual(apply(A, a), readyA);
    assert(Object.isFrozen(app.getView()) && Object.isFrozen(app.getView().task));
    assert.deepEqual(apply(B, b), readyB);
    break;
  case "empty":
    assert.deepEqual(apply(null, empty), {connection: "ready", task: null});
    assert.deepEqual(apply(null, a), closed);
    assert.deepEqual(apply(A, empty), closed);
    assert.deepEqual(apply(A, { ...a, tasks: empty.tasks }), closed);
    break;
  case "wrong":
    assert.deepEqual(apply(A, { ...a, detail: b.detail }), closed);
    assert.deepEqual(apply(B, a), closed);
    assert.deepEqual(apply(A, { ...a, tasks: a.dashboard }), closed);
    assert.deepEqual(apply(A, { ...a, detail: { ...a.detail, operation: "tasks_projected" } }), closed);
    break;
  case "denial":
    assert.deepEqual(apply(A, a), readyA);
    const pending = app.begin(A);
    assert.deepEqual(app.getView(), closed);
    assert.deepEqual(app.commit(pending, { ...a, detail: { ...a.detail, status: 403 } }), closed);
    assert.deepEqual(app.commit(pending, a), closed);
    assert.deepEqual(apply(A, { ...a, dashboard: { ...a.dashboard, status: 401 } }), closed);
    assert.deepEqual(apply(A, { ...a, tasks: null }), closed);
    break;
  case "stale":
    const old = app.begin(A);
    const fresh = app.begin(B);
    assert.deepEqual(app.commit(old, a), closed);
    assert.deepEqual(app.commit(fresh, b), readyB);
    assert.deepEqual(app.commit(old, a), readyB);
    const pendingLogout = app.begin(A);
    app.disconnect();
    assert.deepEqual(app.getView(), closed);
    assert.deepEqual(app.commit(pendingLogout, a), closed);
    app.disconnect();
    assert.equal(app.begin(A.slice(1) + "\n"), null);
    assert.deepEqual(app.commit(null, a), closed);
    break;
  case "malformed":
    const changes = [
      x => x.detail.body.filename = "not a projected field",
      x => x.detail.body.ready = 3,
      x => x.detail.body.state = "constructor",
      x => delete x.detail.body.ready,
      x => x.detail.body.files[0].index = -1,
      x => x.detail.body.files.push(x.detail.body.files[0]),
      x => x.detail.body.result.text = "not a projected field",
      x => x.tasks.body.tasks.push(x.tasks.body.tasks[0]),
      x => x.tasks.body.tasks = Array(65).fill(x.tasks.body.tasks[0]),
      x => x.dashboard.body.alerts[0].state = "dismissed",
      x => x.dashboard.body.threads[0].title = "not a projected field",
      x => Object.defineProperty(x.detail.body, "ready", {get() { throw Error("no getter"); }}),
    ];
    for (const change of changes) {
      const malformed = structuredClone(a);
      change(malformed);
      assert.deepEqual(apply(A, malformed), closed);
    }
    break;
  default: throw Error("unknown test case");
}
"""


def envelope(operation, body):
    return {"status": 200, "operation": operation, "body": body}


def group(scope, task_id):
    dashboard = {
        "threads": [{"id": THREAD, "title": PRIVATE}],
        "alerts": [{"id": "task:" + A, "task_id": A, "outcome": "complete",
                    "state": "unread", "text": PRIVATE}],
    }
    items = {
        A: {"batch_id": A, "state": "complete", "ready": 1, "expected": 2,
            "files": [{"status": "ready", "filename": PRIVATE}],
            "result": {"mode": "offline", "body": PRIVATE}},
        B: {"batch_id": B, "state": "running", "ready": 0,
            "files": [], "path": PRIVATE},
    }
    return {
        "dashboard": envelope("dashboard_projected", dashboard_projected(dashboard, scope=scope)),
        "tasks": envelope("tasks_projected", tasks_projected({"tasks": list(items.values())}, scope=scope)),
        "detail": (None if task_id is None else envelope(
            "task_projected", task_projected(items[task_id], task_id=task_id, scope=scope))),
    }


@unittest.skipUnless(NODE, "Node.js is required to exercise the browser ES module")
class MobileStatusViewAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = Path(__file__).with_name("mobile_status_view_adapter.mjs").read_text(encoding="utf-8")
        cls.groups = {"a": group(MobileProjectionScope(True, frozenset({THREAD}),
                                                       frozenset({A})), A),
                      "b": group(MobileProjectionScope(True, task_ids=frozenset({B})), B),
                      "empty": group(MobileProjectionScope(True), None), "A": A, "B": B}

    def check(self, scenario):
        result = subprocess.run(
            [NODE, "--input-type=module", "-e", NODE_SCRIPT], check=False,
            input=json.dumps({"source": self.source, "groups": self.groups, "scenario": scenario}),
            encoding="utf-8", capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, f"{scenario}: {result.stderr}")

    def test_two_authentic_scopes_only_expose_a_bounded_shell_view(self):
        payload = json.dumps(self.groups, ensure_ascii=False)
        self.assertNotIn(PRIVATE, payload)
        self.assertNotIn(B, json.dumps(self.groups["a"]))
        self.assertNotIn(A, json.dumps(self.groups["b"]))
        self.check("authorized")

    def test_empty_scope_and_no_implicit_task_selection(self):
        self.check("empty")

    def test_exact_selected_task_and_route_kind_are_checked(self):
        self.check("wrong")

    def test_denial_and_transport_loss_clear_the_status(self):
        self.check("denial")

    def test_late_and_replayed_replies_cannot_restore_status_after_disconnect(self):
        self.check("stale")

    def test_bad_shape_duplicate_and_unprojected_fields_fail_closed(self):
        self.check("malformed")
