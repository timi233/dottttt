"""Real Tk/loopback HTTP/SQLite routing and withdrawal (no model or output simulation).

The observational host returns no text and cannot grant access. The ordinary
client creates/reads the real synthetic batches; verified-host acceptance is
tested separately by its owner.
"""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, ChatAttachment, ChatAttachmentBatch, submit_chat_attachments
from native_attachment_review import install_entry
from test_task_alerts import running_service


class Ticket:
    def __init__(self):
        self.live = True
        self.closes = 0

    def current(self):
        return self.live

    def close(self):
        self.closes += 1
        self.live = False


class Observer:
    def __init__(self, app):
        self.app = app
        self.opens = []
        self.ticket = None

    def owns(self, app):
        return app is self.app

    def open(self, app, thread, task, revision):
        assert self.owns(app)
        self.opens.append((thread, task, revision))
        return self.ticket


@unittest.skipUnless(os.environ.get("DISPLAY"), "requires an actual Tk/X11 display")
class EntryInOrdinaryWindow(unittest.TestCase):
    def test_default_denied_routing_switch_hide_and_precise_erasure(self):
        import tkinter as tk
        root = tk.Tk()
        try:
            with TemporaryDirectory() as td, running_service(Path(td, "fixture.sqlite")) as port, \
                    patch("server.ask_model", side_effect=AssertionError("model not permitted")) as model:
                api = AssistantAPI(port)
                other, owner = [api.request(BASE + "/threads", {"title": "同名合成会话"})["id"] for _ in range(2)]
                def batch(thread, marker):
                    items = []
                    for i in range(1, 4):
                        raw = f"负责人：{marker}{i}".encode()
                        items.append(ChatAttachment(str(i), "同名.txt", raw, sha256(raw).hexdigest()))
                    return submit_chat_attachments(api, ChatAttachmentBatch(thread,
                                    "每份附件的负责人是谁？", uuid4().hex, tuple(items)), [])[0]
                foreign, own = batch(other, "乙"), batch(owner, "甲")
                def wait(predicate):
                    end = monotonic() + 8
                    while monotonic() < end:
                        root.update()
                        if predicate():
                            return
                        sleep(.015)
                    self.fail("actual desktop did not settle")
                wait(lambda: all(api.task(t)["state"] == "complete" for t in (foreign, own)))
                app = AssistantWindow(root, api)
                wait(lambda: app.chat_id is not None and not app.active)
                app.activate(owner)
                wait(lambda: app.attachment_history_rows == ((own, "complete"),))
                watch = Observer(app)
                self.assertIsNone(getattr(app, "_native_attachment_review_entry", None))
                self.assertIsNone(install_entry(app, Observer(None)))
                entry = install_entry(app, watch)
                self.assertIsNotNone(entry)
                self.assertIsNone(install_entry(app, watch))
                self.assertFalse(entry.button.winfo_viewable())
                self.assertEqual(watch.opens, [])
                def show():
                    if not app.attachment_history_open:
                        app.attachment_history_button.invoke()
                    wait(entry.button.winfo_viewable)
                def text():
                    return app.attachment_card.get("1.0", "end-1c")
                show()
                # No host body read, no attempt when a different window owns the host.
                watch.app = None
                entry.button.invoke()
                self.assertEqual(watch.opens, [])
                watch.app = app
                entry.button.invoke()
                self.assertEqual(watch.opens, [(owner, own, app.attachment_card_revision)])
                self.assertNotIn("甲1", text())
                self.assertNotIn("乙1", text())
                self.assertIn("未能打开", app.status.get())
                # A scoped lifecycle-only ticket never generates/paints content.
                first = watch.ticket = Ticket()
                entry.button.invoke()
                self.assertEqual(entry.button["text"], "结束本次核对")
                app.activate(other)
                self.assertEqual(first.closes, 1)  # before a Tk poll can run
                app.activate(owner)  # same title and task on return; old scope cannot resume
                wait(lambda: app.attachment_history_rows == ((own, "complete"),))
                self.assertEqual(first.closes, 1)
                show()
                second = watch.ticket = Ticket()
                entry.button.invoke()
                entry.revoke(first)  # delayed A notification after a new A ticket
                self.assertEqual(second.closes, 0)
                self.assertEqual(entry.button["text"], "结束本次核对")
                app.attachment_history_button.invoke()
                self.assertEqual(second.closes, 1)
                show()
                third = watch.ticket = Ticket()
                entry.button.invoke()
                app.tabs.select(app.panels["memory"][0])
                root.update()
                self.assertEqual(third.closes, 1)
                self.assertFalse(entry.button.winfo_viewable())
                app.tabs.select(app.chat_tab)
                show()
                fourth = watch.ticket = Ticket()
                entry.button.invoke()
                app.attachment_read.invoke()  # ordinary read replaces the scoped ticket
                self.assertEqual(fourth.closes, 1)
                wait(lambda: "甲1" in text())
                entry.revoke()
                self.assertIn("甲1", text())  # old invalidation mustn't erase ordinary result
                fifth = watch.ticket = Ticket()
                entry.button.invoke()
                # Actual plain Tk view probe, not a synthetic source or host result.
                app._card_text("temporary-card-marker")
                fifth.live = False
                wait(lambda: "temporary-card-marker" not in text())
                self.assertEqual(fifth.closes, 1)
                sixth = watch.ticket = Ticket()
                entry.button.invoke()
                entry.close()
                self.assertEqual(sixth.closes, 1)
                self.assertIsNone(app._attachment_card_invalidation)
                self.assertIsNone(app._native_attachment_review_entry)
                self.assertIsNotNone(install_entry(app, watch))
                self.assertEqual(len(api.tasks()), 2)
                model.assert_not_called()
                wait(lambda: not app.active)
        finally:
            for timer in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(timer)
            root.destroy()
