"""Observe one synthetic, user-confirmed task link. No DB or network probes."""
from contextlib import ExitStack, contextmanager
from threading import Lock, get_ident
from unittest.mock import patch

from evidence.browser.pending_sqlite_commit import PendingCommit
from evidence.browser.workbench_seed_trace import _stack
from server import CHAT_TASK_LINKS_ROUTE


class ExplicitLinkProbe:
    def __init__(self, server, thread, task):
        self.wb, self.thread, self.task = server.workbench, thread, task
        self.origin = f"http://127.0.0.1:{server.server_port}"
        self.url = f"{self.origin}/api/assistant/threads/{thread}/task-links"
        self.lock, self.events, self.workers = Lock(), [], {}
        self.commit = PendingCommit("explicit link")

    def note(self, label):
        with self.lock:
            if len(self.events) < 32:
                self.events.append(label)

    def browser(self, stage, request):
        if request.url == self.url and request.method in ("GET", "POST"):
            self.note(f"browser-{request.method}-{stage}")
        elif (request.method == "POST" and request.url.startswith(self.origin + "/") and
              CHAT_TASK_LINKS_ROUTE.fullmatch(request.url[len(self.origin):])):
            self.note("browser-POST-other-thread-" + stage)

    def snapshot(self):
        with self.lock:
            # A stack is only a sample of the worker for this exact endpoint,
            # never evidence of lock ownership. No paths, payloads or task IDs.
            return {"events": tuple(self.events),
                    "active": tuple((kind, _stack(ident)) for ident, kind in self.workers.items())}

    @contextmanager
    def observe(self, page=None):
        read, write = self.wb.chat_task_links, self.wb.link_chat_task

        def call(kind, operation, args, classify):
            ident = get_ident()
            with self.lock:
                self.workers[ident] = kind
            self.note(kind + "-entered")
            try:
                result = (self.commit.observe(self.wb.db, operation, *args) if kind == "post-exact"
                          else operation(*args))
                self.note(kind + "-" + classify(result))
                return result
            except Exception:
                self.note(kind + "-error")
                raise
            finally:
                with self.lock:
                    self.workers.pop(ident)

        def post(thread, payload):
            if thread != self.thread:
                return write(thread, payload)
            kind = "post-exact" if payload == {"task_id": self.task} else "post-other"
            return call(kind, write, (thread, payload),
                        lambda result: "receipt-match" if result == {"task_id": self.task} else "receipt-other")

        def get(thread):
            if thread != self.thread:
                return read(thread)
            def rows(value):
                result = value.get("tasks") if isinstance(value, dict) else None
                if result == []:
                    return "empty"
                # An inline collecting card deliberately has no Workbench link.
                if result == [{"task_id": self.task, "state": "collecting"}]:
                    return "exact-noninline"
                return "other"
            return call("get", read, (thread,), rows)

        with ExitStack() as cleanup:
            cleanup.enter_context(patch.object(self.wb, "link_chat_task", post))
            cleanup.enter_context(patch.object(self.wb, "chat_task_links", get))
            if page is not None:
                for event, handler in (
                    ("request", lambda req: self.browser("request", req)),
                    ("response", lambda res: self.browser(f"headers-{res.status}", res.request)),
                    ("requestfinished", lambda req: self.browser("finished", req)),
                    ("requestfailed", lambda req: self.browser("failed", req)),
                ):
                    page.on(event, handler)
                    cleanup.callback(page.remove_listener, event, handler)
            yield self
