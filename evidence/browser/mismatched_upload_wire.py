"""One disposable receipt on the original upload connection; never resend a POST."""
from contextlib import ExitStack, contextmanager
from threading import Lock
from unittest.mock import patch

from server import Handler


@contextmanager
def mismatched_upload_wire(server, key, digest):
    path = "/api/tasks/" + key + "/files"
    phases, guard = [], Lock()
    receive, reply = Handler.do_POST, Handler.reply

    def mark(phase):
        with guard:
            if len(phases) < 32:
                phases.append(phase)

    def post(handler):
        if handler.server is server and handler.path == path:
            mark("server-post")
        return receive(handler)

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
        try:
            yield mark, phases
        except Exception as error:
            with guard:
                error.add_note("Upload receipt phases (one original connection): " + ", ".join(phases))
            raise
