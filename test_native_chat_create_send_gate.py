"""Ordinary desktop: do not deliver a draft before the named conversation exists on screen."""
from contextlib import closing
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_desktop import AssistantAPI, BASE, thread_path
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "requires native X11")
class NativeCreateSendGate(unittest.TestCase):
    def setUp(self):
        # The launcher and the real local-service fixtures use worker threads.
        # A destroyed Tk root may still survive in a Python callback cycle;
        # never let the next service's automatic GC finalize that interpreter
        # off its owner thread. This applies only to this test's lifetime.
        gc.collect()
        if gc.isenabled():
            gc.disable()
            self.addCleanup(gc.enable)
        self._native_witnesses = {}
        self.addCleanup(self._assert_owner_released)
        self.addCleanup(gc.collect)

    def _assert_owner_released(self):
        retained = [name for name, witness in self._native_witnesses.items()
                    if witness() is not None]
        self.assertEqual(retained, [], "native create-send fixture retained destroyed Tk objects")

    def exercise(self, bound, action):
        db = Path(self.enterContext(TemporaryDirectory())) / "desktop.sqlite"
        title = "第二个本机会话"
        draft = "仅用于新建期间的合成草稿"
        with closing(AssistantStore(db)) as store:
            before = store.new_thread(title)["id"] if bound else None
        control = AssistantAPI.request
        held, release = Event(), Event()
        created = []
        phase = 0
        states = None

        def wire(api, path, data=None, **kwargs):
            reply = control(api, path, data, **kwargs)
            if path == BASE + "/threads" and data == {"title": title}:
                created.append(reply["id"])
                held.set()
                if not release.wait(8):
                    raise AssertionError("held named conversation receipt was not released")
            return reply

        def driver(app):
            nonlocal phase, states
            if not app.snapshot:
                return False
            if phase == 0:
                if not self._native_witnesses:
                    self._native_witnesses.update(root=ref(app.root), app=ref(app))
                    self._native_witnesses.update({name: ref(value) for name, value in vars(app).items()
                                                   if isinstance(value, app.tk.Variable)})
                if app.active:
                    return False
                self.assertEqual(app.chat_id, before)
                self.assertFalse(app.snapshot["model_enabled"])
                app.compose.insert("1.0", draft)
                with patch("tkinter.simpledialog.askstring", return_value=title):
                    app.new_button.invoke()
            elif phase == 1:
                if not held.is_set():
                    return False
                self.assertIn("create", app.active)
                states = [app.send_button.instate(["disabled"]),
                          app.chat_only_button.instate(["disabled"])]
                if action == "keyboard":
                    app.compose.focus_force()
                    app.compose.event_generate("<Control-Return>")
                elif action == "button":
                    app.send_button.invoke()
                else:
                    app.chat_only_button.invoke()
            elif phase == 2:
                # Old product starts a second write. Wait for that actual
                # request to settle and inspect durable rows, not just Tk state.
                if "send" in app.active:
                    return False
                rows = control(app.api, BASE)["threads"]
                try:
                    self.assertEqual({r["id"] for r in rows},
                                     set(created) | ({before} if before else set()),
                                     "a pending named create must not create a second chat")
                    for row in rows:
                        self.assertEqual(control(app.api, thread_path(row["id"]))["messages"], [],
                                         "a pending named create must not deliver to the previous chat")
                    self.assertEqual(states, [True, True])
                    self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                finally:
                    release.set()
            elif phase == 3:
                if app.active:
                    return False
                new, = created
                self.assertEqual(app.chat_id, new)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "" if bound else draft)
                if bound:
                    self.assertEqual(app.typed[before], draft)
                self.assertTrue(app.send_button.instate(["!disabled"]))
                self.assertTrue(app.chat_only_button.instate(["!disabled"]))
                self.assertEqual(control(app.api, thread_path(new))["messages"], [])
                # Only a fresh user action after the switch may send.
                if bound:
                    app.compose.insert("1.0", "切换后单独填写")
                app.send_button.invoke()
            else:
                if app.active:
                    return False
                new, = created
                rows = control(app.api, thread_path(new))["messages"]
                self.assertEqual([(r["thread_id"], r["text"]) for r in rows if r["role"] == "user"],
                                 [(new, "切换后单独填写" if bound else draft)])
                self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                if bound:
                    self.assertEqual(app.typed[before], draft)
                    self.assertEqual(control(app.api, thread_path(before))["messages"], [])
                return True
            phase += 1
            return False

        with patch.object(AssistantAPI, "request", wire):
            try:
                native.OrdinaryMemoryNative().run_app(db, driver, discard_verified_text=bound)
            finally:
                release.set()

    def test_first_draft_shortcut_cannot_create_a_second_conversation(self):
        self.exercise(False, "keyboard")

    def test_send_cannot_submit_to_the_previous_conversation(self):
        self.exercise(True, "button")

    def test_chat_only_cannot_submit_to_the_previous_conversation(self):
        self.exercise(True, "only")
