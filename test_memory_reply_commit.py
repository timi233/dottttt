"""An in-flight ordinary reply cannot publish against an obsolete note snapshot."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import patch
from uuid import uuid4
import os
import sys
import unittest

from assistant_api import ROOT
from assistant_desktop import AssistantAPI as Client
from assistant_store import AssistantStore
from test_memory_guard import guard
from test_memory_tracked_restart import ALPHA, OLD, EDIT, HISTORICAL_ECHO, _recording_model, _read_notes
from test_task_alerts import running_service

NOTES = ROOT + "/memory"
CHANGED = "Saved notes changed while I was answering. Please ask again."


@contextmanager
def hold_reply(tracked):
    """Pause after a synthetic HTTP provider reply, just before its first store write."""
    ready, resume = Event(), Event()
    method = "_complete_turn" if tracked else "append"
    original = getattr(AssistantStore, method)

    def delay(store, *args, **kwargs):
        if args[-1] == HISTORICAL_ECHO:
            ready.set()
            if not resume.wait(12):
                raise AssertionError("fixture did not release a pending reply")
        return original(store, *args, **kwargs)

    with patch.object(AssistantStore, method, delay):
        try:
            yield ready, resume
        finally:
            resume.set()


class MemoryReplyCommit(unittest.TestCase):
    def exercise(self, tracked):
        db = Path(self.enterContext(TemporaryDirectory())) / "fixture.sqlite"
        with _recording_model() as (url, captures):
            def boot():
                return running_service(db, model="benchmark-memory-fixture", model_url=url)

            with boot() as port:
                c = Client(port)
                note = c.request(NOTES, {"text": OLD})
                first, second = [ROOT + "/threads/" + c.request(ROOT + "/threads", {"title": "same"})["id"]
                                 for _ in range(2)]
                old_turn = c.chat_post(first + "/turns", {"id": str(uuid4()), "text": ALPHA})
                self.assertEqual(old_turn["messages"][-1]["text"], HISTORICAL_ECHO)
                route = second + "/turns" if tracked else second
                payload = {"id": str(uuid4()), "text": ALPHA} if tracked else {"text": ALPHA}
                with ThreadPoolExecutor(1) as pool, hold_reply(tracked) as (ready, resume):
                    pending = pool.submit(Client(port).chat_post, route, payload)
                    self.assertTrue(ready.wait(6))
                    wire = captures()[-1]
                    self.assertEqual(_read_notes(wire["messages"]), ([ALPHA], [OLD]))
                    c.request(NOTES, {**guard(note), **({"text": EDIT} if tracked else {"delete": True})})
                    resume.set()
                    result = pending.result(6)
                self.assertEqual([m["text"] for m in result["messages"]], [ALPHA, CHANGED])
                self.assertEqual(c.request(first)["messages"], old_turn["messages"])
                self.assertEqual(len(captures()), 2)

            with boot() as port:
                c = Client(port)
                self.assertEqual([n["text"] for n in c.request(ROOT)["memory"]], [EDIT] if tracked else [])
                self.assertEqual(c.request(first)["messages"], old_turn["messages"])
                self.assertEqual(c.request(second)["messages"], result["messages"])
                if tracked:
                    self.assertEqual(c.chat_post(route, payload), result)
                self.assertEqual(len(captures()), 2)

    def test_edit_while_tracked_reply_is_about_to_commit(self):
        self.exercise(True)

    def test_delete_while_ordinary_legacy_reply_is_about_to_commit(self):
        self.exercise(False)

    @unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "native X11 display required")
    def test_rendered_desktop_edits_pending_answer(self):
        import gc
        import tkinter as tk
        from weakref import ref
        import traceback
        import windows_launcher
        from evidence.desktop.test_ordinary_memory_native import OrdinaryMemoryNative

        db = Path(self.enterContext(TemporaryDirectory())) / "desktop.sqlite"
        with _recording_model() as (url, captures):
            with running_service(db, model="benchmark-memory-fixture", model_url=url) as port:
                client = Client(port)
                client.request(NOTES, {"text": OLD})
                identifier = client.request(ROOT + "/threads", {"title": "fixture"})["id"]
                path = ROOT + "/threads/" + identifier
                root = tk.Tk()
                owners = [ref(root)]
                errors, step = [], [0]
                real = windows_launcher.InstalledWindow
                with hold_reply(True) as (ready, resume):
                    def construct(*args, **kwargs):
                        app = real(*args, **kwargs)
                        owners.append(ref(app))
                        until = monotonic() + 10

                        def poll():
                            try:
                                self.assertLess(monotonic(), until, "desktop did not settle at " + str(step))
                                if step[0] == 0 and app.snapshot and app.chat_id == identifier:
                                    app.compose.insert("1.0", ALPHA)
                                    app.send_button.invoke()
                                    step[0] = 1
                                elif step[0] == 1 and ready.is_set():
                                    self.assertEqual(_read_notes(captures()[0]["messages"]), ([ALPHA], [OLD]))
                                    OrdinaryMemoryNative().edit_dialog(app, "编辑所选", title="编辑记忆",
                                                                      default=OLD, value=EDIT)
                                    step[0] = 2
                                elif step[0] == 2 and [n["text"] for n in client.request(ROOT)["memory"]] == [EDIT]:
                                    resume.set()
                                    step[0] = 3
                                elif (step[0] == 3 and not app.active
                                      and CHANGED in app.history.get("1.0", "end-1c")):
                                    self.assertNotIn(OLD, app.history.get("1.0", "end-1c"))
                                    step[0] = 4
                                    root.quit()
                                    return
                                root.after(35, poll_ref())
                            except Exception:
                                errors.append(traceback.format_exc())
                                resume.set()
                                root.quit()
                        # The registered event owns its callback until it fires. Do not
                        # retain the view/root in a self-recursive function cell.
                        poll_ref = ref(poll)
                        root.after(50, poll)
                        return app

                    try:
                        with patch.object(windows_launcher, "InstalledWindow", construct):
                            windows_launcher.run_gui(port, root=root)
                    finally:
                        # Tcl widgets/dialogs may contain cycles after destroy. Retire
                        # them here on their creating thread, before a restarted service
                        # (or another test's HTTP worker) gets a chance to run GC.
                        root = None
                        gc.collect()
                self.assertTrue(all(owner() is None for owner in owners),
                                "destroyed memory fixture still owns a Tcl window")
                self.assertEqual(errors, [])
                self.assertEqual(step, [4])
            with running_service(db) as port:
                client = Client(port)
                self.assertEqual([x["text"] for x in client.request(path)["messages"]], [ALPHA, CHANGED])
                self.assertEqual([x["text"] for x in client.request(ROOT)["memory"]], [EDIT])
                self.assertEqual(len(captures()), 1)
