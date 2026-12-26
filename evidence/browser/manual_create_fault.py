"""Response-only faults on a disposable server's actual manual-create POST."""
from contextlib import contextmanager
from threading import Event
from unittest.mock import patch

from assistant_desktop import BASE
from server import Handler


@contextmanager
def hold_create_reply(server, title, old_id, outcome):
    if outcome not in {"disconnect", "unavailable", "malformed", "old_row"}:
        raise ValueError("unknown create fault")
    release, phases = Event(), []
    original = Handler.reply

    def respond(handler, status, body, html=False):
        if (handler.server is not server or handler.command != "POST"
                or handler.path != BASE + "/threads"):
            return original(handler, status, body, html)
        # Only a valid receipt from this test's real new_thread write qualifies.
        if (status != 200 or not isinstance(body, dict) or body.get("title") != title
                or not body.get("id") or body["id"] == old_id):
            phases.append("unexpected-create-reply")
            return original(handler, status, body, html)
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
            return original(handler, 503, {"error": "Synthetic late 503"})
        if outcome == "old_row":
            return original(handler, 200, {"id": old_id, "title": title})
        # The ordinary JSON serializer cannot produce deliberately broken JSON.
        handler._ordinary_release_storage()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", "1")
        handler.end_headers()
        handler.wfile.write(b"{")

    with patch.object(Handler, "reply", respond):
        try:
            yield release, phases
        finally:
            release.set()
