"""Failure-only host evidence for the first POST of one synthetic corrected batch."""
from contextlib import ExitStack, contextmanager
from threading import Lock, get_ident
from time import monotonic_ns
from unittest.mock import patch

from evidence.browser.pending_sqlite_commit import PendingCommit
from server import Handler


class FirstUpload:
    def __init__(self):
        self._guard = Lock()
        self._started = monotonic_ns()
        self._phases = {}
        self._failed = self._claimed = False
        self._commit = PendingCommit("corrected upload")

    def _mark(self, name):
        with self._guard:
            self._phases.setdefault(name, (monotonic_ns() - self._started) // 1_000_000)

    def snapshot(self, *, failed=False):
        with self._guard:
            self._failed |= failed
            phases = ", ".join(f"{k}={v}ms" for k, v in self._phases.items())
        return ((phases or "handler not observed") + "; receive transaction: " + self._commit.snapshot()
                + "; server observation only, not browser delivery or a cause")

    @contextmanager
    def observe(self, service, key):
        path = "/api/tasks/" + key + "/files"
        original = Handler.do_POST

        def dispatch(handler):
            if handler.server is not service or handler.path != path:
                return original(handler)
            with self._guard:
                selected = not self._claimed
                self._claimed = True
            if not selected:
                return original(handler)
            self._mark("handler-enter")
            owner = get_ident()
            wb = service.workbench
            core = wb.core

            def phase(call, name):
                def observed(*args, **kwargs):
                    if get_ident() == owner:
                        self._mark(name)
                    return call(*args, **kwargs)
                return observed

            receive = core._receive_to_batch
            def received(scope, target, *args, **kwargs):
                if get_ident() != owner or target != key:
                    return receive(scope, target, *args, **kwargs)
                self._mark("receive-enter")
                # This exact write, not the read-only status transaction which
                # follows it. No new connection, query, request or receipt read.
                result = self._commit.observe(core._db, receive, scope, target, *args, **kwargs)
                self._mark("receive-return")
                return result

            reply = handler.reply
            def responded(code, *args, **kwargs):
                label = ("200" if code == 200 else "non-200")
                self._mark("reply-" + label + "-enter")
                result = reply(code, *args, **kwargs)
                self._mark("reply-" + label + "-return")
                return result

            # Per-handler/instance hooks last for the ORIGINAL worker even if
            # the browser assertion exits first. Never wait for a late result.
            try:
                with ExitStack() as hooks:
                    for obj, name, wrapped in (
                        (handler, "_ordinary_admit_storage", phase(handler._ordinary_admit_storage, "parsed-admit-enter")),
                        (wb, "upload", phase(wb.upload, "upload-enter")),
                        (core, "_receive_to_batch", received),
                        (wb, "status", phase(wb.status, "status-enter")),
                        (handler, "reply", responded),
                    ):
                        hooks.enter_context(patch.object(obj, name, wrapped))
                    return original(handler)
            finally:
                self._mark("handler-exit")
                with self._guard:
                    late = self._failed
                if late:
                    print("Corrected first upload after failed gate: " + self.snapshot(), flush=True)

        with patch.object(Handler, "do_POST", dispatch):
            yield self
