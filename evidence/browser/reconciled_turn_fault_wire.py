"""Inject the exact real browser turn's reply loss after durable commit.

Private disposable test service only. No Playwright route.fetch(), secondary
POST, simulated success, test-model inference or production changes.
"""
from contextlib import contextmanager
from threading import Event, local
from unittest.mock import patch

from assistant_api import AssistantAPI
from server import Handler


class ReconciledTurnFault:
    def __init__(self):
        self.posts = []
        self.receipts = []
        self.checks = []
        self.held = Event()
        self.release = Event()


@contextmanager
def reconciled_turn_fault(server, thread, *, explicit=False):
    fault, active = ReconciledTurnFault(), local()
    path = "/api/assistant/threads/" + thread + "/turns"
    original_handle, original_reply = AssistantAPI.handle, Handler.reply

    def handle(service, method, route, payload=None):
        if service is server.assistant and method == "POST" and route == path:
            # The actual ordinary handler receives the browser's one original
            # request. We do not perform an independent send or bypass commit.
            fault.posts.append(payload)
            active.payload = payload
        return original_handle(service, method, route, payload)

    def reply(handler, status, body, *args, **kwargs):
        if handler.server is not server:
            return original_reply(handler, status, body, *args, **kwargs)
        if handler.command == "POST" and handler.path == path:
            payload = getattr(active, "payload", None)
            turn = body.get("turn", {}) if isinstance(body, dict) else {}
            saved = turn.get("user_message") or {}
            if (status == 200 and isinstance(payload, dict) and turn.get("id") == payload.get("id")
                    and turn.get("thread_id") == saved.get("thread_id") == thread
                    and saved.get("role") == "user" and saved.get("text") == payload.get("text")
                    and saved.get("id")):
                # Real ordinary API returns only after SQLite commit. Deliberate
                # socket close here loses only the receipt, never the write.
                fault.receipts.append({"id":turn["id"], "message_id":saved["id"]})
                handler.close_connection = True
                return
        elif handler.command == "GET" and handler.path.startswith(path + "/"):
            fault.checks.append(handler.path)
            # Independent fault on the *real* exact read, not route.fetch().
            if explicit and status == 200:
                step = len(fault.checks)
                if step == 1:
                    status, body = 503, {"error": "Synthetic local status outage"}
                elif step == 2:
                    body = {**body, "turn": {**body["turn"], "id": "a578cb97-c513-4a54-825a-6150817cee31"}}
                elif step == 3:
                    fault.held.set()
                    if not fault.release.wait(12):
                        raise AssertionError("original status response fixture never released")
        return original_reply(handler, status, body, *args, **kwargs)

    with patch.object(AssistantAPI, "handle", handle), patch.object(Handler, "reply", reply):
        try:
            yield fault
        finally:
            fault.release.set()
