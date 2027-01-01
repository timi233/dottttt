"""Response-only faults on a disposable server's actual manual-create POST."""
from contextlib import contextmanager
from threading import Event, Lock, get_ident, local
from time import monotonic
from unittest.mock import patch

from assistant_desktop import BASE
from server import Handler
from evidence.browser.pending_sqlite_commit import PendingCommit, service_peer_snapshot
from evidence.browser.workbench_seed_trace import _stack


@contextmanager
def hold_create_reply(server, title, old_id, outcome):
    if outcome not in {"disconnect", "unavailable", "malformed", "old_row"}:
        raise ValueError("unknown create fault")
    release, phases = Event(), []
    receive = Handler.do_POST

    def respond(handler, original, status, body, html=False):
        # Only a valid receipt from this test's real new_thread write qualifies.
        if (status != 200 or not isinstance(body, dict) or body.get("title") != title
                or not body.get("id") or body["id"] == old_id):
            phases.append("unexpected-create-reply")
            return original(status, body, html)
        phases.append("committed")
        # Main thread verifies the page's pending state before releasing this
        # original browser socket. The bound is cleanup-only, not a UI budget.
        if not release.wait(10):
            phases.append("fixture-not-released")
            handler.close_connection = True
            return
        phases.append(outcome)
        if outcome == "disconnect":
            handler.close_connection = True
            return
        if outcome == "unavailable":
            return original(503, {"error": "Synthetic late 503"})
        if outcome == "old_row":
            return original(200, {"id": old_id, "title": title})
        # The ordinary JSON serializer cannot produce deliberately broken JSON.
        handler._ordinary_release_storage()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", "1")
        handler.end_headers()
        handler.wfile.write(b"{")

    def post(handler):
        if handler.server is not server or handler.path != BASE + "/threads":
            return receive(handler)
        # Bind the response fault to this request, not to the lifetime of
        # the UI assertion: the original COMMIT can outlive that assertion.
        original = handler.reply
        def reply(status, body, html=False):
            return respond(handler, original, status, body, html)
        with patch.object(handler, "reply", reply):
            return receive(handler)

    with patch.object(Handler, "do_POST", post):
        try:
            yield release, phases
        finally:
            release.set()


class ManualCreateTrace:
    """Only one disposable source-backed create; no read, retry or new socket."""
    def __init__(self, server):
        self.server = server
        self.commit = PendingCommit("create")
        self.guard = Lock()
        self.begin = monotonic()
        self.events = []
        self.claimed = False
        self.active_ident = None

    def phase(self, event, *, enter=False, leave=False):
        with self.guard:
            if len(self.events) < 12:
                self.events.append((event, monotonic() - self.begin))
            if enter:
                self.active_ident = get_ident()
            if leave:
                self.active_ident = None

    def failure_note(self, browser_phases):
        # Collect bounded same-service stacks only at the existing failed
        # assertion. Never wait for late COMMIT, read data or issue another
        # create. An absent handler/commit is uncertainty, not a lock verdict.
        with self.guard:
            elapsed = ", ".join(f"{name}={seconds:.3f}s" for name, seconds in self.events)
            ident = self.active_ident
        return ("Manual create browser phases: " + (", ".join(browser_phases) or "not observed")
                + "; server phases: " + (elapsed or "not observed")
                + "; worker: " + _stack(ident)
                + "; " + self.commit.after_failure()
                + "; " + service_peer_snapshot(self.server, exclude_ident=ident))


@contextmanager
def observe_manual_create(server):
    """Test observer for the original manual-create request only.

    The existing response fault is applied unchanged. Successful tests do
    not log call stacks or inspect any database; the only profiler observes
    the actual selected store Connection.commit C-call, never SQL or payload.
    """
    trace, wire = ManualCreateTrace(server), local()
    api = server.assistant
    store = api.store
    receive, handle, create = Handler.do_POST, api.handle, store.new_thread

    def post(handler):
        if handler.server is not server or handler.path != BASE + "/threads":
            return receive(handler)
        # Track only the first matching local create, never infer that a
        # duplicate POST or another service belongs to its operation.
        with trace.guard:
            selected = not trace.claimed
            if selected:
                trace.claimed = True
        if not selected:
            return receive(handler)
        wire.ours = True
        trace.phase("handler-enter", enter=True)
        try:
            return receive(handler)
        finally:
            trace.phase("handler-exit", leave=True)
            del wire.ours

    def dispatch(method, path, *args, **kwargs):
        if not getattr(wire, "ours", False) or method != "POST" or path != BASE + "/threads":
            return handle(method, path, *args, **kwargs)
        trace.phase("assistant-dispatch-enter")
        try:
            return handle(method, path, *args, **kwargs)
        finally:
            trace.phase("assistant-dispatch-exit")

    def new_thread(*args, **kwargs):
        if not getattr(wire, "ours", False):
            return create(*args, **kwargs)
        trace.phase("store-create-enter")
        try:
            return trace.commit.observe(store._db, create, *args, **kwargs)
        finally:
            trace.phase("store-create-exit")

    with patch.object(Handler, "do_POST", post), patch.object(api, "handle", dispatch), \
            patch.object(store, "new_thread", new_thread):
        yield trace
