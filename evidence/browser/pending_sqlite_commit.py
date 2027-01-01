"""Bounded failure-only timing of one existing synthetic HTTP worker's actual COMMIT."""
import sqlite3
import sys
import time
from pathlib import Path
from threading import Lock, get_ident
from time import monotonic_ns

from evidence.browser.workbench_seed_trace import _background_sample, _new_outcome
from server import Handler


def service_peer_snapshot(service, *, exclude_ident=None):
    """Same disposable server only; stack snapshots, never lock attribution.

    At an existing diagnostic boundary, retain a small set of
    peers which are actually inside this server's real serve() dispatch.
    No additional database read, network request, application lock, or local
    payload is accessed. Socket/port, paths, IDs and frame locals aren't
    emitted. A sleeping or blocked peer is not evidence it owns a lock.
    """
    observations = []
    overflow = False
    dispatch = Handler.serve.__code__
    for ident, head in sys._current_frames().items():
        if ident == exclude_ident:
            continue
        frame = head
        for _ in range(40):
            if frame is None:
                break
            if frame.f_code is dispatch:
                handler = frame.f_locals.get("self")
                if getattr(handler, "server", None) is service:
                    method = getattr(handler, "command", None)
                    path = getattr(handler, "path", None)
                    if method not in ("GET", "POST") or not isinstance(path, str):
                        break
                    if len(observations) >= 3:
                        overflow = True
                        break
                    # Only classify known local route families. Never log the
                    # actual path, even when no exact route pattern matches.
                    category = ("overview" if path == "/api/assistant" else
                                "tasks" if path == "/api/tasks" else
                                "conversation" if path.startswith("/api/assistant/threads/") else
                                "task-detail" if path.startswith("/api/tasks/") else "other-local")
                    trace = []
                    current = head
                    for _ in range(6):
                        if current is None:
                            break
                        code = current.f_code
                        trace.append(f"{Path(code.co_filename).name}:{current.f_lineno} {code.co_name}")
                        current = current.f_back
                    observations.append(f"{method}:{category} " + " <- ".join(trace))
                break
            frame = frame.f_back
    peers = " | ".join(sorted(observations)) or "no active same-service peer dispatch"
    if overflow:
        peers += " | additional peers omitted"
    # Do not claim to know lock custody or whether storage is stalled.
    return (peers + "; " + _background_sample(service) +
            "; peer activity only, not lock ownership")[:3600]


def _thread_cpu_ns():
    """Read only the current worker's CPU clock; never infer an absent sample."""
    try:
        return time.thread_time_ns()
    except (OSError, NotImplementedError, AttributeError):
        return None


class PendingCommit:
    def __init__(self, label):
        if label not in ("create", "first turn", "lost turn", "explicit link", "workbench seed", "corrected upload"):
            raise ValueError("unknown test operation")
        self.label = label
        self.guard = Lock()
        self.started = self.ended = None
        self.cpu_started = self.cpu_ended = None
        self.claimed = self.failed = self.peer_sampled = False
        self.turn_worker = None
        self.state = "operation not entered"

    def observe(self, connection, operation, *args, **kwargs):
        with self.guard:
            selected = not self.claimed
            self.claimed = True
        if not selected:
            return operation(*args, **kwargs)
        # Do not remove or replace someone else's profiler. Observe only this
        # worker and this real Connection.commit; never inspect SQL or arguments.
        if sys.getprofile() is not None:
            with self.guard:
                self.state = "observer unavailable"
            return operation(*args, **kwargs)
        with self.guard:
            self.state = "before commit"

        def profile(frame, event, method):
            if (event not in ("c_call", "c_return", "c_exception")
                    or getattr(method, "__self__", None) is not connection
                    or getattr(method, "__name__", None) != "commit"):
                return
            with self.guard:
                if event == "c_call":
                    self.started, self.state = monotonic_ns(), "inside commit; cause unknown"
                    self.cpu_started = _thread_cpu_ns()
                    if self.label == "first turn":
                        self.turn_worker = get_ident()
                else:
                    self.cpu_ended = _thread_cpu_ns()
                    self.ended = monotonic_ns()
                    self.state = "commit returned" if event == "c_return" else "commit raised"

        sys.setprofile(profile)
        try:
            return operation(*args, **kwargs)
        except sqlite3.Error as error:
            with self.guard:
                if self.state == "commit raised":
                    self.state = "commit raised " + _new_outcome(error)
            raise
        finally:
            sys.setprofile(None)
            with self.guard:
                if self.state == "before commit":
                    self.state = "operation exited before commit"
                report = self._snapshot() if self.failed else None
                cpu_report = self._cpu_snapshot() if self.failed else None
            if report:
                print(self.label + " after failed gate: " + report, flush=True)
                print(self.label + " after failed gate timing: " + cpu_report, flush=True)

    def _snapshot(self):
        if self.started is None:
            return self.state
        elapsed = ((self.ended if self.ended is not None else monotonic_ns()) - self.started) // 1000000
        return f"{self.state}, commit_ms={elapsed}"

    def _cpu_snapshot(self):
        # The observer may be called on the test's main thread while the
        # create worker is still blocked. Never substitute that thread's CPU
        # time, or present an inferred split of the pending COMMIT duration.
        if self.cpu_started is None or self.cpu_ended is None:
            return "commit worker CPU sample unavailable; cause unknown"
        delta = self.cpu_ended - self.cpu_started
        if delta < 0:
            return "commit worker CPU sample unavailable; cause unknown"
        return f"commit worker CPU_us={delta // 1000}; cause unknown"

    def failed_turn_peers(self, service):
        """Sample once only after the gate fails, bracketed by the same pending COMMIT."""
        with self.guard:
            if (not self.failed or self.peer_sampled or self.turn_worker is None
                    or self.ended is not None):
                return None
            started, worker = self.started, self.turn_worker
            self.peer_sampled = True
        # Never hold this guard during stack collection: the worker must
        # remain free to report its real commit return. Exclude the observed
        # handler itself; neither a peer nor its absence establishes causation.
        try:
            peers = service_peer_snapshot(service, exclude_ident=worker)
        except Exception:
            return None  # never mask the original failed browser assertion
        with self.guard:
            return peers if self.started == started and self.ended is None else None

    def cpu_snapshot(self):
        """CPU interval of the exact completed C commit, if observable."""
        with self.guard:
            return self._cpu_snapshot()

    def snapshot(self):
        """Read-only observation; don't mark an otherwise passing test failed."""
        with self.guard:
            return self._snapshot()

    def after_failure(self):
        with self.guard:
            self.failed = True
            return self._snapshot()
