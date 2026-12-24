"""One disposable receipt on the original upload connection; never resend a POST."""
from contextlib import ExitStack, contextmanager
from threading import Lock, Timer, get_ident, local
from time import monotonic
from unittest.mock import patch

from evidence.browser.workbench_seed_trace import _background_sample, _stack
from inbox import Inbox
from server import Handler, Workbench


@contextmanager
def mismatched_upload_wire(server, key, digest):
    path = "/api/tasks/" + key + "/files"
    phases, guard = [], Lock()
    timed = []
    started = monotonic()
    active, sampled = set(), []
    scope = local()
    receive, reply = Handler.do_POST, Handler.reply
    admit, upload = Handler._ordinary_admit_storage, Workbench.upload
    receive_file, transaction = Inbox._receive_to_batch, Inbox._transaction

    def mark(phase):
        with guard:
            if len(phases) < 64:
                phases.append(phase)
                timed.append(f"{round((monotonic()-started)*1000)}ms:{phase}")

    def sample(ident):
        # Snapshot the exact original worker during the existing 5s gate,
        # not after a later timeout might have hidden the actual wait. No
        # database/HTTP calls, stack locals, paths, credentials, or body.
        with guard:
            if ident in active and not sampled:
                sampled.append(_stack(ident))

    def phase(label, call, *args, **kwargs):
        if not getattr(scope, "active", False):
            return call(*args, **kwargs)
        mark(label + "-enter")
        try:
            result = call(*args, **kwargs)
        except BaseException:
            mark(label + "-raised")
            raise
        mark(label + "-return")
        return result

    def post(handler):
        if handler.server is not server or handler.path != path:
            return receive(handler)
        ident = get_ident()
        with guard:
            active.add(ident)
        scope.active = True
        mark("server-post")
        timer = Timer(2, sample, args=(ident,))
        timer.daemon = True
        timer.start()
        try:
            return receive(handler)
        finally:
            timer.cancel()
            mark("server-post-return")
            scope.active = False
            with guard:
                active.discard(ident)

    def admitted(handler):
        # Admission is reached only after the actual body was read and parsed.
        return phase("parsed-storage-admit", admit, handler)

    def uploaded(workbench, selected, payload):
        if workbench is not server.workbench or selected != key:
            return upload(workbench, selected, payload)
        return phase("workbench-upload", upload, workbench, selected, payload)

    def received(core, task_scope, task, *a, **kw):
        if core is not server.workbench.core or task != key:
            return receive_file(core, task_scope, task, *a, **kw)
        return phase("inbox-receive", receive_file, core, task_scope, task, *a, **kw)

    @contextmanager
    def transacted(core, *, write):
        if core is not server.workbench.core or not getattr(scope, "active", False):
            with transaction(core, write=write):
                yield
            return
        label = "inbox-write" if write else "inbox-read"
        mark(label + "-begin")
        try:
            with transaction(core, write=write):
                mark(label + "-admitted")
                yield
                mark(label + "-before-settle")
        except BaseException:
            mark(label + "-raised")
            raise
        mark(label + "-settled")

    def send(handler, status, body, *a, **kw):
        if handler.server is not server or handler.command != "POST" or handler.path != path:
            return reply(handler, status, body, *a, **kw)
        # Do not fabricate a valid response if the original write failed, or
        # overwrite an unexpected receipt. The browser test requires this mark.
        files = body.get("files") if type(body) is dict else None
        if (status == 200 and type(files) is list and body.get("batch_id") == key and
                len(files) == 1 and type(files[0]) is dict and files[0].get("sha256") == digest):
            body = {**body, "files": [{**files[0], "sha256": "0" * 64}]}
            mark("exact-receipt-altered")
        else:
            mark("original-receipt-unexpected")
        result = reply(handler, status, body, *a, **kw)
        # Handler.reply returning is *not* evidence a browser received bytes.
        mark("reply-returned")
        return result

    with ExitStack() as hooks:
        hooks.enter_context(patch.object(Handler, "do_POST", post))
        hooks.enter_context(patch.object(Handler, "reply", send))
        hooks.enter_context(patch.object(Handler, "_ordinary_admit_storage", admitted))
        hooks.enter_context(patch.object(Workbench, "upload", uploaded))
        hooks.enter_context(patch.object(Inbox, "_receive_to_batch", received))
        hooks.enter_context(patch.object(Inbox, "_transaction", transacted))
        try:
            yield mark, phases
        except Exception as error:
            with guard:
                details = ", ".join(timed)
                earlier = sampled[0] if sampled else "not observed"
                current = (_stack(next(iter(active))) if len(active) == 1 else
                           "multiple active handlers" if active else "none active")
            error.add_note("Upload receipt phases (one original connection): " + details)
            error.add_note(f"Exact upload worker sampled at 2s: {earlier}; at failure: {current}; "
                           f"same-service background: {_background_sample(server)}")
            raise
