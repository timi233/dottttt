"""Exercise real keyboard focus across the ordinary local Web entry points.

Run with CHROME set to an existing Chromium executable in an isolated network.
Only a disposable offline loopback service and synthetic records are used.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import os
import re
from functools import partial, wraps
from hashlib import sha256
from http.client import RemoteDisconnected
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Timer, get_ident, local
from time import monotonic, monotonic_ns
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from assistant_api import AssistantAPI as ServiceAPI
from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from test_proposal_http import request as loopback_request
import test_task_alerts as fixtures
from evidence.browser.explicit_link_probe import ExplicitLinkProbe
from evidence.browser.first_turn_commit_trace import AdmissionOutcome
from evidence.browser.pending_sqlite_commit import PendingCommit, service_peer_snapshot
from evidence.browser.workbench_seed_trace import WorkbenchSeedTrace, _background_sample, _stack
from evidence.browser.workbench_lifecycle_trace import WorkbenchLifecycleTrace
from server import Handler, Workbench


def tab_to(page, locator, limit=30):
    for _ in range(limit):
        if locator.evaluate('(e) => e === document.activeElement'):
            return
        page.keyboard.press('Tab')
    expect(locator).to_be_focused()


def after_paint(page):
    page.evaluate('() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))')


def trace_first_turn(test, *, routed_create=False):
    """Only diagnostic phase labels, no paths, request bodies, IDs or editor text."""
    @wraps(test)
    def exercise(self):
        start, phases = monotonic(), []
        page = self.page

        def note(label):
            if len(phases) < 64:
                phases.append(f"{round((monotonic() - start) * 1000)}ms:{label}")

        def observe(stage, method, path):
            if method == "GET" and path == BASE:
                note(stage + ":list")
            elif method == "POST" and path == BASE + "/threads":
                note(stage + ":create")
            elif method == "POST" and path.startswith(BASE + "/threads/"):
                note(stage + (":preview" if path.endswith("/proposals") else
                              ":turn" if path.endswith("/turns") else ":other"))

        def client(stage, request):
            if request.url.startswith(self.url + "/"):
                observe(stage, request.method, request.url[len(self.url):])

        # Capture dispatch separately from browser network events. No handlers
        # on the page are replaced, and no extra browser requests are made.
        page.add_init_script("""addEventListener('keydown', event => {
          if (event.ctrlKey && event.key === 'Enter') {
            console.debug(event.target.id === 'prompt' ? 'ctrl-enter:prompt' : 'ctrl-enter:other');
          }
        }, true);
        addEventListener('submit', event => {
          if (event.target.id === 'sendForm') console.debug('submit:chat');
        }, true);""")
        page.on("console", lambda message: note(message.text) if message.text in
                ("ctrl-enter:prompt", "ctrl-enter:other", "submit:chat") else None)
        page.on("request", lambda req: client("requested", req))
        page.on("response", lambda res: client(f"headers-{res.status}", res.request))
        page.on("requestfinished", lambda req: client("finished", req))
        page.on("requestfailed", lambda req: client("failed", req))

        handle = ServiceAPI.handle

        def dispatched(service, method, path, *args, **kwargs):
            # Other fixture reads use a separate client; trace only server writes.
            if method == "POST" and getattr(wire, "ours", False):
                observe("handling", method, path)
            result = handle(service, method, path, *args, **kwargs)
            if method == "POST" and getattr(wire, "ours", False):
                observe("handled", method, path)
            return result

        # The first send has two different POSTs. Never attribute a pending
        # creation to the later tracked turn, or to an unrelated service.
        exact_turn = re.compile(re.escape(BASE) + r"/threads/[a-f0-9]{32}/turns")
        wire = local()
        workers, observed, worker_guard = {"create": set(), "turn": set()}, set(), Lock()
        create_sample = create_peers = None
        admission = AdmissionOutcome()
        create_commit = PendingCommit("create")
        turn_commit = PendingCommit("first turn")
        # One scenario first creates a deliberate same-title decoy through real
        # HTTP. Select its intercepted automatic POST at the fetch boundary, not
        # by server arrival count, title, request body, or a new request/header.
        fetch_active = Event() if routed_create else None
        fetch_failure = None

        @contextmanager
        def fetching_create():
            nonlocal fetch_failure
            fetch_active.set()
            try:
                yield
            except Exception:
                # This callback can fail before Playwright surfaces the same
                # error during an unrelated held-list route's cleanup.
                fetch_failure = create_commit.snapshot()
                raise
            finally:
                fetch_active.clear()

        receive, reply = Handler.do_POST, Handler.reply

        def sample_create(ident):
            # Take a bounded stack-only snapshot during the 5s browser gate.
            # By the time Playwright reports failure the handler may have exited.
            nonlocal create_sample, create_peers
            with worker_guard:
                if ident in workers["create"] and create_sample is None:
                    create_sample = _stack(ident)
                    create_peers = (create_commit.snapshot() + "; " +
                                    service_peer_snapshot(self.service, exclude_ident=ident))

        def post(handler):
            if (handler.server.server_port != self.port
                    or (fetch_active is not None and handler.path == BASE + "/threads"
                        and not fetch_active.is_set())):
                return receive(handler)
            wire.ours = True
            try:
                return local_post(handler)
            finally:
                del wire.ours

        def local_post(handler):
            kind = ("create" if handler.path == BASE + "/threads" else
                    "turn" if exact_turn.fullmatch(handler.path) else None)
            if kind is None:
                return receive(handler)
            ident = get_ident()
            with worker_guard:
                wire.first_turn = kind == "turn" and kind not in observed
                sample_first_create = kind == "create" and kind not in observed
                workers[kind].add(ident)
                observed.add(kind)
            wire.kind = kind
            note(kind + "-wire-enter")
            timer = Timer(2.0, sample_create, args=(ident,)) if sample_first_create else None
            try:
                if timer is not None:
                    timer.daemon = True
                    timer.start()
                return receive(handler)
            finally:
                if timer is not None:
                    timer.cancel()
                note(kind + "-wire-exit")
                with worker_guard:
                    workers[kind].discard(ident)
                del wire.first_turn, wire.kind

        def worker_snapshot(kind):
            with worker_guard:
                ids = workers[kind]
                if len(ids) > 1:
                    return "multiple active handlers"
                if not ids and kind in observed:
                    return "handler exited"
                return _stack(next(iter(ids), None))

        def phase(label, call, *args, **kwargs):
            kind = getattr(wire, "kind", None)
            if not kind:
                return call(*args, **kwargs)
            label = kind + "-" + label
            note(label + "-enter")
            try:
                result = call(*args, **kwargs)
            except Exception:
                note(label + "-error")
                raise
            note(label + "-return")
            return result

        def responded(handler, status, body, *args, **kwargs):
            return phase(f"reply-{status}", reply, handler, status, body, *args, **kwargs)

        def store_checkpoint(operation, kind):
            original = getattr(AssistantStore, operation)

            @wraps(original)
            def checkpoint(*args, **kwargs):
                if getattr(wire, "kind", None) != kind:
                    return original(*args, **kwargs)
                if operation == "new_thread" and kind == "create":
                    return phase("store-" + operation, create_commit.observe, args[0]._db,
                                 original, *args, **kwargs)
                if operation == "begin_turn" and wire.first_turn:
                    return phase("store-" + operation, admission.observe, turn_commit.observe,
                                 args[0]._db, original, *args, **kwargs)
                return phase("store-" + operation, original, *args, **kwargs)

            return checkpoint

        with ExitStack() as stack:
            stack.enter_context(patch.object(ServiceAPI, "handle", dispatched))
            stack.enter_context(patch.object(Handler, "do_POST", post))
            stack.enter_context(patch.object(Handler, "reply", responded))
            # _insert starts after the write transaction was admitted, and
            # returns before commit. Its return alone never proves persistence.
            for kind, ops in (("create", ("new_thread", "_insert")),
                              ("turn", ("begin_turn", "claim_turn", "complete_turn", "history"))):
                for op in ops:
                    stack.enter_context(patch.object(AssistantStore, op, store_checkpoint(op, kind)))
            try:
                return test(self, fetching_create) if routed_create else test(self)
            except Exception as error:
                note("test-failed")
                work = self.workbench_worker
                queue_sample = _stack(work.ident) if work.is_alive() else "worker stopped"
                observed_create = "Intercepted automatic create" if routed_create else "First create"
                if fetch_failure is not None:
                    error.add_note("Intercepted create when route.fetch raised: " + fetch_failure)
                error.add_note(observed_create + " durable operation: " + create_commit.after_failure())
                error.add_note(observed_create + " timing: " + create_commit.cpu_snapshot())
                error.add_note("First turn durable operation: " + turn_commit.after_failure())
                error.add_note("First turn timing: " + turn_commit.cpu_snapshot())
                turn_peers = turn_commit.failed_turn_peers(self.service)
                if turn_peers is not None:
                    error.add_note("Same-service peers during the failed first-turn COMMIT: " + turn_peers)
                if create_peers is not None:
                    error.add_note("Same-service peers at the two-second create sample: " + create_peers)
                error.add_note("Same service's queue worker stack at failed assertion: " + queue_sample +
                               "; first begin_turn outcome at failure: " + admission.after_failure())
                error.add_note(f"First turn phases: {phases!r}; page errors={len(self.errors)}; "
                               f"slow create sample: {create_sample or 'not observed'}; "
                               f"create POST worker at failure: {worker_snapshot('create')}; "
                               f"tracked POST worker at failure: {worker_snapshot('turn')}")
                # Classify the displayed stage, without reading/logging any
                # editor text or pretending an uncommitted turn passed 5s.
                try:
                    visible = page.evaluate("""() => ({
                      waitingForThread: document.querySelector('#firstCreatePendingRow')?.hidden === false,
                      waitingForTurn: document.querySelector('#checkTurnReceiptRow')?.hidden === false,
                      savedHumanBubble: !!document.querySelector('#messages .human'),
                      composerBlocked: document.querySelector('#send')?.disabled === true
                    })""")
                except Exception:
                    visible = "not observed"
                error.add_note(f"Displayed first-turn receipt stage at failure: {visible!r}")
                raise
    return exercise


def step_workbench_clock(page, *, control_deadline=True):
    script = """(() => {
      const {setInterval, setTimeout, clearTimeout} = window;
      const deadlines = new Map();
      let nextTimer = 0;
      window.setInterval = (callback, delay, ...args) => {
        if (delay !== 2500) return setInterval(callback, delay, ...args);
        // Run the real registered callback on command, with real fetch.
        window.stepWorkbenchPoll = () => callback(...args);
        return 0;
      };
      if (!CONTROL_DEADLINE) return;
      window.setTimeout = (callback, delay, ...args) => {
        if (delay !== 8000) return setTimeout(callback, delay, ...args);
        const timer = --nextTimer;
        deadlines.set(timer, () => callback(...args));
        return timer;
      };
      window.clearTimeout = timer => {
        if (timer < 0) deadlines.delete(timer);
        else clearTimeout(timer);
      };
      window.workbenchDeadlineCount = () => deadlines.size;
      window.expireWorkbenchRead = () => {
        if (deadlines.size !== 1) throw Error("Expected one pending Workbench deadline.");
        const [[timer, fire]] = deadlines;
        deadlines.delete(timer); fire();
      };
    })()"""
    page.add_init_script(script.replace("CONTROL_DEADLINE", "true" if control_deadline else "false"))


def starts_with_existing_records(title, *collecting_tasks):
    """Mark prerequisites only. Browser interactions and in-scenario writes stay live."""
    def mark(test):
        test.existing_records = (title, collecting_tasks)
        return test
    return mark


def seed_existing_records(db, title, collecting_tasks):
    # This DB belongs only to this test. Never open an existing service/profile.
    db.touch(exist_ok=False)
    with ExitStack() as owners:
        wb = (owners.enter_context(closing(Workbench(db, _defer_worker=True)))
              if collecting_tasks else None)
        # Use the same validated chat handler and collecting-task writer as HTTP.
        # No workers, sockets or schedulers during setup; all owners close before boot.
        thread = None
        if title is not None:
            store = owners.enter_context(closing(AssistantStore(str(db))))
            thread = ServiceAPI(store).handle("POST", BASE + "/threads", {"title": title})["id"]
        tasks = tuple(wb.new({"instruction": label, "expected": None})["batch_id"]
                      for label in collecting_tasks)
    return thread, tasks


@contextmanager
def stale_workbench_list(server, newest):
    """Return a test-only older list view without doing a concurrent DB write."""
    original = Handler.reply

    def filtered(handler, status, body, *args, **kwargs):
        if (handler.server is server and handler.command == "GET"
                and handler.path == "/api/tasks" and status == 200):
            rows = body["tasks"]
            if not rows or rows[0]["batch_id"] != newest or sum(row["batch_id"] == newest for row in rows) != 1:
                raise AssertionError("staged Workbench row was not the unique newest record")
            body = {**body, "tasks": rows[1:]}
        return original(handler, status, body, *args, **kwargs)

    with patch.object(Handler, "reply", filtered):
        yield


@contextmanager
def no_live_task_creation(server):
    # Observe rather than block. A POST by the fixture, the browser or the
    # product still exercises the real writer (including its original timeout).
    # Record one bit, not arbitrary payloads. Do not hide a primary failure.
    attempted = Event()
    real = server.workbench.new

    def observed(*args, **kwargs):
        attempted.set()
        return real(*args, **kwargs)

    with patch.object(server.workbench, "new", observed):
        yield
    if attempted.is_set():
        raise AssertionError("a read/poll scenario created a live Workbench task")


def poll_without_task_creation(test):
    @wraps(test)
    def exercise(instance):
        with no_live_task_creation(instance.service):
            return test(instance)
    return exercise


class ExplicitLinkEvidence(TestCase):
    def test_pending_write_and_pending_read_have_different_evidence(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        db = folder / "synthetic.sqlite"
        thread, (task,) = seed_existing_records(db, "Synthetic chat", ("Exact synthetic task",))
        with fixtures.running_httpd(db) as server:
            port, wb = server.server_port, server.workbench
            path, origin = BASE + "/threads/" + thread + "/task-links", f"http://127.0.0.1:{port}"
            probe = ExplicitLinkProbe(server, thread, task)
            write, read = wb.link_chat_task, wb.chat_task_links
            entered, release = Event(), Event()

            def hold(call):
                def held(*args):
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError("fixture did not release request")
                    return call(*args)
                return held

            with ThreadPoolExecutor(max_workers=1) as pool:
                with patch.object(wb, "link_chat_task", hold(write)), probe.observe():
                    future = pool.submit(loopback_request, port, path, {"task_id": task}, origin=origin)
                    try:
                        self.assertTrue(entered.wait(2))
                        snap = probe.snapshot()
                        self.assertEqual(snap["events"], ("post-exact-entered",))
                        self.assertEqual([kind for kind, _ in snap["active"]], ["post-exact"])
                    finally:
                        release.set()
                    self.assertEqual(future.result(3), (200, {"task_id": task}))
                    self.assertRegex(probe.commit.after_failure(), r"^commit returned, commit_ms=\d+$")
                entered.clear()
                release.clear()
                with patch.object(wb, "chat_task_links", hold(read)), probe.observe():
                    future = pool.submit(loopback_request, port, path)
                    try:
                        self.assertTrue(entered.wait(2))
                        snap = probe.snapshot()
                        self.assertEqual(snap["events"], ("post-exact-entered", "post-exact-receipt-match", "get-entered"))
                        self.assertEqual([kind for kind, _ in snap["active"]], ["get"])
                    finally:
                        release.set()
                    self.assertEqual(future.result(3), (200, {"tasks": [{"task_id": task, "state": "collecting"}]}))
            self.assertEqual(probe.snapshot(), {"events": ("post-exact-entered", "post-exact-receipt-match",
                                                          "get-entered", "get-exact-noninline"), "active": ()})

    def test_denied_unknown_and_unrelated_paths_never_look_like_exact_receipt(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        db = folder / "synthetic.sqlite"
        thread, (task,) = seed_existing_records(db, "Private synthetic title", ("Private synthetic task",))
        with fixtures.running_httpd(db) as server:
            port, origin = server.server_port, f"http://127.0.0.1:{server.server_port}"
            path = BASE + "/threads/" + thread + "/task-links"
            # No extra seed writes just to identify an out-of-scope route.
            other = "f" * 32 if thread != "f" * 32 else "0" * 32
            other_path = BASE + "/threads/" + other + "/task-links"
            probe = ExplicitLinkProbe(server, thread, task)
            from types import SimpleNamespace
            probe.browser("request", SimpleNamespace(url=origin + other_path, method="POST"))
            probe.browser("request", SimpleNamespace(url=origin + "/" + task, method="GET"))
            self.assertEqual(probe.snapshot()["events"], ("browser-POST-other-thread-request",))
            probe = ExplicitLinkProbe(server, thread, task)
            with probe.observe():
                self.assertEqual(loopback_request(port, path, {"task_id": task})[0], 403)
                self.assertEqual(loopback_request(port, other_path)[0], 404)
                self.assertEqual(probe.snapshot(), {"events": (), "active": ()})
                self.assertEqual(loopback_request(port, path, {"task_id": "not-an-id"}, origin=origin)[0], 400)
                self.assertEqual(loopback_request(port, path), (200, {"tasks": []}))
                self.assertEqual(probe.snapshot(), {"events": ("post-other-entered", "post-other-error",
                                                              "get-entered", "get-empty"), "active": ()})


class ExistingKeyboardRecords(TestCase):
    def test_preexisting_records_match_real_http_receipts(self):
        # Preserve a distinct transport gate: a stalled live create is still a
        # failure, not retried or reported as a keyboard/focus assertion.
        folder = Path(self.enterContext(TemporaryDirectory()))
        title, labels = "Synthetic chat", ("Exact attachment", "Other attachment")
        for mode in ("live", "existing"):
            with self.subTest(mode=mode):
                db = folder / (mode + ".sqlite")
                if mode == "existing":
                    thread, ids = seed_existing_records(db, title, labels)
                with fixtures.running_httpd(db) as server:
                    api = AssistantAPI(server.server_port)
                    if mode == "live":
                        thread = api.request(BASE + "/threads", {"title": title})["id"]
                        with WorkbenchSeedTrace().observe() as wire:
                            ids = tuple(wire.create(server.server_port, label, expected=None)
                                        for label in labels)
                    self.assertEqual([(r["id"], r["title"]) for r in api.request(BASE)["threads"]],
                                     [(thread, title)])
                    self.assertEqual(api.request(BASE + "/threads/" + thread)["messages"], [])
                    self.assertEqual(api.request(BASE + "/threads/" + thread + "/task-links")["tasks"], [])
                    self.assertEqual(api.request("/api/tasks")["tasks"], [
                        {"batch_id": key, "instruction": label, "expected": None, "files": [],
                         "ready": 0, "state": "collecting", "result": None, "error": None}
                        for key, label in reversed(list(zip(ids, labels)))])
                    self.assertEqual(len(set(ids)), 2)

    def test_collecting_tasks_can_exist_without_a_synthetic_conversation(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        db = folder / "workbench-only.sqlite"
        thread, (key, unrelated) = seed_existing_records(db, None, ("Hash target", "Newer decoy"))
        self.assertIsNone(thread)
        with fixtures.running_httpd(db) as server:
            api = AssistantAPI(server.server_port)
            self.assertEqual(api.request(BASE)["threads"], [])
            self.assertEqual([(row["batch_id"], row["instruction"], row["state"])
                              for row in api.request("/api/tasks")["tasks"]],
                             [(unrelated, "Newer decoy", "collecting"), (key, "Hash target", "collecting")])

    def test_poll_view_reveals_one_exact_staged_row_without_a_live_write(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        db = folder / "staged-insertion.sqlite"
        _, (target, decoy, newest) = seed_existing_records(
            db, None, ("Exact focus target", "Same-label decoy", "Same-label decoy"))
        with fixtures.running_httpd(db) as server:
            api = AssistantAPI(server.server_port)
            with patch.object(server.workbench, "new", side_effect=AssertionError("unexpected live seed")):
                with stale_workbench_list(server, newest):
                    older = api.request("/api/tasks")["tasks"]
                    self.assertEqual([row["batch_id"] for row in older], [decoy, target])
                    self.assertEqual(api.request("/api/tasks")["tasks"], older)
                    # An exact detail GET still sees the precommitted row.
                    self.assertEqual(api.request("/api/tasks/" + newest)["batch_id"], newest)
                current = api.request("/api/tasks")["tasks"]
            self.assertEqual([row["batch_id"] for row in current], [newest, decoy, target])
            self.assertEqual(current[1:], older)
            self.assertEqual(current[0]["instruction"], older[0]["instruction"])

    def test_stalled_poll_recovery_versions_only_advance_the_visible_list(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        db = folder / "passive-poll.sqlite"
        _, (target, first, second) = seed_existing_records(db, None, (
            "Exact linked synthetic task", "Synthetic recovered list", "Synthetic recovered detail"))
        with fixtures.running_httpd(db) as server:
            api = AssistantAPI(server.server_port)
            with patch.object(server.workbench, "new", side_effect=AssertionError("unexpected live seed")):
                for hidden, expected in (((first, second), [target]),
                                         ((second,), [first, target]), ((), [second, first, target])):
                    with passive_poll_history(server, *hidden):
                        self.assertEqual([row["batch_id"] for row in api.request("/api/tasks")["tasks"]],
                                         expected)
                        self.assertEqual(api.request("/api/tasks/" + target)["batch_id"], target)

    def test_read_poll_guard_detects_a_real_write_without_suppressing_it(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        with fixtures.running_httpd(folder / "guard.sqlite") as server:
            with self.assertRaisesRegex(AssertionError, "created a live Workbench task"):
                with no_live_task_creation(server), WorkbenchSeedTrace().observe() as wire:
                    key = wire.create(server.server_port, "Observed live task", expected=None)
            with no_live_task_creation(server):
                row = AssistantAPI(server.server_port).request("/api/tasks/" + key)
                self.assertEqual((row["batch_id"], row["instruction"]), (key, "Observed live task"))

    def test_fixture_refuses_existing_database_without_touching_it(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        db = folder / "already-there.sqlite"
        db.write_bytes(b"synthetic sentinel")
        with self.assertRaises(FileExistsError):
            seed_existing_records(db, "not admitted", ("not a task",))
        self.assertEqual(db.read_bytes(), b"synthetic sentinel")
        self.assertEqual(list(folder.iterdir()), [db])


@contextmanager
def passive_poll_history(server, *hidden_in_creation_order):
    # Only this fixture's successful task list replies are staged. Each
    # filter must match its exact unique newest ID; the last added is applied
    # first. No filters means the actual, unmodified list response.
    with ExitStack() as views:
        for key in hidden_in_creation_order:
            views.enter_context(stale_workbench_list(server, key))
        yield


class LostReplyProbe:
    """Only observe this fixture's original dispatch; never query or retry on failure."""
    def __init__(self, *, clock_ns=None, commit_trace=None):
        self.commit_trace = commit_trace
        self.guard, self.active = Lock(), set()
        self.returned = self.raised = 0
        self.statuses = []
        self.admission = AdmissionOutcome(lost_reply=True, clock_ns=clock_ns)
        self.first_admission = False

    def admit(self, connection, original, *args, **kwargs):
        # Fixture-local store hook; observe the first actual admission only
        # inside the disposable conversation's matched POST dispatch.
        with self.guard:
            observe = get_ident() in self.active and not self.first_admission
            if observe:
                self.first_admission = True
        if observe:
            # Bind to this admitted POST's worker and original store handle,
            # not to any create, neighboring turn or later receipt lookup.
            if self.commit_trace is not None:
                return self.admission.observe(self.commit_trace.observe, connection, original, *args, **kwargs)
            return self.admission.observe(original, *args, **kwargs)
        return original(*args, **kwargs)

    @contextmanager
    def dispatch(self):
        self.admission.on_dispatch()
        ident = get_ident()
        with self.guard:
            self.active.add(ident)
        done = False
        try:
            yield
            done = True
        finally:
            with self.guard:
                self.active.remove(ident)
                if done:
                    self.returned += 1
                else:
                    self.raised += 1

    def reply(self, status):
        with self.guard:
            if len(self.statuses) < 4:
                self.statuses.append(status)

    def snapshot(self):
        # Snapshot while still handling the test failure, before removing
        # hooks/teardown. No locals, URLs, bodies, IDs or extra HTTP reads.
        with self.guard:
            if len(self.active) == 1:
                stack = _stack(next(iter(self.active)))
            else:
                stack = "multiple active dispatches" if self.active else "none active"
            return (f"dispatch returned={self.returned}, raised={self.raised}, "
                    f"server reply statuses={self.statuses!r}, active worker={stack}")


@contextmanager
def lose_tracked_turn_reply(server, thread, *, commit, probe=None):
    """Inject response-only socket loss for one disposable conversation."""
    wire = []
    if probe is None:
        probe = LostReplyProbe()
    path = BASE + "/threads/" + thread + "/turns"
    reply, handle = Handler.reply, ServiceAPI.handle
    active = local()

    def dispatch(service, method, route, payload=None):
        if service is not server.assistant or method != "POST" or route != path:
            return handle(service, method, route, payload)
        with probe.dispatch():
            active.payload = payload
            wire.append(("dispatched", active.payload))
            if not commit:
                # Handler has validated/decoded the request, but the real
                # turn handler has not run and therefore cannot have stored it.
                wire.append(("withheld-before-write", None))
                raise ValueError("Synthetic rejection before writing")
            return handle(service, method, route, payload)

    def lose_response(handler, status, body, *args, **kwargs):
        if handler.server is not server or handler.command != "POST" or handler.path != path:
            return reply(handler, status, body, *args, **kwargs)
        probe.reply(status)
        if status != (200 if commit else 400):
            return reply(handler, status, body, *args, **kwargs)
        if commit:
            # The real handler returned only after SQLite's writes. Drop
            # the receipt for the exact admitted operation, not a fallible
            # extra Playwright request, irrespective of the page lifetime.
            operation = body.get("turn", {})
            saved = operation.get("user_message") or {}
            if (operation.get("id") != active.payload["id"] or operation.get("thread_id") != thread
                    or saved.get("thread_id") != thread or saved.get("role") != "user"
                    or saved.get("text") != active.payload["text"] or not saved.get("id")):
                wire.append(("receipt-mismatch", None))
                return reply(handler, status, body, *args, **kwargs)
            wire.append(("receipt-ready", {"id": operation["id"], "message_id": saved["id"]}))
        wire.append(("socket-close-without-response", None))
        handler.close_connection = True

    store = server.assistant.store
    original_begin = store.begin_turn
    def admit(*args, **kwargs):
        return probe.admit(store._db, original_begin, *args, **kwargs)

    with (patch.object(ServiceAPI, "handle", dispatch), patch.object(Handler, "reply", lose_response),
          patch.object(store, "begin_turn", admit)):
        yield wire


class LostTurnReplyWire(TestCase):
    def test_status_read_distinguishes_saved_from_never_written(self):
        for commit in (True, False):
            with self.subTest(commit=commit), TemporaryDirectory() as tmp:
                db = Path(tmp) / "wire.sqlite"
                with fixtures.running_httpd(db) as server:
                    port = server.server_port
                    api = AssistantAPI(port)
                    thread = api.request(BASE + "/threads", {"title": "Synthetic receipt socket"})["id"]
                    other = api.request(BASE + "/threads", {"title": "Unrelated synthetic socket"})["id"]
                    path = BASE + "/threads/" + thread + "/turns"
                    op = str(uuid4())
                    text = "Synthetic exact turn"
                    payload = {"id": op, "text": text}
                    trace = PendingCommit("lost turn")
                    probe = LostReplyProbe(commit_trace=trace)
                    with lose_tracked_turn_reply(server, thread, commit=commit, probe=probe) as wire:
                        # The earlier neighboring POST cannot claim the matched admission.
                        other_path = BASE + "/threads/" + other + "/turns"
                        self.assertEqual(loopback_request(port, other_path, {
                            "id": str(uuid4()), "text": "Unrelated ordinary turn receipt"})[0], 200)
                        self.assertEqual(trace.snapshot(), "operation not entered")
                        with self.assertRaises(RemoteDisconnected):
                            loopback_request(port, path, payload)
                        status, result = loopback_request(port, path + "/" + op)
                        if commit:
                            self.assertRegex(trace.snapshot(), r"^commit returned, commit_ms=[0-9]+$")
                        else:
                            self.assertEqual(trace.snapshot(), "operation not entered")
                    messages = api.request(BASE + "/threads/" + thread)["messages"]
                    users = [m for m in messages if m["role"] == "user"]
                    if commit:
                        self.assertEqual(status, 200)
                        [stored] = users
                        self.assertEqual(result["turn"]["user_message"], stored)
                        self.assertEqual(stored["text"], text)
                        self.assertEqual(wire, [
                            ("dispatched", payload),
                            ("receipt-ready", {"id": op, "message_id": stored["id"]}),
                            ("socket-close-without-response", None),
                        ])
                    else:
                        self.assertEqual(status, 400)
                        self.assertEqual(users, [])
                        self.assertEqual(wire, [
                            ("dispatched", payload),
                            ("withheld-before-write", None),
                            ("socket-close-without-response", None),
                        ])


    def test_distinguishes_inflight_exact_dispatch_from_unexpected_rejection(self):
        with TemporaryDirectory() as tmp, fixtures.running_httpd(Path(tmp) / "receipt.sqlite") as server:
            port, api = server.server_port, AssistantAPI(server.server_port)
            thread = api.request(BASE + "/threads", {"title": "Synthetic gate"})["id"]
            path, operation = BASE + "/threads/" + thread + "/turns", str(uuid4())
            text = "Private synthetic message must not appear in diagnostics"
            entered, release = Event(), Event()
            real = server.assistant.store.begin_turn

            def gated(*args, **kwargs):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Synthetic test gate was not released")
                return real(*args, **kwargs)

            probe = LostReplyProbe()
            with (patch.object(server.assistant.store, "begin_turn", gated),
                  lose_tracked_turn_reply(server, thread, commit=True, probe=probe) as wire,
                  ThreadPoolExecutor(1) as worker):
                result = worker.submit(loopback_request, port, path, {"id": operation, "text": text})
                try:
                    self.assertTrue(entered.wait(3))
                    note = probe.snapshot()
                    self.assertIn("dispatch returned=0, raised=0, server reply statuses=[]", note)
                    self.assertIn("_tracked_turn", note)
                    self.assertEqual([label for label, _ in wire], ["dispatched"])
                    for secret in (operation, text, thread, tmp):
                        self.assertNotIn(secret, note)
                finally:
                    release.set()
                with self.assertRaises(RemoteDisconnected):
                    result.result(timeout=5)
                self.assertIn("dispatch returned=1, raised=0, server reply statuses=[200], "
                              "active worker=none active", probe.snapshot())
                # Only the matched fixture path is counted; a rejected POST
                # returns its real status and is not a simulated lost reply.
                self.assertEqual(loopback_request(port, path, {"id": str(uuid4()), "text": ""})[0], 400)
                self.assertIn("dispatch returned=1, raised=1, server reply statuses=[200, 400], "
                              "active worker=none active", probe.snapshot())
            self.assertEqual([m["text"] for m in api.request(BASE + "/threads/" + thread)["messages"]
                              if m["role"] == "user"], [text])


class OrdinaryKeyboardBrowser(TestCase):
    def setUp(self):
        chrome = os.environ.get("CHROME")
        if not chrome:
            self.skipTest("set CHROME to an installed Chromium for the real keyboard gate")
        self.path = Path(self.enterContext(TemporaryDirectory(prefix="dot-web-keys-"))).resolve()
        db = self.path / "synthetic.sqlite"
        existing = getattr(getattr(self, self._testMethodName), "existing_records", None)
        if existing is not None:
            self.initial_thread, self.initial_tasks = seed_existing_records(db, *existing)
        httpd = self.enterContext(fixtures.running_httpd(db))
        self.port, self.workbench_worker = httpd.server_port, httpd.workbench.worker
        self.service = httpd
        self.url = f"http://127.0.0.1:{self.port}"
        self.api = AssistantAPI(self.port)
        browser = self.enterContext(sync_playwright()).chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 1280, "height": 800})
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.fixture = fixtures.TaskAlertsTests()
        seed_trace = self.enterContext(WorkbenchSeedTrace().observe())
        self.fixture.new_task = seed_trace.create

    def poll(self, path, mutate=None):
        with self.page.expect_request_finished(lambda r: r.url == self.url + path and r.method == "GET", timeout=16000) as result:
            if mutate:
                mutate()
        self.assertEqual(result.value.response().status, 200)
        after_paint(self.page)

    @trace_first_turn
    def test_empty_chat_first_tab_and_keyboard_send(self):
        page = self.page
        page.goto(self.url + "/assistant")
        expect(page.get_by_role("button", name="发送", exact=True)).to_be_enabled()
        self.assertEqual(self.api.request(BASE)["threads"], [])
        page.keyboard.press("Tab")
        expect(page.get_by_role("link", name="跳到消息输入框")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#prompt")).to_be_focused()
        # The generated 36-character title ends in a space; a real create
        # receipt normalizes it without losing the original full message.
        first_text = "S" * 35 + " first turn"
        page.keyboard.type(first_text)
        page.keyboard.press("Control+Enter")
        expect(page.locator("#messages")).to_contain_text(first_text)
        thread, = self.api.request(BASE)["threads"]
        self.assertEqual(thread["title"], "S" * 35)
        messages = self.api.request(BASE + "/threads/" + thread["id"])["messages"]
        self.assertEqual([m["text"] for m in messages if m["role"] == "user"], [first_text])
        self.assertFalse(self.errors)

    @trace_first_turn
    def test_pending_first_turn_is_status_not_history(self):
        page = self.page
        page.goto(self.url + "/assistant")
        expect(page.locator("#send")).to_be_enabled()
        turn = re.compile(re.escape(self.url + BASE + "/threads/") + r"[a-f0-9]{32}/turns$")
        held, writes = [], []
        def pause_write(route):
            if route.request.method != "POST":
                route.continue_()
                return
            held.append(route)
            writes.append(route.request.post_data_json)

        page.route(turn, pause_write)
        text = "First turn awaiting its receipt"
        prompt, history = page.locator("#prompt"), page.locator("#messages")
        prompt.fill(text)
        try:
            with page.expect_request(lambda req: req.method == "POST" and turn.fullmatch(req.url)):
                page.keyboard.press("Control+Enter")
            expect(history).to_have_text("正在等待本机确认消息已保存…")
            expect(history.locator(".bubble")).to_have_count(0)
            expect(prompt).to_have_value(text)
            expect(page.locator("#send")).to_be_disabled()
            page.keyboard.press("Control+Enter")
            thread, = self.api.request(BASE)["threads"]
            stored = BASE + "/threads/" + thread["id"]
            self.assertEqual(self.api.request(stored)["messages"], [])
            self.assertEqual(len(held), 1)
            held.pop().continue_()
            expect(history.locator(".human")).to_have_count(1)
            expect(history.locator(".human p")).to_have_text(text)
            expect(prompt).to_have_value("")
            expect(page.locator("#send")).to_be_enabled()
            rows = [m for m in self.api.request(stored)["messages"] if m["role"] == "user"]
            self.assertEqual([m["text"] for m in rows], [text])
            expect(history.locator(".human")).to_have_attribute("data-message-id", rows[0]["id"])
            self.assertEqual([entry["text"] for entry in writes], [text])
            self.assertFalse(self.errors)
        finally:
            for route in held:
                route.abort()

    @trace_first_turn
    def test_rejected_preflight_returns_to_ordinary_empty_chat(self):
        page = self.page
        page.goto(self.url + "/assistant")
        expect(page.locator("#send")).to_be_enabled()
        prefix = re.escape(self.url + BASE + "/threads/") + r"[a-f0-9]{32}/"
        writes = []
        def observe(request):
            if request.method == "POST" and re.fullmatch(prefix + "turns", request.url):
                writes.append(request.url)

        def reject_preview(route):
            if route.request.method == "POST":
                route.fulfill(status=400, json={"error": "Synthetic preflight rejected"})
            else:
                route.continue_()

        page.on("request", observe)
        page.route(re.compile(prefix + "proposals$"), reject_preview)
        from evidence.browser.preflight_receipt_deadline import (
            LIMIT_MS, READ_FROZEN_WITNESS, WITNESS, read_frozen_witness,
        )
        text = "Rejected before chat submission"
        page.locator("#prompt").fill(text)
        page.evaluate(WITNESS, [text, "Synthetic preflight rejected"])
        page.keyboard.press("Control+Enter")
        # Test transport/polling may observe an already-complete DOM just
        # after 5s. A bounded read of the frozen browser-monotonic witness
        # does not extend the 5s product deadline, and covers the complete UI.
        # A direct evaluate function reads only the frozen value. In-page
        # eval (including a string wait_for_function predicate) is blocked by
        # the strict production CSP; no policy bypass is requested.
        elapsed = read_frozen_witness(lambda: page.evaluate(READ_FROZEN_WITNESS))
        self.assertLessEqual(elapsed, LIMIT_MS, "rejected preflight UI exceeded the 5s keyboard-to-complete-state gate")
        expect(page.locator("#proposalNotice")).to_contain_text("Synthetic preflight rejected")
        expect(page.locator("#send")).to_be_enabled()
        expect(page.locator("#messages")).to_have_text("会话已就绪。发送第一条消息即可开始。")
        expect(page.locator("#prompt")).to_have_value(text)
        thread, = self.api.request(BASE)["threads"]
        self.assertEqual(self.api.request(BASE + "/threads/" + thread["id"])["messages"], [])
        self.assertEqual(writes, [])
        self.assertFalse(self.errors)

    @trace_first_turn
    def test_first_keyboard_send_does_not_wait_for_list_refresh(self):
        page = self.page
        prompt_text = "Synthetic first turn with delayed list"
        page.goto(self.url + "/assistant")
        expect(page.get_by_role("button", name="发送", exact=True)).to_be_enabled()
        self.assertEqual(self.api.request(BASE)["threads"], [])
        held, writes = [], []

        def hold_list(route):
            if route.request.method == "GET":
                held.append(route)
            else:
                route.continue_()

        def note_write(request):
            if request.method == "POST" and request.url.startswith(self.url + BASE + "/threads"):
                writes.append(request.url)

        page.route(self.url + BASE, hold_list)
        page.on("request", note_write)
        try:
            # Force this ordering instead of assuming a background poll won
            # the race. A pre-create read is held through the complete send.
            with page.expect_request(lambda req: req.url == self.url + BASE and req.method == "GET"):
                page.evaluate("() => { void refresh(); }")
            page.locator("#prompt").fill(prompt_text)
            page.keyboard.press("Control+Enter")
            expect(page.locator("#messages")).to_contain_text(prompt_text)
            thread, = self.api.request(BASE)["threads"]
            history = self.api.request(BASE + "/threads/" + thread["id"])["messages"]
            self.assertEqual([row["text"] for row in history if row["role"] == "user"], [prompt_text])
            prefix = self.url + BASE + "/threads"
            own_thread = prefix + "/" + thread["id"]
            self.assertIn(len(writes), (2, 3))
            self.assertEqual(writes[0], prefix)
            self.assertIn(writes[1:-1], ([], [own_thread + "/proposals"]))
            self.assertIn(writes[-1], (own_thread, own_thread + "/turns"))
            # The list is still pending. A verified turn must already release
            # the composer, not just put the message on screen.
            self.assertGreaterEqual(len(held), 1)
            expect(page.locator("#prompt")).to_have_value("")
            expect(page.get_by_role("button", name="发送", exact=True)).to_be_enabled()
            self.assertFalse(self.errors)
        finally:
            # Assertions above require these reads to stay pending. Teardown
            # must not replace them with new DB work (GET /assistant ticks the
            # reminder store) and hide or delay the original failure.
            for route in held:
                route.abort()

    @trace_first_turn
    def test_first_turn_receipt_survives_failed_root_read(self):
        page = self.page
        page.goto(self.url + "/assistant")
        expect(page.locator("#send")).to_be_enabled()
        root = self.url + BASE
        def reject_root(route):
            route.fulfill(status=503, json={"error": "Synthetic root reads unavailable"})

        page.route(root, reject_root)
        text = "Confirmed first turn with failed list read"
        page.locator("#prompt").fill(text)
        with page.expect_response(lambda r: r.url == root and r.status == 503):
            page.keyboard.press("Control+Enter")
        expect(page.locator("#messages")).to_contain_text(text)
        expect(page.locator("#prompt")).to_have_value("")
        expect(page.locator("#send")).to_be_enabled()
        expect(page.locator("#notice")).to_have_text("")
        # A *background* failed read remains visible independently of the
        # exact send, even after the composer has been released.
        with page.expect_response(lambda r: r.url == root and r.status == 503):
            page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("#listSyncStatus")).to_contain_text("列表暂未刷新")
        expect(page.locator("#notice")).to_have_text("")
        thread, = self.api.request(BASE)["threads"]
        messages = self.api.request(BASE + "/threads/" + thread["id"])["messages"]
        self.assertEqual([row["text"] for row in messages if row["role"] == "user"], [text])
        self.assertFalse(self.errors)

    @trace_first_turn
    def test_unconfirmed_first_turn_keeps_draft_without_replay(self):
        page = self.page
        page.goto(self.url + "/assistant")
        expect(page.locator("#send")).to_be_enabled()
        create = self.url + BASE + "/threads"
        attempts, create_receipts, creator_ids, create_statuses, lookups = [], [], [], [], []
        turn_path = re.compile(re.escape(create + "/") + r"[a-f0-9]{32}/turns$")
        def lose_turn(route):
            if route.request.method == "POST":
                attempts.append((route.request.url, route.request.post_data_json))
                route.abort()
            else:
                route.continue_()

        def create_finished(request):
            if request.method == "POST" and request.url == create:
                create_receipts.append(monotonic())

        def create_replied(response):
            if response.request.method == "POST" and response.url == create:
                create_statuses.append(response.status)

        # Observe the exact service's real returned ID, without an extra
        # browser Response.json RPC (the body is already delivered by fetch).
        original_reply = Handler.reply
        def create_reply(handler, status, body, *args, **kwargs):
            if (handler.server is self.service and handler.command == "POST"
                    and handler.path == BASE + "/threads" and status == 200):
                creator_ids.append(body["id"])
            return original_reply(handler, status, body, *args, **kwargs)

        page.on("requestfinished", create_finished)
        page.on("response", create_replied)
        page.on("request", lambda request: lookups.append(request.url)
                if request.method == "GET" and re.fullmatch(turn_path.pattern[:-1] + r"/[a-f0-9-]{36}$", request.url)
                else None)
        page.route(turn_path, lose_turn)
        text = "Unconfirmed first turn stays in the editor"
        page.locator("#prompt").fill(text)
        # An injected lost turn cannot happen until an actual automatic
        # create receipt has been consumed. Retain the 5s create prerequisite;
        # a slow SQLite COMMIT still fails, explicitly as a create failure.
        # The separate first_keyboard_send end-to-end 5s gate is unchanged.
        started = monotonic()
        try:
            with patch.object(Handler, "reply", create_reply), page.expect_event(
                    "requestfinished", predicate=lambda request:
                    request.method == "POST" and request.url == create, timeout=5000):
                page.keyboard.press("Control+Enter")
            self.assertEqual(len(create_receipts), 1)
            self.assertLessEqual(create_receipts[0] - started, 5,
                                 "automatic create prerequisite exceeded 5s before turn fault")
            self.assertEqual(create_statuses, [200])
            [thread] = creator_ids
            self.assertRegex(thread, r"^[a-f0-9]{32}$")
        except Exception as error:
            error.add_note("Automatic create prerequisite not proved within 5s; do not attribute this to a lost turn.")
            raise

        # Here the fault scenario has its own unchanged 5s bound, measured
        # from completion of that real create response, not from a delayed
        # test assertion or after an unbounded wait for the lost turn.
        deadline = create_receipts[0] + 5
        def remaining():
            ms = int((deadline - monotonic()) * 1000)
            self.assertGreater(ms, 0, "unknown-turn guard exceeded 5s after create receipt")
            return ms

        expect(page.locator("#notice")).to_contain_text("不要重复发送", timeout=remaining())
        expect(page.locator("#send")).to_be_enabled(timeout=remaining())
        expect(page.locator("#prompt")).to_have_value(text, timeout=remaining())
        expect(page.locator("#messages")).to_have_text("上一条消息是否已保存，还未确认。", timeout=remaining())
        expect(page.locator("#firstCreatePendingRow")).to_be_hidden(timeout=remaining())
        expect(page.locator("#turnReceiptStatus")).to_contain_text("不要重复发送", timeout=remaining())
        remaining()
        self.assertEqual([row["id"] for row in self.api.request(BASE)["threads"]], [thread])
        self.assertEqual(self.api.request(BASE + "/threads/" + thread)["messages"], [])
        [(url, attempt)] = attempts
        self.assertEqual(url, create + "/" + thread + "/turns")
        self.assertEqual(attempt["text"], text)
        self.assertEqual(lookups, [url + "/" + attempt["id"]])
        self.assertFalse(self.errors)

    @trace_first_turn
    def test_uncertain_turn_warning_stays_on_its_own_composer_until_exact_readback(self):
        page = self.page
        page.goto(self.url + "/assistant")
        expect(page.locator("#send")).to_be_enabled()
        base = self.url + BASE + "/threads/"
        preview = re.compile(re.escape(base) + r"[a-f0-9]{32}/proposals$")
        turn = re.compile(re.escape(base) + r"([a-f0-9]{32})/turns$")
        status = re.compile(turn.pattern[:-1] + r"/[a-f0-9-]{36}$")
        first, second = "First receipt-scoped draft", "Other receipt-scoped draft"
        held, writes, reads = [], [], {}
        row, warning = page.locator("#checkTurnReceiptRow"), page.locator("#turnReceiptStatus")

        def commit_and_lose(route):
            if route.request.method != "POST":
                route.continue_()
                return
            thread = turn.fullmatch(route.request.url)[1]
            writes.append((thread, route.request.post_data_json))
            self.assertEqual(route.fetch(max_redirects=0, timeout=5000).status, 200)
            route.abort()

        def stale_first_read(route):
            url = route.request.url
            reads[url] = reads.get(url, 0) + 1
            if reads[url] == 1:
                route.fulfill(json={"turn": None})
            else:
                route.continue_()

        page.route(preview, lambda route: held.append(route), times=1)
        page.route(turn, commit_and_lose)
        page.route(status, stale_first_read)
        text = page.locator("#prompt")
        text.fill(first)
        with page.expect_request(lambda req: req.method == "POST" and preview.fullmatch(req.url), timeout=5000):
            page.keyboard.press("Control+Enter")
        self.assertEqual(writes, [])
        try:
            expect(page.locator("#sendStatus")).to_contain_text("请勿重复发送")
            expect(row).to_be_hidden()
            expect(page.locator("#notice")).not_to_contain_text("请先核对已存消息")
        finally:
            with page.expect_event("requestfailed", predicate=lambda req: turn.fullmatch(req.url), timeout=5000):
                held[0].continue_()

        expect(page.locator("#notice")).to_contain_text("不要重复发送")
        expect(page.locator("#send")).to_be_enabled()
        expect(text).to_have_value(first)
        original = writes[0][0]

        # A real notification can own the global live region without erasing
        # the unresolved send state attached to this composer.
        self.api.request(BASE + "/reminders", {"text": "Synthetic unrelated alert",
                                               "due_at": "2020-06-01T10:00:00Z"})
        page.evaluate("() => refresh()")
        expect(page.locator("#notice")).to_contain_text("有新通知")
        expect(warning).to_contain_text("不要重复发送", timeout=1500)

        other = self.api.request(BASE + "/threads", {"title": "Independent conversation"})["id"]
        page.evaluate("() => refresh()")
        page.locator(f"#threads button[data-thread-id='{other}']").click()
        expect(row).to_be_hidden()
        expect(text).to_have_value("")
        expect(page.locator("#messages")).to_have_text("会话已就绪。发送第一条消息即可开始。")
        text.fill(second)
        with page.expect_event("requestfailed", predicate=lambda req: turn.fullmatch(req.url), timeout=5000):
            page.keyboard.press("Control+Enter")
        expect(page.locator("#send")).to_be_enabled()
        expect(warning).to_contain_text("不要重复发送")
        expect(text).to_have_value(second)

        page.locator(f"#threads button[data-thread-id='{original}']").click()
        expect(warning).to_contain_text("不要重复发送")
        expect(text).to_have_value(first)
        page.get_by_role("button", name="核对上一条消息是否已保存").click()
        expect(page.locator("#notice")).to_contain_text("已核对：这条消息已经保存")
        expect(row).to_be_hidden()
        expect(text).to_have_value("")
        page.locator(f"#threads button[data-thread-id='{other}']").click()
        expect(warning).to_contain_text("不要重复发送")
        expect(text).to_have_value(second)
        self.assertEqual([(thread, row["text"]) for thread, row in writes],
                         [(original, first), (other, second)])
        self.assertEqual(reads, {base + original + "/turns/" + writes[0][1]["id"]: 2,
                                 base + other + "/turns/" + writes[1][1]["id"]: 1})
        for thread, expected in ((original, first), (other, second)):
            messages = self.api.request(BASE + "/threads/" + thread)["messages"]
            self.assertEqual([m["text"] for m in messages if m["role"] == "user"], [expected])
        self.assertFalse(self.errors)

    @starts_with_existing_records("Receipt-bound chat")
    def test_unknown_turn_keeps_draft_on_mismatched_status_receipt(self):
        page = self.page
        thread = self.initial_thread
        page.goto(self.url + "/assistant")
        expect(page.locator("#chatTitle")).to_have_text("Receipt-bound chat")
        url = self.url + BASE + "/threads/" + thread + "/turns"
        text = "Original text for this operation only"
        attempts, lookups = [], []

        def reject_write(route):
            if route.request.method != "POST":
                route.continue_()
                return
            attempts.append(route.request.post_data_json)
            route.abort()

        def unrelated_receipt(route):
            lookups.append(route.request.url)
            operation = attempts[0]["id"]
            route.fulfill(json={"turn": {
                "id": "a578cb97-c513-4a54-825a-6150817cee31",
                "thread_id": thread,
                "state": "complete",
                "user_message": {"id": "0" * 32, "thread_id": thread, "role": "user", "text": text},
            }})
            self.assertTrue(route.request.url.endswith("/" + operation))

        page.route(url, reject_write)
        page.route(url + "/*", unrelated_receipt)
        page.locator("#prompt").fill(text)
        page.keyboard.press("Control+Enter")
        expect(page.locator("#notice")).to_contain_text("不要重复发送")
        expect(page.locator("#send")).to_be_enabled()
        expect(page.locator("#prompt")).to_have_value(text)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(len(lookups), 1)
        self.assertEqual(self.api.request(BASE + "/threads/" + thread)["messages"], [])
        self.assertFalse(self.errors)

    def test_status_lookup_deadline_releases_composer_without_resending(self):
        page = self.page
        thread = self.api.request(BASE + "/threads", {"title": "Slow status chat"})["id"]
        page.goto(self.url + "/assistant")
        expect(page.locator("#chatTitle")).to_have_text("Slow status chat")
        url = self.url + BASE + "/threads/" + thread + "/turns"
        text = "Keep this draft even when the lookup hangs"
        attempts, held = [], []

        def reject_write(route):
            if route.request.method != "POST":
                route.continue_()
                return
            attempts.append(route.request.post_data_json)
            route.abort()

        page.route(url, reject_write)
        page.route(url + "/*", lambda route: held.append(route))
        page.locator("#prompt").fill(text)
        try:
            with page.expect_request(lambda r: r.method == "GET" and r.url.startswith(url + "/")):
                page.keyboard.press("Control+Enter")
            expect(page.locator("#notice")).to_contain_text("不要重复发送")
            expect(page.locator("#send")).to_be_enabled(timeout=10500)
            expect(page.locator("#prompt")).to_have_value(text)
            self.assertEqual(len(attempts), 1)
            self.assertEqual(len(held), 1)
            self.assertEqual(self.api.request(BASE + "/threads/" + thread)["messages"], [])
            self.assertFalse(self.errors)
        finally:
            for route in held:
                route.abort()

    def test_lost_post_response_recovers_exact_persisted_turn_once(self):
        self.check_lost_turn_response(commit=True)

    def test_lost_response_before_write_leaves_exact_draft_unconfirmed(self):
        self.check_lost_turn_response(commit=False)

    def check_lost_turn_response(self, *, commit):
        page = self.page
        thread = self.api.request(BASE + "/threads", {"title": "Saved receipt chat"})["id"]
        page.goto(self.url + "/assistant")
        expect(page.locator("#chatTitle")).to_have_text("Saved receipt chat")
        path = BASE + "/threads/" + thread + "/turns"
        url = self.url + path
        text = "Exact durable message after its response was lost"
        attempted, failed, lookups, status_codes = [], [], [], []

        def observe(request):
            if request.method == "POST" and request.url == url:
                attempted.append(request.post_data_json)
            elif request.method == "GET" and request.url.startswith(url + "/"):
                lookups.append(request.url)
        def failed_write(request):
            if request.method == "POST" and request.url == url:
                failed.append(True)

        def status_response(response):
            if response.request.method == "GET" and response.url.startswith(url + "/"):
                status_codes.append(response.status)

        page.on("request", observe)
        page.on("requestfailed", failed_write)
        page.on("response", status_response)

        commit_trace = PendingCommit("lost turn") if commit else None
        probe = LostReplyProbe(clock_ns=monotonic_ns if commit else None, commit_trace=commit_trace)
        with lose_tracked_turn_reply(self.service, thread, commit=commit, probe=probe) as wire:
            page.locator("#prompt").fill(text)
            page.keyboard.press("Control+Enter")
            try:
                if commit:
                    expect(page.locator("#messages")).to_contain_text(text)
                    expect(page.locator("#prompt")).to_have_value("")
                    expect(page.locator("#notice")).to_have_text("已核对：这条消息已经保存，无需重发。")
                else:
                    expect(page.locator("#notice")).to_contain_text("不要重复发送")
                    expect(page.locator("#prompt")).to_have_value(text)
                expect(page.locator("#send")).to_be_enabled()
            except AssertionError as exc:
                admission_at_failure = probe.admission.after_failure()
                commit_at_failure = (f"; first admission C COMMIT={commit_trace.after_failure()}; "
                                     f"{commit_trace.cpu_snapshot()}" if commit_trace is not None else "")
                exc.add_note(f"Lost turn receipt: browser POSTs={len(attempted)}, "
                             f"browser failed POSTs={len(failed)}, server phases={[label for label, _ in wire]!r}, "
                             f"status GETs={len(lookups)} {status_codes!r}, page errors={len(self.errors)}; "
                             f"{probe.snapshot()}; first admission={admission_at_failure}{commit_at_failure}; "
                             f"same-service background: {_background_sample(self.service)}")
                raise
        [payload] = attempted
        self.assertEqual(payload["text"], text)
        self.assertEqual(failed, [True])
        self.assertEqual(lookups, [url + "/" + payload["id"]])
        self.assertEqual(status_codes, [200 if commit else 400])
        messages = self.api.request(BASE + "/threads/" + thread)["messages"]
        user_messages = [m for m in messages if m["role"] == "user"]
        if commit:
            [stored] = user_messages
            self.assertEqual(stored["text"], text)
            self.assertEqual(wire, [
                ("dispatched", payload),
                ("receipt-ready", {"id": payload["id"], "message_id": stored["id"]}),
                ("socket-close-without-response", None),
            ])
        else:
            self.assertEqual(user_messages, [])
            self.assertEqual(wire, [
                ("dispatched", payload),
                ("withheld-before-write", None),
                ("socket-close-without-response", None),
            ])
        self.assertFalse(self.errors)

    @partial(trace_first_turn, routed_create=True)
    def test_lost_automatic_create_preserves_unassigned_draft_until_explicit_choice(self, fetching_create):
        page = self.page
        page.goto(self.url + "/assistant")
        send, prompt = page.locator("#send"), page.locator("#prompt")
        expect(send).to_be_enabled()
        raw = "  同名的首条消息  "
        root, create = self.url + BASE, self.url + BASE + "/threads"
        # The list already has a same-title row, but no row was selected on first load.
        other = self.api.request(BASE + "/threads", {"title": raw.strip()})["id"]
        page.evaluate("() => refresh()")
        other_button = page.locator(f"#threads button[data-thread-id='{other}']")
        expect(other_button).to_have_attribute("aria-current", "false")
        posted, created, held = [], [], []
        page.on("request", lambda req: posted.append(req.url)
                if req.method == "POST" and req.url.startswith(root) else None)

        def commit_and_lose(route):
            with fetching_create():
                response = route.fetch(max_redirects=0, timeout=5000)
            self.assertEqual(response.status, 200)
            created.append(response.json()["id"])
            route.abort()

        page.route(create, commit_and_lose)
        page.route(root, lambda route: held.append(route))
        try:
            prompt.fill(raw)
            with page.expect_request(lambda req: req.method == "GET" and req.url == root, timeout=5000):
                page.keyboard.press("Control+Enter")
            help_row = page.locator("#createReceiptHelp")
            expect(help_row).to_be_visible()
            expect(help_row).to_contain_text("不能确认是否已新建会话。消息没有发送。")
            # Only the unchanged original editor justifies the retention claim.
            expect(page.locator("#notice")).to_contain_text("消息没有发送。原稿仍在输入框。")
            expect(send).to_be_disabled()
            expect(prompt).to_have_value(raw)
            expect(page.locator("#messages")).to_have_text("消息没有发送。请先核对会话列表。")
            expect(page.locator("#checkTurnReceiptRow")).to_be_hidden()
            expect(page.locator("#firstCreatePendingRow")).to_be_hidden()
            expect(page.locator("#firstCreateOriginal")).to_have_text("")
            expect(page.locator("#firstCreateRecovery")).to_be_hidden()
            expect(page.locator("#firstCreateRecoveryText")).to_have_value("")
            # Even repeated shortcuts cannot silently create or send a second time.
            page.keyboard.press("Control+Enter")
            page.keyboard.press("Control+Enter")
            self.assertEqual(posted, [create])
            self.assertEqual(len(created), 1)
            self.assertNotEqual(created[0], other)
            expect(page.locator('#threads button[aria-current="true"]')).to_have_count(0)
            # A late list response must not supersede an explicit choice or edits.
            edited = raw + "第二稿"
            prompt.fill(edited)
            other_button.click()
            expect(other_button).to_have_attribute("aria-current", "true")
            expect(send).to_be_enabled()
            expect(help_row).to_be_hidden()
            with page.expect_response(lambda res: res.url == root and res.status == 200):
                held.pop(0).continue_()
            expect(page.locator("#threads button")).to_have_count(2)
            expect(other_button).to_have_attribute("aria-current", "true")
            expect(prompt).to_have_value(edited)
            expect(page.locator("#firstCreateRecovery")).to_be_hidden()
            expect(page.locator("#firstCreateRecoveryText")).to_have_value("")
            self.assertEqual(posted, [create])
            for thread in (other, created[0]):
                self.assertEqual(self.api.request(BASE + "/threads/" + thread)["messages"], [])
            self.assertFalse(self.errors)
        finally:
            for route in held:
                route.continue_()

    @trace_first_turn
    def test_declined_automatic_create_reports_unsent_without_unknown_receipt(self):
        page = self.page
        page.goto(self.url + "/assistant")
        expect(page.locator("#send")).to_be_enabled()
        root, create = self.url + BASE, self.url + BASE + "/threads"
        posted = []
        page.on("request", lambda req: posted.append(req.url)
                if req.method == "POST" and req.url.startswith(root) else None)
        page.route(create, lambda route: route.fulfill(status=400, json={"error": "Synthetic rejected title"}))
        raw = "  Draft retained after a definite refusal  "
        page.locator("#prompt").fill(raw)
        page.keyboard.press("Control+Enter")
        expect(page.locator("#notice")).to_contain_text("新建会话被拒绝，消息没有发送")
        expect(page.locator("#notice")).to_contain_text("Synthetic rejected title")
        expect(page.locator("#createReceiptHelp")).to_be_hidden()
        expect(page.locator("#checkTurnReceiptRow")).to_be_hidden()
        expect(page.locator("#prompt")).to_have_value(raw)
        expect(page.locator("#send")).to_be_enabled()
        self.assertEqual(posted, [create])
        self.assertEqual(self.api.request(BASE)["threads"], [])
        self.assertFalse(self.errors)

    def test_manual_create_uses_its_receipt_and_preserves_draft_on_failure(self):
        page = self.page
        page.goto(self.url + "/assistant")
        expect(page.get_by_role("button", name="发送", exact=True)).to_be_enabled()
        self.assertEqual(self.api.request(BASE)["threads"], [])
        new_title = "Exact confirmed synthetic title"
        title, create = page.locator("#title"), page.locator("#newForm button")
        list_url = self.url + BASE
        create_url = list_url + "/threads"
        held = []

        def hold_list(route):
            if route.request.method == "GET":
                held.append(route)
            else:
                route.continue_()

        def reject_create(route):
            self.assertEqual(route.request.method, "POST")
            route.fulfill(status=503, json={"error": "Synthetic create unavailable"})

        page.route(create_url, reject_create)
        title.fill(new_title)
        create.click()
        expect(page.locator("#notice")).to_contain_text("不要重复创建")
        expect(title).to_have_value(new_title)
        self.assertEqual(self.api.request(BASE)["threads"], [])
        page.unroute(create_url, reject_create)

        # This list snapshot was obtained before the new conversation existed.
        older_snapshot = self.api.request(BASE)
        page.route(list_url, hold_list)
        try:
            with page.expect_request(lambda request: request.url == list_url and request.method == "GET"):
                page.evaluate("() => { void refresh(); }")
            with page.expect_response(lambda response: response.url == create_url and response.request.method == "POST"):
                create.click()
            expect(page.locator("#notice")).to_have_text("已新建会话。")
            expect(page.locator("#threads button")).to_have_text(new_title)
            expect(page.locator("#chatTitle")).to_have_text(new_title)
            expect(title).to_have_value("")
            expect(page.locator("#prompt")).to_be_focused()
            with page.expect_response(lambda response: response.url == list_url and response.request.method == "GET"):
                held.pop(0).fulfill(json=older_snapshot)
            after_paint(page)
            expect(page.locator("#threads button")).to_have_text(new_title)
            self.assertEqual([row["title"] for row in self.api.request(BASE)["threads"]], [new_title])
            self.assertFalse(self.errors)
        finally:
            for route in held:
                route.fulfill(json=self.api.request(BASE))

    @starts_with_existing_records("Synthetic chosen conversation", "Exact synthetic attachment",
                                  "Unrelated synthetic attachment", "New unrelated task")
    @poll_without_task_creation
    def test_workbench_keeps_exact_task_focus_through_poll_and_keyboard_navigation(self):
        page = self.page
        thread, (task, unrelated, newest) = self.initial_thread, self.initial_tasks
        step_workbench_clock(page, control_deadline=False)

        def poll_task_ids(expected):
            # Run the real scheduled callback with no concurrent seed POST.
            with page.expect_request_finished(
                    lambda r: r.url == self.url + "/api/tasks" and r.method == "GET",
                    timeout=16000) as result:
                page.evaluate("() => { void window.stepWorkbenchPoll(); }")
            reply = result.value.response()
            self.assertEqual(reply.status, 200)
            self.assertEqual([row["batch_id"] for row in reply.json()["tasks"]], expected)
            after_paint(page)

        target = page.get_by_role("button", name="收集中 · Exact synthetic attachment")
        added = page.get_by_role("button", name="收集中 · New unrelated task")
        # Deliberately serve the stale view until after focus and an unchanged
        # poll. Narrowly remove the live seed, not the visible list change.
        with stale_workbench_list(self.service, newest):
            page.goto(self.url + "/")
            expect(target).to_be_visible()
            expect(added).to_have_count(0)
            tab_to(page, target)
            original = target.element_handle()
            y = page.evaluate("window.scrollY")
            poll_task_ids([unrelated, task])
            expect(target).to_be_focused()
            self.assertTrue(original.evaluate('(e) => e === document.activeElement'))
            self.assertEqual(page.evaluate("window.scrollY"), y)
            expect(added).to_have_count(0)

        # Restore the unmodified real list response. It must insert a new DOM
        # row without replacing the actual focused element or changing scope.
        poll_task_ids([newest, unrelated, task])
        expect(added).to_be_visible()
        expect(target).to_be_focused()
        self.assertTrue(original.evaluate('(e) => e === document.activeElement'))
        page.keyboard.press("Enter")
        expect(page.locator("#instruction")).to_have_text("Exact synthetic attachment")
        link = page.get_by_role("link", name="关联到会话")
        expect(link).to_have_attribute("href", "/assistant#attach=" + task)
        tab_to(page, link)
        page.keyboard.press("Enter")
        expect(page.locator("#taskAttachPreview")).to_have_text("待关联：Exact synthetic attachment")
        expect(page.locator("#taskAttachThread")).to_contain_text("Synthetic chosen conversation")
        confirm = page.get_by_role("button", name="确认关联当前会话")
        expect(confirm).to_be_enabled()
        tab_to(page, confirm)
        linked = page.locator("#linkedTaskList a")
        # This is a real write, not fixture seeding. Don't pre-bind, re-click,
        # wait separately for HTTP, or extend the original visible-link deadline.
        with ExplicitLinkProbe(self.service, thread, task).observe(page) as probe:
            page.evaluate("""() => {
                const button = document.getElementById('taskAttachConfirm');
                window.confirmEvidence = {enter:false, click:false};
                button.addEventListener('keydown', e => {
                  if (e.isTrusted && e.key === 'Enter') window.confirmEvidence.enter = true;
                }, {capture:true, once:true});
                button.addEventListener('click', e => {
                  if (e.isTrusted) window.confirmEvidence.click = true;
                }, {capture:true, once:true});
            }""")
            try:
                page.keyboard.press("Enter")
                expect(linked).to_have_attribute("href", "/#task=" + task)
            except Exception as error:
                at_deadline = probe.snapshot()
                error.add_note("Explicit link durable operation: " + probe.commit.after_failure())
                try:
                    dispatch = page.evaluate("() => [window.confirmEvidence?.enter === true, "
                                             "window.confirmEvidence?.click === true]")
                except Exception:
                    dispatch = None
                error.add_note(f"Explicit attach at failed gate: {at_deadline!r}; "
                               f"button dispatch={dispatch!r}; page errors={len(self.errors)}")
                raise
        # R84 deliberately keeps the owner chat and its unsent editor in the
        # original tab. Exercise the same trusted keyboard action, then use
        # the actual popup rather than loading its URL from the test.
        raw = "  Synthetic unsent chat draft\nPreserve this  "
        page.evaluate("""text => {
            const editor = document.getElementById('prompt');
            editor.value = text;
            editor.dispatchEvent(new Event('input', {bubbles: true}));
            editor.setSelectionRange(2, 6);
            window.originalLinkedComposer = editor;
        }""", raw)
        tab_to(page, linked)
        owner_url = page.url
        deadline = monotonic() + 5
        # A noopener link can omit the opener on browser target metadata.
        # Observe the actual new page in this isolated context regardless.
        with page.context.expect_page(timeout=5000) as opened:
            page.keyboard.press("Enter")
        task_page = opened.value
        self.assertIsNot(task_page, page)
        task_page.on("pageerror", lambda error: self.errors.append(str(error)))
        try:
            remaining = (deadline - monotonic()) * 1000
            self.assertGreater(remaining, 0, "exact task popup exhausted original instruction deadline")
            expect(task_page.locator("#instruction")).to_have_text("Exact synthetic attachment", timeout=remaining)
            self.assertEqual(task_page.url, self.url + "/#task=" + task)
            self.assertTrue(task_page.evaluate("window.opener === null"))
            self.assertEqual(page.url, owner_url)
            expect(page.locator("#prompt")).to_have_value(raw)
            self.assertEqual(page.evaluate("""() => {
                const editor = document.getElementById('prompt');
                return [editor === window.originalLinkedComposer, active, editor.selectionStart, editor.selectionEnd];
            }"""), [True, thread, 2, 6])
        finally:
            task_page.close()
        expect(linked).to_be_focused()
        self.assertEqual([r["task_id"] for r in self.api.request(BASE + "/threads/" + thread + "/task-links")["tasks"]], [task])
        self.assertFalse(self.errors)

    @starts_with_existing_records(None, "Selected synthetic task", "First slow-read task",
                                  "Post-failure synthetic task")
    @poll_without_task_creation
    def test_workbench_slow_poll_keeps_last_read_and_exact_selection(self):
        page = self.page
        key, first, recovered = self.initial_tasks
        list_url = self.url + "/api/tasks"
        step_workbench_clock(page)
        target = page.get_by_role("button", name="收集中 · Selected synthetic task", exact=True)
        added = page.get_by_role("button", name="收集中 · First slow-read task", exact=True)
        later = page.get_by_role("button", name="收集中 · Post-failure synthetic task", exact=True)
        link = page.get_by_role("link", name="关联到会话")

        def list_read(req):
            return req.url == list_url and req.method == "GET"

        def check_ids(request, ids):
            res = request.response()
            self.assertEqual(res.status, 200)
            self.assertEqual([row["batch_id"] for row in res.json()["tasks"]], ids)

        # The three genuine rows were committed before server startup. Expose
        # earlier versions of this list only; the last GET is unmodified.
        with passive_poll_history(self.service, first, recovered):
            with page.expect_request_finished(list_read) as loaded:
                page.goto(self.url + "/")
            check_ids(loaded.value, [key])
            expect(target).to_be_visible()
            expect(added).to_have_count(0)
            expect(later).to_have_count(0)
            tab_to(page, target)
            page.keyboard.press("Enter")
            expect(page.locator("#instruction")).to_have_text("Selected synthetic task")
            expect(link).to_have_attribute("href", "/assistant#attach=" + key)
            original = target.element_handle()
        held, methods = [], []

        def hold_list(route):
            if list_read(route.request):
                held.append(route)
            else:
                route.continue_()

        def step():
            with page.expect_request(list_read):
                page.evaluate("() => window.stepWorkbenchPoll()")
            after_paint(page)

        def release(status=None):
            with page.expect_request_finished(list_read) as finished:
                route = held.pop(0)
                if status is None:
                    route.continue_()
                else:
                    route.fulfill(status=status, json={"error": "Synthetic list failure"})
            return finished.value

        page.route(list_url, hold_list)
        page.on("request", lambda req: methods.append(req.method) if
                req.url == list_url or req.url.startswith(list_url + "/") else None)
        try:
            with passive_poll_history(self.service, recovered):
                step()
                # Multiple ticks during the delayed GET must keep the last
                # visible result, neither overlap the read nor issue a write.
                page.evaluate("() => { window.stepWorkbenchPoll(); window.stepWorkbenchPoll(); }")
                after_paint(page)
                self.assertEqual(len(held), 1)
                self.assertEqual(methods, ["GET"])
                expect(added).to_have_count(0)
                expect(target).to_be_focused()
                check_ids(release(), [first, key])
            expect(added).to_be_visible()
            expect(later).to_have_count(0)
            self.assertEqual(methods, ["GET"])
            expect(target).to_be_focused()
            self.assertTrue(original.evaluate("(e) => e === document.activeElement"))
            expect(page.locator("#instruction")).to_have_text("Selected synthetic task")
            expect(link).to_have_attribute("href", "/assistant#attach=" + key)

            # A 503 leaves the already read list and selection unchanged. No
            # recovery write or extra fetch: only the next ordinary tick reads.
            step()
            self.assertEqual(release(status=503).response().status, 503)
            expect(page.locator("#notice")).to_have_text("连接中断，请检查本机服务。")
            expect(added).to_be_visible()
            expect(later).to_have_count(0)
            expect(link).to_have_attribute("href", "/assistant#attach=" + key)
            self.assertEqual(methods, ["GET", "GET"])
            step()
            check_ids(release(), [recovered, first, key])
            expect(later).to_be_visible()
            self.assertEqual(methods, ["GET", "GET", "GET"])
            expect(target).to_be_focused()
            self.assertTrue(original.evaluate("(e) => e === document.activeElement"))
            expect(page.locator("#instruction")).to_have_text("Selected synthetic task")
            expect(link).to_have_attribute("href", "/assistant#attach=" + key)
            row = self.api.request("/api/tasks/" + key)
            self.assertEqual((row["batch_id"], row["instruction"], row["files"]),
                             (key, "Selected synthetic task", []))
            self.assertFalse(self.errors)
        finally:
            for route in held:
                route.abort()

    @starts_with_existing_records(None, "Exact linked synthetic task",
                                  "Synthetic recovered list", "Synthetic recovered detail")
    @poll_without_task_creation
    def test_workbench_stalled_passive_reads_abort_once_then_resume_next_tick(self):
        page = self.page
        key, first, second = self.initial_tasks
        step_workbench_clock(page)
        list_url, detail_url = self.url + "/api/tasks", self.url + "/api/tasks/" + key

        def list_get(req):
            return req.method == "GET" and req.url == list_url

        def check_response(request, expected):
            reply = request.response()
            self.assertEqual(reply.status, 200)
            self.assertEqual([row["batch_id"] for row in reply.json()["tasks"]], expected)

        first_button = page.get_by_role("button", name="收集中 · Synthetic recovered list", exact=True)
        second_button = page.get_by_role("button", name="收集中 · Synthetic recovered detail", exact=True)
        link = page.get_by_role("link", name="关联到会话")
        with passive_poll_history(self.service, first, second):
            with page.expect_request_finished(list_get) as loaded:
                page.goto(self.url + "/#task=" + key)
            check_response(loaded.value, [key])
            expect(link).to_have_attribute("href", "/assistant#attach=" + key)
            expect(first_button).to_have_count(0)
            expect(second_button).to_have_count(0)
            after_paint(page)
        self.assertEqual(page.evaluate("() => window.workbenchDeadlineCount()"), 0)
        observed = []

        def observe(req):
            if req.url == list_url or req.url.startswith(list_url + "/"):
                observed.append((req.method, req.url))

        page.on("request", observe)
        for use_exact_fallback in (False, True):
            with self.subTest(exact_fallback=use_exact_fallback):
                observed.clear()
                held = []
                stalled_url = detail_url if use_exact_fallback else list_url

                def sparse_history(route):
                    route.fulfill(json={"tasks": []})

                def hold_read(route):
                    held.append(route)

                if use_exact_fallback:
                    page.route(list_url, sparse_history)
                page.route(stalled_url, hold_read)
                try:
                    with page.expect_request(lambda req: req.url == stalled_url):
                        page.evaluate("() => window.stepWorkbenchPoll()")
                    after_paint(page)
                    self.assertEqual(page.evaluate("() => window.workbenchDeadlineCount()"), 1)
                    page.evaluate("() => window.stepWorkbenchPoll()")  # Don't overlap the stall.
                    with page.expect_event("requestfailed", lambda req: req.url == stalled_url):
                        page.evaluate("() => window.expireWorkbenchRead()")
                    after_paint(page)
                    expect(page.locator("#notice")).to_have_text("连接中断，请检查本机服务。")
                    expect(link).to_have_attribute("href", "/assistant#attach=" + key)
                    self.assertEqual(page.evaluate("() => window.workbenchDeadlineCount()"), 0)
                    reads = [("GET", list_url)] + ([("GET", detail_url)] if use_exact_fallback else [])
                    self.assertEqual(observed, reads)  # No immediate retry or mutation.
                finally:
                    for route in held:
                        route.abort()
                    page.unroute(stalled_url, hold_read)
                    if use_exact_fallback:
                        page.unroute(list_url, sparse_history)

                # Both recovery rows were committed and closed before server start.
                # No unrelated POST has to finish before this ordinary next tick.
                hidden = () if use_exact_fallback else (second,)
                added = second_button if use_exact_fallback else first_button
                expect(added).to_have_count(0)
                with passive_poll_history(self.service, *hidden):
                    with page.expect_request_finished(list_get) as recovered:
                        page.evaluate("() => window.stepWorkbenchPoll()")
                    check_response(recovered.value, [second, first, key] if use_exact_fallback else [first, key])
                expect(added).to_be_visible()
                if not use_exact_fallback:
                    expect(second_button).to_have_count(0)
                expect(page.locator("#instruction")).to_have_text("Exact linked synthetic task")
                expect(link).to_have_attribute("href", "/assistant#attach=" + key)
                self.assertEqual(observed, reads + [("GET", list_url)])
        self.assertFalse(self.errors)

    @starts_with_existing_records(None, "Exact synthetic write task", "Unrelated synthetic task")
    def test_workbench_write_receipts_do_not_wait_for_list_and_keep_exact_task(self):
        # Creation's real 5s HTTP contract is covered separately by
        # ExistingKeyboardRecords. The two prior tasks are this browser
        # scenario's prerequisites, not the live Upload and Start it tests.
        page = self.page
        key, unrelated = self.initial_tasks
        self.assertIsNone(self.initial_thread)
        step_workbench_clock(page)
        page.goto(self.url + "/#task=" + key)
        expect(page.locator("#instruction")).to_have_text("Exact synthetic write task")
        after_paint(page)

        list_url = self.url + "/api/tasks"
        upload_url, start_url = list_url + "/" + key + "/files", list_url + "/" + key + "/start"
        held, posts = [], []

        def list_read(req):
            return req.url == list_url and req.method == "GET"

        def hold_list(route):
            if list_read(route.request):
                held.append(route)
            else:
                route.continue_()

        def record_post(req):
            if req.url.startswith(list_url + "/") and req.method == "POST":
                posts.append(req.url)

        page.route(list_url, hold_list)
        page.on("request", record_post)
        picker = page.locator("#picker")
        picker.set_input_files({"name": "receipt.txt", "mimeType": "text/plain", "buffer": b"synthetic receipt"})
        try:
            with page.expect_request_finished(lambda req: req.url == upload_url and req.method == "POST"):
                page.locator("#upload").click()
            expect(page.locator("#counts")).to_have_text("已就绪 1 / 手动收齐")
            expect(page.locator("#notice")).to_have_text("附件已添加。")
            expect(page.locator("#start")).to_be_enabled()
            expect(page.locator("#new")).to_be_enabled()
            self.assertEqual(picker.evaluate("(e) => e.files.length"), 0)
            self.assertEqual(held, [])
            self.assertEqual(posts, [upload_url])

            # A real read from before Start cannot displace the later POST receipt.
            older = self.fixture.request(self.port, "/api/tasks")
            # The newer unrelated task must remain first. The hash-selected
            # task is not the fallback/default item in either list response.
            self.assertEqual([row["batch_id"] for row in older["tasks"]], [unrelated, key])
            with page.expect_request(list_read):
                page.evaluate("() => window.stepWorkbenchPoll()")
            after_paint(page)
            self.assertEqual(len(held), 1)
            lifecycle = self.enterContext(WorkbenchLifecycleTrace(self.service.workbench, key).observe())
            with page.expect_request_finished(lambda req: req.url == start_url and req.method == "POST"):
                page.locator("#start").click()
            expect(page.locator("#state")).to_have_text("已排队")
            expect(page.locator("#new")).to_be_enabled()
            expect(page.locator("#start")).to_be_hidden()
            expect(page.get_by_role("link", name="关联到会话")).to_have_attribute("href", "/assistant#attach=" + key)
            self.assertEqual(posts, [upload_url, start_url])
            self.assertEqual(len(held), 1)

            with page.expect_request_finished(list_read):
                held.pop().fulfill(json=older)
            after_paint(page)
            expect(page.locator("#state")).to_have_text("已排队")
            expect(page.locator("#start")).to_be_hidden()

            def worker_at_timeout():
                worker = self.workbench_worker
                stack = _stack(worker.ident) if worker.is_alive() else "worker exited"
                return stack + "; " + lifecycle.snapshot(failed=True)

            task = self.fixture.outcome(self.port, key, "complete", worker_at_timeout=worker_at_timeout)
            self.assertEqual([file["filename"] for file in task["files"]], ["receipt.txt"])
            other = self.fixture.request(self.port, "/api/tasks/" + unrelated)
            self.assertEqual((other["batch_id"], other["state"], other["files"]), (unrelated, "collecting", []))
            self.assertEqual(posts, [upload_url, start_url])
            self.assertFalse(self.errors)
        finally:
            for route in held:
                route.abort()

    def test_invalid_later_file_does_not_consume_batch_slots_before_correction(self):
        page = self.page
        key = self.fixture.new_task(self.port, "这三份附件的负责人分别是谁？", expected=3, _trace_commit=True)
        page.goto(self.url + "/#task=" + key)
        expect(page.locator("#instruction")).to_have_text("这三份附件的负责人分别是谁？")
        picker, upload = page.locator("#picker"), page.locator("#upload")
        url = self.url + "/api/tasks/" + key + "/files"
        writes = []
        page.on("request", lambda req: writes.append(req.url)
                if req.method == "POST" and req.url == url else None)
        originals = [dict(name="同名.txt", mimeType="text/plain", buffer=("负责人：" + name).encode())
                     for name in ("甲", "乙", "丙")]
        for wrong in (1, 2):
            selection = [dict(file) for file in originals]
            selection[wrong]["buffer"] = b"x" * (256 * 1024 + 1)
            picker.set_input_files(selection)
            upload.click()
            expect(page.locator("#notice")).to_contain_text("超过 256 KiB")
            expect(upload).to_be_enabled()
            self.assertEqual(writes, [])
            self.assertEqual(self.fixture.request(self.port, "/api/tasks/" + key)["files"], [])
            self.assertEqual(picker.evaluate("(e) => e.files.length"), 3)
        from evidence.browser.corrected_upload_trace import check_corrected_upload
        from evidence.browser.corrected_upload_server import CorrectedUploads
        picker.set_input_files(originals)
        with CorrectedUploads().observe(self.service, key) as host_trace:
            check_corrected_upload(page, url, upload.click,
                                   lambda: expect(page.locator("#notice")).to_have_text("附件已添加。"),
                                   host_trace=host_trace)
        self.assertEqual(writes, [url] * 3)
        row = self.fixture.request(self.port, "/api/tasks/" + key)
        self.assertEqual(row["ready"], 3)
        self.assertEqual([file["sha256"] for file in row["files"]],
                         [sha256(file["buffer"]).hexdigest() for file in originals])
        self.assertFalse(self.errors)

    def test_workbench_upload_mismatched_receipt_keeps_picker_without_replay(self):
        page = self.page
        key = self.fixture.new_task(self.port, "Unconfirmed synthetic write task", expected=None)
        step_workbench_clock(page)
        page.goto(self.url + "/#task=" + key)
        expect(page.locator("#instruction")).to_have_text("Unconfirmed synthetic write task")
        after_paint(page)

        list_url = self.url + "/api/tasks"
        upload_url = list_url + "/" + key + "/files"
        from evidence.browser.mismatched_upload_wire import mismatched_upload_wire

        content = b"synthetic proof"
        digest = sha256(content).hexdigest()
        picker = page.locator("#picker")
        with mismatched_upload_wire(self.service, key, digest) as (mark, phases):
            # No route.fetch proxy: the real upload and intentionally corrupt
            # response use the same browser POST. The fallback list stays 503.
            def observe(request, label):
                if request.method == "POST" and request.url == upload_url:
                    mark("upload-" + label)
                elif request.method == "GET" and request.url == list_url:
                    mark("list-" + label)

            page.on("request", lambda req: observe(req, "requested"))
            page.on("response", lambda res: observe(res.request, f"headers-{res.status}"))
            page.on("requestfinished", lambda req: observe(req, "finished"))
            page.on("requestfailed", lambda req: observe(req, "failed"))
            page.route(list_url, lambda route: route.fulfill(status=503, json={"error": "Synthetic list failure"}))
            picker.set_input_files({"name": "unconfirmed.txt", "mimeType": "text/plain", "buffer": content})
            page.locator("#upload").click()
            expect(page.locator("#new")).to_be_enabled()
            expect(page.locator("#notice")).to_contain_text("没有收到匹配的任务回执")
            expect(page.locator("#notice")).to_contain_text("不要重复提交")
            expect(page.locator("#counts")).to_have_text("已就绪 0 / 手动收齐")
            self.assertEqual(picker.evaluate("(e) => e.files.length"), 1)
            for once in ("upload-requested", "server-post", "exact-receipt-altered",
                         "upload-headers-200", "list-headers-503"):
                self.assertEqual(phases.count(once), 1, once)
            row = self.fixture.request(self.port, "/api/tasks/" + key)
            self.assertEqual((row["ready"], [f["sha256"] for f in row["files"]]), (1, [digest]))
            self.assertFalse(self.errors)

    def test_outside_focus_is_untouched_and_evicted_task_has_safe_fallback(self):
        page = self.page
        task = self.fixture.new_task(self.port, "Old focus target", expected=None)
        page.goto(self.url + "/")
        target = page.get_by_role("button", name="收集中 · Old focus target")
        expect(target).to_be_visible()
        prompt = page.get_by_label("任务要求")
        tab_to(page, prompt)
        self.poll("/api/tasks", lambda: self.fixture.new_task(self.port, "Unrelated new row", expected=None))
        expect(prompt).to_be_focused()
        tab_to(page, target)
        for i in range(100):
            self.fixture.new_task(self.port, f"New collecting task {i}", expected=None)
        expect(target).to_have_count(0, timeout=15000)
        expect(page.get_by_role("button", name="＋ 新任务")).to_be_focused()
        expect(page.locator("#notice")).to_have_text("这条任务已不在最近的记录中。")
        self.assertEqual(self.fixture.request(self.port, "/api/tasks/" + task)["instruction"], "Old focus target")
        self.assertFalse(self.errors)

    def test_file_approval_preserves_only_exact_live_binding_and_safe_fallback(self):
        page = self.page
        actions = BASE + "/actions"
        original = self.api.request(actions, {"title": "Exact synthetic preview", "text": "# Original body"})
        page.goto(self.url + "/assistant")
        expect(page.get_by_role("button", name="发送", exact=True)).to_be_enabled()
        summary = page.locator("#actionPanel summary")
        tab_to(page, summary)
        page.keyboard.press("Enter")
        card = page.locator("#actions li").filter(has_text=original["title"])
        approve = card.get_by_role("button", name="批准并写入", exact=True)
        tab_to(page, approve)
        button = approve.element_handle()
        self.poll(BASE, lambda: self.api.request(BASE + "/memory", {"text": "synthetic unrelated snapshot update"}))
        expect(page.locator("#memCount")).to_have_text("(1)")
        expect(approve).to_be_focused()
        self.assertTrue(button.evaluate('(e) => e === document.activeElement'))
        other = self.api.request(actions, {"title": "Different preview", "text": "# Different body"})
        expect(page.locator("#actions li").filter(has_text=other["title"])).to_be_visible(timeout=15000)
        expect(approve).to_be_focused()
        self.assertTrue(button.evaluate('(e) => e === document.activeElement'))
        with page.expect_event("dialog") as event:
            page.once("dialog", lambda dialog: dialog.dismiss())
            page.keyboard.press("Enter")
        self.assertEqual(event.value.type, "confirm")
        self.assertIn(original["title"], event.value.message)
        self.assertIn(original["destination"], event.value.message)
        expect(approve).to_be_focused()
        self.api.request(actions, {"id": original["id"], "binding": original["binding"], "approve": False})
        expect(card).to_contain_text("已拒绝", timeout=15000)
        expect(approve).to_have_count(0)
        expect(summary).to_be_focused()
        page.keyboard.press("Enter")  # Summary only; never activates a different action.
        status = {row["id"]:row["state"] for row in self.api.request(BASE)["actions"]}
        self.assertEqual(status, {original["id"]:"rejected", other["id"]:"pending"})
        self.assertFalse(Path(original["destination"]).exists())
        self.assertFalse(Path(other["destination"]).exists())
        self.assertFalse(self.errors)


if __name__ == "__main__":
    main()
