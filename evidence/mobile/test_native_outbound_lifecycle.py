r"""Native outbound consent, persisted result and process-restart acceptance.

Run only with a disposable X11 display in a fresh Linux loopback namespace:
    timeout -k 5s 90s env -i PATH="$PATH" LANG=C.UTF-8 HOME="$(mktemp -d)" \
      PYTHONPATH="$PWD" DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)" \
      unshare -Urn /bin/sh -ec '
        python3 -B evidence/local-model/qwen_pinned_compare.py --prepare-loopback
        exec /bin/bash /path/to/private-display.sh python3 -B evidence/mobile/test_native_outbound_lifecycle.py
      '

Real Windows-source and Unix launcher services, Tk widgets, AssistantAPI/SQLite.
The transport adapter and HTTP model response are synthetic. The private
scope predicate supplies the test's selected device/conversation; it is not
an auth service. No remote enrollment, iPhone/Windows EXE or model inference.
"""
from contextlib import ExitStack, closing
from dataclasses import replace
from http.client import HTTPConnection
import json
from pathlib import Path
from queue import Empty, Queue
from subprocess import DEVNULL, run
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import tkinter as tk
import unittest
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_outbound_client import VerifiedDelivery
from mobile_outbound_owner import DesktopOutboundPeer
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider
from server import LoopbackPortUnavailable, serve
from unix_launcher import _OwnedService, _window
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from windows_launcher import AssistantAPI, Backend, InstalledWindow, _clear_owned_timers


_TITLE = "同名合成会话"
_PRIVATE = "另一会话保留的合成备注"
_MEMORY = "不能提供给手机模型的合成偏好"
_A = "测试在撤销之前正常回复"
_B = "测试回复落盘后撤销"
_C = "测试重新确认后的新消息"
_DENIED = "此投递不应进入工作台"
_ENDPOINT = "/v1/chat/completions"
_THREADS = "/api/assistant/threads/"


def require_loopback():
    if not _isolated():
        raise RuntimeError("isolated Linux loopback namespace required")


class Adapter:
    """Only the injected test transport; permits intentionally wrong routes."""

    def __init__(self):
        self.requests = Queue()
        self.polled = Queue()
        self.results = Queue()
        self.published = Queue()
        self.gated_operation = None
        self.publishing = Event()
        self.release = Event()

    def poll_verified(self, route):
        try:
            op, prompt, variant = self.requests.get_nowait()
        except Empty:
            return None
        self.polled.put((route, op))
        if variant == "other_thread":
            route = replace(route, thread_id=uuid4().hex)
        elif variant == "other_device":
            route = replace(route, peer=replace(route.peer, device="other-phone"))
        return VerifiedDelivery(route, op, prompt, monotonic() + 8.0)

    def publish(self, route, operation, take_reply):
        if operation == self.gated_operation:
            self.publishing.set()
            if not self.release.wait(6):
                self.results.put((operation, "fixture-publish-timeout"))
                return False
        answer = take_reply(route, operation)
        self.results.put((operation, answer))
        if answer is None:
            return False
        self.published.put((operation, answer))
        return True


class Lifecycle:
    """Repeat the actual native controls in one isolated desktop lifetime."""

    def __init__(self, test, db, phase, store_ids, operations):
        require_loopback()
        from mobile_outbound_owner_dialog import open_native_outbound_review
        from mobile_outbound_runtime import DesktopOutboundLaunch

        self.test, self.db, self.phase = test, db, phase
        self.thread, self.other = store_ids
        self.op_a, self.op_b, self.op_c = operations
        self.open_review = open_native_outbound_review
        self.adapter = Adapter()
        self.peer = DesktopOutboundPeer("synthetic-coordinator", "desktop", "phone", "synthetic-session")
        self.selected_thread, self.selected_device, self.selection_generation = self.thread, self.peer, 1
        self.resources = ExitStack()
        self.view = None
        with ExitStack() as start:
            self.root = tk.Tk()
            start.callback(self.destroy_root)
            self.root.geometry("1024x720")
            self.root.update()
            test.assertEqual(self.root.tk.call("tk", "windowingsystem"), "x11")
            port, self.calls = start.enter_context(_synthetic_provider(lambda _request: 200))
            ready = Queue(1)
            launch = DesktopOutboundLaunch(workspace="fixture", peer=self.peer, transport=self.adapter,
                                           coordinator="https://coordinator.invalid", model_name="synthetic",
                                           model_port=port, on_owner_ready=ready.put_nowait)
            self.unix = phase in ("after", "scope-other_device")
            if self.unix:
                backend = _OwnedService(db, 0, serve, LoopbackPortUnavailable, desktop_outbound=launch)
            else:
                backend = Backend(db, 0, desktop_outbound=launch)
            start.callback(backend.close)
            start.callback(self.adapter.release.set)
            if self.unix:
                backend.worker.start()
                test.assertTrue(backend.available.wait(7) and not backend.finished.is_set())
                self.port = backend.server.server_port
            else:
                self.port = backend.start()
            test.assertIs(self.http("/api/assistant")["model_enabled"], False)
            self.runtime = ready.get(timeout=4)
            test.assertIs(backend.desktop_outbound_owner, self.runtime)
            if self.unix:
                self.view = _window(self.root, self.port, desktop_outbound_owner=self.runtime)
            else:
                self.view = InstalledWindow(self.root, AssistantAPI(self.port),
                                            desktop_outbound_owner=self.runtime)
            self.pump(lambda: {r["id"] for r in self.view.thread_rows} == {self.thread, self.other})
            self.view.activate(self.thread)
            self.resources.enter_context(start.pop_all())

    def destroy_root(self):
        if self.view is not None:
            self.view.close_outbound_controls()
        _clear_owned_timers(self.root)
        self.root.destroy()
        if self.view is not None:
            if self.unix:
                self.view.release_native_view()
            else:
                self.view._release_native_view()

    def pump(self, predicate, *, seconds=5):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            self.root.update()
            value = predicate()
            if value:
                return value
            sleep(.005)
        self.test.fail("native dialog or candidate runtime did not reach the expected state")

    def widget(self, panel, text):
        def visible():
            return next((child for child in _widgets(panel.window)
                         if child.winfo_ismapped() and child.winfo_class() in ("TButton", "Button")
                         and child.cget("text") == text), None)
        return self.pump(visible)

    def dialog_for(self, selected, *, direct=False):
        native_generation = self.selection_generation
        native_device = self.selected_device

        def current(review):
            return (review.peer is native_device and self.selected_device is native_device
                    and review.workspace == "fixture" and review.thread_id == selected
                    and self.selected_thread == selected and self.selection_generation == native_generation)

        if direct:
            panel = self.open_review(enabled=True, parent=self.root, runtime=self.runtime,
                                     thread_id=selected, scope_current=current)
        else:
            self.test.assertEqual(self.view.chat_id, selected)
            self.test.assertEqual(self.view.mobile_button.cget("text"), "手机续聊（受控）")
            self.view.mobile_button.invoke()
            panel = self.view._outbound_ui.dialog
        self.test.assertIsNotNone(panel)
        self.resources.callback(panel.close)
        self.pump(panel.window.winfo_viewable)
        labels = [w.cget("text") for w in _widgets(panel.window) if w.winfo_class() == "TLabel"]
        for value in (self.thread, _TITLE, "手机设备：phone", "coordinator.invalid",
                      "不是端到端加密"):
            self.test.assertTrue(any(value in label for label in labels), "missing consent detail")
        self.test.assertTrue(all(self.peer.session not in label and _MEMORY not in label
                                 and _PRIVATE not in label for label in labels), "unexpected private disclosure")
        return panel

    def http(self, path):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as client:
            client.request("GET", path)
            with closing(client.getresponse()) as response:
                self.test.assertEqual(response.status, 200)
                return json.loads(response.read())

    def history(self, thread):
        return [(r["role"], r["text"]) for r in self.http(_THREADS + thread)["messages"]]

    def assert_turns(self, expected):
        self.test.assertEqual(self.history(self.thread), expected)
        self.test.assertEqual(self.history(self.other), [("user", _PRIVATE)])

    def assert_calls(self, *prompts):
        self.test.assertEqual([(path, body["messages"][1:]) for path, body in self.calls()],
                              [(_ENDPOINT, [{"role": "user", "content": text}]) for text in prompts])

    def post(self, op, text, variant=None):
        self.adapter.requests.put((op, text, variant))

    def held_before_click(self):
        # Keep queued work across several runtime ticks before consent. No
        # transport poll may consume it, and no store or HTTP model may run.
        deadline = monotonic() + .35
        while monotonic() < deadline:
            self.root.update()
            sleep(.008)
        self.test.assertFalse(self.adapter.requests.empty())
        self.test.assertTrue(self.adapter.polled.empty())
        self.assert_calls()

    def run(self):
        with self.resources:
            self.test.assertIsNone(self.open_review(parent=self.root, runtime=self.runtime,
                                                    thread_id=self.thread, scope_current=lambda _r: True))
            initial = [] if self.phase != "after" else [
                ("user", _A), ("assistant", _ANSWER), ("user", _B), ("assistant", _ANSWER)]
            self.assert_turns(initial)

            if self.phase.startswith("scope-"):
                self.scope_checks(self.phase.removeprefix("scope-"))
                return

            panel = self.dialog_for(self.thread)
            self.post(self.op_a, _A)
            self.held_before_click()
            self.widget(panel, "允许本次续聊").invoke()
            self.widget(panel, "撤销续聊")
            route, first = self.adapter.polled.get(timeout=5)
            self.test.assertEqual(first, self.op_a)
            self.test.assertEqual(route.thread_id, self.thread)
            self.test.assertIs(route.peer, self.peer)

            if self.phase == "before":
                self.test.assertEqual(self.adapter.results.get(timeout=5), (self.op_a, _ANSWER))
                self.test.assertEqual(self.adapter.published.get(timeout=5), (self.op_a, _ANSWER))
                self.adapter.gated_operation = self.op_b
                self.post(self.op_b, _B)
                try:
                    self.test.assertTrue(self.adapter.publishing.wait(5), "candidate did not reach the handoff")
                    # A model result already persisted. Revoking must stop its
                    # release without rewriting the conversation or retrying.
                    self.assert_turns([("user", _A), ("assistant", _ANSWER),
                                       ("user", _B), ("assistant", _ANSWER)])
                    self.widget(panel, "撤销续聊").invoke()
                    self.test.assertTrue(panel.closed)
                finally:
                    self.adapter.release.set()
                self.test.assertEqual(self.adapter.results.get(timeout=5), (self.op_b, None))
                self.test.assertTrue(self.adapter.published.empty())
                self.assert_calls(_A, _B)
                self.post(self.op_c, _DENIED)
                # The explicit revoke must win before another poll.
                deadline = monotonic() + .35
                while monotonic() < deadline:
                    self.root.update()
                    sleep(.008)
                self.test.assertEqual(self.adapter.requests.qsize(), 1)
                self.assert_calls(_A, _B)
            else:
                self.post(self.op_c, _C)
                self.test.assertEqual(self.adapter.results.get(timeout=5), (self.op_c, _ANSWER))
                self.test.assertEqual(self.adapter.published.get(timeout=5), (self.op_c, _ANSWER))
                self.test.assertTrue(self.adapter.published.empty())
                self.assert_calls(_C)  # an earlier operation ID cannot attach to this new grant
                self.assert_turns(initial + [("user", _C), ("assistant", _ANSWER)])

    def scope_checks(self, wrong_route):
        for switch in ("thread", "device", "decline"):
            with self.test.subTest(switch=switch):
                # The native shell can drive thread changes; injected device
                # selection only exists at the opt-in dialog boundary.
                panel = self.dialog_for(self.thread, direct=switch == "device")
                button = self.widget(panel, "不允许" if switch == "decline" else "允许本次续聊")
                op = str(uuid4())
                self.post(op, _DENIED)
                if switch == "thread":
                    self.view.activate(self.other)
                    self.view.activate(self.thread)
                else:
                    if switch == "device":
                        # Act before the periodic refresh: click must recheck
                        # the object's identity despite identical display labels.
                        self.selected_device = replace(self.peer)
                    button.invoke()
                self.test.assertTrue(panel.closed)
                self.held_before_click()
                self.test.assertEqual(self.adapter.requests.get_nowait()[0], op)
                self.selected_device = self.peer
                panel.close()

        # A granted runtime intentionally cannot reactivate after retiring
        # one connection, so each route variant runs in a fresh lifetime.
        panel = self.dialog_for(self.thread)
        self.widget(panel, "允许本次续聊").invoke()
        self.widget(panel, "撤销续聊")
        op = str(uuid4())
        self.post(op, _DENIED, wrong_route)
        self.test.assertEqual(self.adapter.polled.get(timeout=5)[1], op)
        self.pump(lambda: panel.closed)
        self.test.assertTrue(self.adapter.results.empty())
        self.assert_calls()
        self.assert_turns([])


def _widgets(root):
    for child in root.winfo_children():
        yield child
        yield from _widgets(child)


class NativeOutboundLifecycle(unittest.TestCase):
    def directory(self):
        require_loopback()
        where = Path(self.enterContext(TemporaryDirectory(prefix="dot-native-outbound-")))
        db = where / "fixture.sqlite"
        with closing(AssistantStore(db)) as store:
            ids = tuple(store.new_thread(_TITLE)["id"] for _ in range(2))
            store.append(ids[1], "user", _PRIVATE)
            store.save_memory(_MEMORY)
        plan = where / "fixture.json"
        plan.write_text(json.dumps((ids, [str(uuid4()) for _ in range(3)])), encoding="ascii")
        return db, plan

    def phase(self, phase, db, plan):
        # An independent Python/Tk/Backend process for each restart.
        result = run((sys.executable, "-B", __file__, "--phase", phase, str(db), str(plan)),
                     timeout=35, stdin=DEVNULL, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, f"{phase} fixture: {result.stderr[-4000:]}")
        self.assertEqual(result.stderr, "")

    def test_native_selection_and_injected_wrong_delivery_refused(self):
        for wrong_route in ("other_thread", "other_device"):
            with self.subTest(route=wrong_route):
                self.phase("scope-" + wrong_route, *self.directory())

    def test_native_deliver_revoke_handoff_and_restart_without_revision_of_records(self):
        db, plan = self.directory()
        self.phase("before", db, plan)
        self.phase("after", db, plan)
        (thread, other), operations = json.loads(plan.read_text())
        with closing(AssistantStore(db)) as check:
            self.assertEqual([(row["role"], row["text"]) for row in check.history(thread)],
                             [(role, text) for msg in (_A, _B, _C)
                              for role, text in (("user", msg), ("assistant", _ANSWER))])
            self.assertEqual([row["text"] for row in check.history(other)], [_PRIVATE])
            for op, prompt in zip(operations, (_A, _B, _C), strict=True):
                state = check.turn_status(thread, op)
                self.assertEqual((state["state"], state["attempts"], state["retryable"],
                                  state["user_message"]["text"], state["assistant_message"]["text"]),
                                 ("complete", 1, False, prompt, _ANSWER))


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--phase":
        _, _, phase, db, plan = sys.argv
        ids, ops = json.loads(Path(plan).read_text())
        Lifecycle(unittest.TestCase(), Path(db), phase, ids, ops).run()
    else:
        unittest.main(verbosity=2)
