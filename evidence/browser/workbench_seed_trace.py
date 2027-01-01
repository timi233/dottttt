"""Trace a single disposable keyboard fixture POST, never retry it.

The actual Workbench and HTTP handler still run. These hooks are installed by
the source-backed keyboard tests only, never an installed application.
"""
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection, HTTPException
from itertools import count
import json
from pathlib import Path
import sqlite3
import sys
from threading import Lock, get_ident, local
from time import monotonic
from unittest.mock import patch

from server import Handler, Workbench, serve


_TOKEN = "X-Keyboard-Fixture-Trace"


def _stack(ident):
    if ident is None:
        return "handler not observed"
    frame = sys._current_frames().get(ident)
    trail = []
    while frame is not None and len(trail) < 9:
        code = frame.f_code
        trail.append(f"{Path(code.co_filename).name}:{frame.f_lineno} {code.co_name}")
        frame = frame.f_back
    return " <- ".join(trail) or "handler exited"


def _background_sample(service):
    """Failure only: match the exact service, never query SQLite or acquire application locks."""
    if service is None:
        return "not observed"
    wb = service.workbench
    queue = _stack(wb.worker.ident) if wb.worker.is_alive() else "stopped"
    store = service.assistant.store
    scheduler = "not observed"
    for ident, frame in sys._current_frames().items():
        current = frame
        while current is not None:
            if (current.f_code.co_name == "background" and current.f_globals is serve.__globals__
                    and current.f_locals.get("store") is store):
                scheduler = _stack(ident)
                break
            current = current.f_back
        if scheduler != "not observed":
            break
    return f"queue={queue}; reminder={scheduler} (stack samples, not lock ownership)"


def _new_outcome(error):
    if not isinstance(error, sqlite3.Error):
        return "non-SQLite exception"
    code = getattr(error, "sqlite_errorcode", None)
    return {sqlite3.SQLITE_BUSY: "SQLITE_BUSY", sqlite3.SQLITE_LOCKED: "SQLITE_LOCKED",
            sqlite3.SQLITE_IOERR: "SQLITE_IOERR"}.get(code & 0xff if type(code) is int else None,
                                                    "other SQLite error")


class WorkbenchSeedTrace:
    def __init__(self):
        self._active, self._guard = {}, Lock()
        self._sequence, self._thread = count(1), local()

    def _phase(self, trace, phase, *, handler=None):
        if trace is not None:
            with self._guard:
                trace["phases"].append((phase, monotonic() - trace["start"]))
                if handler is not None:
                    trace["handler"] = handler

    def _finish(self, trace, outcome):
        if trace is not None:
            with self._guard:
                trace["outcome"] = outcome
                late = trace["failed"]
            if late:
                # A timed-out HTTP client cannot tell whether the existing
                # write later succeeded. No waiting, new reads or POST retries.
                print(f"Source Workbench seed {trace['token']} late outcome: {outcome}", flush=True)
                if (probe := trace["commit"]) is not None:
                    print(f"Source Workbench seed {trace['token']} late SQLite interval: "
                          f"{probe.snapshot()}; {probe.cpu_snapshot()}", flush=True)

    @contextmanager
    def observe(self):
        receive, new, reply = Handler.do_POST, Workbench.new, Handler.reply

        def handle(handler):
            trace = None
            if handler.path == "/api/tasks":
                with self._guard:
                    trace = self._active.get(handler.headers.get(_TOKEN))
                    if trace is not None and trace["port"] != handler.server.server_port:
                        trace = None
                    if trace is not None:
                        trace["service"] = handler.server
            self._thread.trace = trace
            self._phase(trace, "handler_dispatch", handler=get_ident())
            try:
                return receive(handler)
            finally:
                self._phase(trace, "handler_exit")
                self._thread.trace = None

        def create(workbench, payload):
            trace = getattr(self._thread, "trace", None)
            self._phase(trace, "workbench_new_enter")
            try:
                probe = trace["commit"] if trace is not None else None
                receipt = (new(workbench, payload) if probe is None else
                           probe.observe(workbench.db, new, workbench, payload))
            except Exception as exc:
                self._finish(trace, _new_outcome(exc))
                raise
            self._finish(trace, "workbench_new_returned")
            self._phase(trace, "workbench_new_returned")
            return receipt

        def respond(handler, status, body, *args, **kwargs):
            trace = getattr(self._thread, "trace", None)
            self._phase(trace, f"response_{int(status)}_enter")
            receipt = reply(handler, status, body, *args, **kwargs)
            self._phase(trace, f"response_{int(status)}_returned")
            return receipt

        with ExitStack() as stack:
            stack.enter_context(patch.object(Handler, "do_POST", handle))
            stack.enter_context(patch.object(Workbench, "new", create))
            stack.enter_context(patch.object(Handler, "reply", respond))
            yield self

    def create(self, port, label="核对合成资料", expected=1, *, _client_timeout=5, _trace_commit=False):
        # Only the three-file correction fixture opts in. No new observer,
        # connection, query, retry, or output for other successful seed requests.
        probe = None
        if _trace_commit:
            from evidence.browser.pending_sqlite_commit import PendingCommit
            probe = PendingCommit("workbench seed")
        token = str(next(self._sequence))
        trace = {"start": monotonic(), "phases": [], "handler": None, "token": token,
                 "port": port, "service": None, "outcome": None, "failed": False, "commit": probe}
        with self._guard:
            self._active[token] = trace
        try:
            with closing(HTTPConnection("127.0.0.1", port, timeout=_client_timeout)) as conn:
                self._phase(trace, "client_post")
                conn.request("POST", "/api/tasks",
                             json.dumps({"instruction": label, "expected": expected}).encode(),
                             {"Content-Type": "application/json", _TOKEN: token})
                self._phase(trace, "client_wait_status")
                response = conn.getresponse()
                self._phase(trace, "client_wait_body")
                row = json.loads(response.read())
                if response.status != 201:
                    raise AssertionError(f"keyboard task seed expected HTTP 201, got {response.status}")
                return row["batch_id"]
        except (OSError, HTTPException) as error:
            with self._guard:
                phases = ", ".join(f"{name}={elapsed:.3f}s" for name, elapsed in trace["phases"])
                trace["failed"] = True
                stack = _stack(trace["handler"])
                interval = (f"seed SQLite interval: {probe.snapshot()}; {probe.cpu_snapshot()}; "
                            if probe is not None else "")
                service, outcome = trace["service"], trace["outcome"] or "not returned; not waiting"
            background = _background_sample(service)
            error.add_note(f"Source Workbench seed {token}: {phases}; thread at failure: {stack}; "
                           f"create outcome: {outcome}; {interval}same-service background: {background}")
            raise
        finally:
            with self._guard:
                self._active.pop(token, None)
