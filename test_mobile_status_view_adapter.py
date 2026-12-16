"""Python's authentic mobile projections exercise the browser ES module in Node.

No network, user devices, external credentials, or genuine data. The real
projection is called with two different synthetic scopes, not a made-up JSON
success response. The browser transport still must authenticate independently.
"""
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from mobile_projection import (
    MobileProjectionScope, dashboard_projected, task_projected, tasks_projected,
)

NODE = shutil.which("node")
A, B, THREAD = "a" * 32, "b" * 32, "c" * 32
PRIVATE = "合成正文和路径不得进入手机状态"
NODE_SCRIPT = r"""
import assert from "node:assert/strict";
import {appendFileSync, readFileSync} from "node:fs";

const [fixture, moduleUrl, report] = process.argv.slice(2);
const emit = event => appendFileSync(report, JSON.stringify(event) + "\n", "utf8");
emit({phase: "started"});
const {groups, scenarios} = JSON.parse(readFileSync(fixture, "utf8"));
emit({phase: "fixture"});
const {createMobileStatusViewAdapter} = await import(moduleUrl);
emit({phase: "module"});

function check(scenario) {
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
        // The original Python fixtures are JSON data, so clone only that data.
        const malformed = JSON.parse(JSON.stringify(a));
        change(malformed);
        assert.deepEqual(apply(A, malformed), closed);
      }
      break;
    default: throw Error("unknown test case");
  }
}

for (const scenario of scenarios) {
  emit({phase: "check", scenario});
  try {
    check(scenario);
    emit({phase: "result", scenario, ok: true});
  } catch (error) {
    emit({phase: "result", scenario, ok: false, error: String(error?.message ?? error).slice(0, 800)});
  }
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


SCENARIOS = ("authorized", "empty", "wrong", "denial", "stale", "malformed")
NODE_STARTUP_TIMEOUT_S = 30
NODE_EXECUTION_TIMEOUT_S = 10
_NODE_POLL_INTERVAL_S = 0.025
_NODE_STARTED = b'{"phase":"started"}\n'
_NODE_REPORT_LIMIT = 16_384


def _events(report):
    try:
        with report.open("rb") as source:
            raw = source.read(_NODE_REPORT_LIMIT + 1)
    except FileNotFoundError:
        return ()
    if len(raw) > _NODE_REPORT_LIMIT:
        raise AssertionError("Node test report exceeded its local evidence bound")
    # A killed child may leave a partial final record, including an incomplete
    # UTF-8 code point. Decode complete records only.
    return tuple(json.loads(line) for line in raw.split(b"\n")[:-1])


def _last_phase(report):
    events = _events(report)
    if not events:
        return "before first phase marker"
    row = events[-1]
    return row["phase"] + (" " + row["scenario"] if "scenario" in row else "")


def _node_started(report):
    try:
        with report.open("rb") as source:
            return source.read(len(_NODE_STARTED)) == _NODE_STARTED
    except FileNotFoundError:
        return False


def _wait_for_node(process, report, *, clock=monotonic, pause=sleep):
    # Budget runner/Node startup separately from loading the fixture, importing
    # the real module, and running the assertions. Only the first exact marker
    # changes the deadline; progress never extends the execution budget.
    started = False
    deadline = clock() + NODE_STARTUP_TIMEOUT_S
    while process.poll() is None:
        now = clock()
        if now >= deadline:
            if not started:
                raise AssertionError(
                    f"Node startup exceeded {NODE_STARTUP_TIMEOUT_S}s before first phase marker"
                )
            raise AssertionError(
                f"Node execution exceeded {NODE_EXECUTION_TIMEOUT_S}s: {_last_phase(report)}"
            )
        if not started and _node_started(report):
            started = True
            deadline = clock() + NODE_EXECUTION_TIMEOUT_S
        pause(min(_NODE_POLL_INTERVAL_S, deadline - now))


def _run_node(command, report, error):
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=error) as process:
        try:
            _wait_for_node(process, report)
        finally:
            # A timeout or a report read failure must not strand Node or leave
            # a report/error handle open when the temporary folder is removed.
            try:
                if process.poll() is None:
                    process.kill()
            finally:
                process.wait()
        return process.returncode


def _node_timeout_context(report, stderr):
    # The exact child is already reaped and the redirect is closed. A marker
    # found now was not necessarily visible before the original deadline.
    try:
        with report.open("rb") as source:
            head = source.read(len(_NODE_STARTED))
    except FileNotFoundError:
        marker = "missing"
    except OSError as exc:
        marker = f"unreadable ({type(exc).__name__})"
    else:
        marker = ("exact after cleanup" if head == _NODE_STARTED else
                  "empty" if not head else "partial" if _NODE_STARTED.startswith(head) else "mismatched")
    try:
        with stderr.open("rb") as source:
            detail = source.read(1600).decode("utf-8", errors="replace").strip()
    except OSError as exc:
        detail = f"unavailable ({type(exc).__name__})"
    return f"first phase marker={marker}; stderr: {detail or 'no output'}"


def _exercise_cases(groups):
    # One bounded Node process, reading ordinary files rather than waiting
    # for a redirected Windows stdin pipe to reach EOF. Import the actual ES
    # module directly, not data: source via a platform-quoted -e command.
    with TemporaryDirectory(prefix="dot-mobile-adapter-") as temporary:
        root = Path(temporary)
        script, fixture, report, stderr = (root / x for x in
                                           ("run.mjs", "fixture.json", "report.jsonl", "error.txt"))
        script.write_text(NODE_SCRIPT, encoding="utf-8")
        fixture.write_text(json.dumps({"groups": groups, "scenarios": SCENARIOS}), encoding="utf-8")
        module_url = Path(__file__).with_name("mobile_status_view_adapter.mjs").resolve().as_uri()
        try:
            with stderr.open("wb") as error:
                returncode = _run_node([NODE, str(script), str(fixture), module_url, str(report)],
                                       report, error)
        except AssertionError as exc:
            raise AssertionError(f"{exc}; {_node_timeout_context(report, stderr)}") from None
        if returncode != 0:
            with stderr.open(encoding="utf-8", errors="replace") as error:
                detail = error.read(1600)
            raise AssertionError(f"Node exited {returncode}: {_last_phase(report)}: {detail}")
        rows = _events(report)
        stages = ({"phase": "started"}, {"phase": "fixture"}, {"phase": "module"})
        if rows[:3] != stages or len(rows) != 3 + 2 * len(SCENARIOS):
            raise AssertionError("Node did not report every adapter scenario")
        results = {}
        for index, scenario in enumerate(SCENARIOS):
            began, result = rows[3 + 2 * index:5 + 2 * index]
            if (began != {"phase": "check", "scenario": scenario}
                    or result.get("phase") != "result" or result.get("scenario") != scenario
                    or type(result.get("ok")) is not bool):
                raise AssertionError(f"Missing or invalid Node result: {scenario}")
            results[scenario] = result
        return results


@unittest.skipUnless(NODE, "Node.js is required to exercise the browser ES module")
class MobileStatusViewAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.groups = {"a": group(MobileProjectionScope(True, frozenset({THREAD}),
                                                       frozenset({A})), A),
                      "b": group(MobileProjectionScope(True, task_ids=frozenset({B})), B),
                      "empty": group(MobileProjectionScope(True), None), "A": A, "B": B}
        cls.results = _exercise_cases(cls.groups)

    def check(self, scenario):
        result = self.results[scenario]
        self.assertTrue(result["ok"], f"{scenario}: {result.get('error', 'no details')}")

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
