"""Failure-only host evidence for at most three original POSTs of one synthetic batch."""
from contextlib import ExitStack, contextmanager
from threading import Lock, local
from time import monotonic_ns
from unittest.mock import patch

from evidence.browser.pending_sqlite_commit import PendingCommit
from server import Handler


class CorrectedUploads:
    def __init__(self):
        self._guard = Lock()
        self._started = monotonic_ns()
        self._slots = []
        self._failed = False

    def _mark(self, slot, name):
        with self._guard:
            slot[0].setdefault(name, (monotonic_ns() - self._started) // 1_000_000)

    def _describe(self, slot):
        if slot is None:
            return "handler not observed; receive transaction: operation not entered"
        phases, commit = slot
        return (", ".join(f"{k}={v}ms" for k, v in phases.items())
                + "; receive transaction: " + commit.snapshot())

    def snapshot(self, *, failed=False):
        with self._guard:
            self._failed |= failed
            slots = self._slots + [None] * (3 - len(self._slots))
            return ("; ".join(f"server-{i}[{self._describe(slot)}]" for i, slot in enumerate(slots, 1))
                    + "; handler entry order only, not browser delivery or a cause")

    @contextmanager
    def observe(self, service, key):
        path = "/api/tasks/" + key + "/files"
        original = Handler.do_POST
        wb, core = service.workbench, service.workbench.core
        current = local()
        active = 0
        closed = False
        hooks = ExitStack()

        # Install shared-instance hooks ONCE. Even when two HTTP handlers
        # overlap or finish out of order, neither restores another's wrapper
        # or records phases under its neighbour's ordinal.
        def phase(call, name):
            def observed(*args, **kwargs):
                slot = getattr(current, "slot", None)
                if slot is not None:
                    self._mark(slot, name)
                return call(*args, **kwargs)
            return observed

        receive = core._receive_to_batch
        def received(scope, target, *args, **kwargs):
            slot = getattr(current, "slot", None)
            if slot is None or target != key:
                return receive(scope, target, *args, **kwargs)
            self._mark(slot, "receive-enter")
            # Profile only this worker's existing receive (not the later
            # status read). No new connection, query, request or receipt read.
            result = slot[1].observe(core._db, receive, scope, target, *args, **kwargs)
            self._mark(slot, "receive-return")
            return result

        def dispatch(handler):
            nonlocal active
            if handler.server is not service or handler.path != path:
                return original(handler)
            with self._guard:
                selected = not closed and len(self._slots) < 3
                if selected:
                    elapsed = (monotonic_ns() - self._started) // 1_000_000
                    slot = ({"handler-enter": elapsed}, PendingCommit("corrected upload"))
                    self._slots.append(slot)
                    number = len(self._slots)
                    active += 1
            if not selected:
                return original(handler)
            current.slot = slot
            reply = handler.reply
            def responded(code, *args, **kwargs):
                label = ("200" if code == 200 else "non-200")
                self._mark(slot, "reply-" + label + "-enter")
                result = reply(code, *args, **kwargs)
                self._mark(slot, "reply-" + label + "-return")
                return result

            try:
                with (patch.object(handler, "_ordinary_admit_storage",
                                   phase(handler._ordinary_admit_storage, "parsed-admit-enter")),
                      patch.object(handler, "reply", responded)):
                    return original(handler)
            finally:
                self._mark(slot, "handler-exit")
                del current.slot
                with self._guard:
                    late = self._describe(slot) if self._failed else None
                    active -= 1
                    if closed and not active:
                        hooks.close()
                if late:
                    print(f"Corrected server-{number} after failed gate: " + late, flush=True)

        try:
            hooks.enter_context(patch.object(wb, "upload", phase(wb.upload, "upload-enter")))
            hooks.enter_context(patch.object(wb, "status", phase(wb.status, "status-enter")))
            hooks.enter_context(patch.object(core, "_receive_to_batch", received))
            with patch.object(Handler, "do_POST", dispatch):
                yield self
        finally:
            # Never wait for a late handler. Keep its original operation
            # observable, but stop admitting new workers as the scope exits.
            with self._guard:
                closed = True
                if not active:
                    hooks.close()
