"""Trace a single disposable keyboard fixture POST, never retry it.

The actual Workbench and HTTP handler still run. These hooks are installed by
the source-backed keyboard tests only, never an installed application.
"""
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection, HTTPException
from itertools import count
import json
from pathlib import Path
import sys
from threading import Lock, get_ident, local
from time import monotonic
from unittest.mock import patch

from server import Handler, Workbench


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

    @contextmanager
    def observe(self):
        receive, new, reply = Handler.do_POST, Workbench.new, Handler.reply

        def handle(handler):
            trace = None
            if handler.path == "/api/tasks":
                with self._guard:
                    trace = self._active.get(handler.headers.get(_TOKEN))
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
            receipt = new(workbench, payload)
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

    def create(self, port, label="核对合成资料", expected=1, *, _client_timeout=5):
        token = str(next(self._sequence))
        trace = {"start": monotonic(), "phases": [], "handler": None}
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
                stack = _stack(trace["handler"])
            error.add_note(f"Source Workbench seed {token}: {phases}; thread at failure: {stack}")
            raise
        finally:
            with self._guard:
                self._active.pop(token, None)
