"""Offline service/launcher coverage with real SQLite and only a synthetic model."""
from dataclasses import replace
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import unittest
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_outbound_client import VerifiedDelivery
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import (
    DesktopOutboundLaunch, DesktopOutboundRuntime, select_local_outbound_workspace,
)
from server import LoopbackPortUnavailable, serve
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider
from unix_launcher import _OwnedService
from windows_launcher import Backend


class FixtureTransport:
    def __init__(self):
        self.items, self.receipts = Queue(), Queue()
        self.polls, self.replies = [], []
        self.publish_barrier = None
        self.admitted = Event()

    def poll_verified(self, route):
        self.polls.append(route)
        if len(self.polls) > 300:
            raise RuntimeError("synthetic fixture poll bound")
        self.admitted.set()
        try:
            operation, prompt = self.items.get_nowait()
        except Empty:
            return None
        return VerifiedDelivery(route, operation, prompt, monotonic() + 5.0)

    def publish(self, route, operation, take):
        if self.publish_barrier is not None:
            self.publish_barrier()
        reply = take(route, operation)
        self.receipts.put(reply)
        if reply is None:
            return False
        self.replies.append((route.thread_id, operation, reply))
        return True


def request(port, path, value=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET" if value is None else "POST", path, body=None if value is None else json.dumps(value),
                           headers={} if value is None else {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class OutboundRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "workspace.sqlite"
        store = AssistantStore(self.db)
        try:
            self.thread = store.new_thread("核对的合成对话")["id"]
            self.other = store.new_thread("其他会话")["id"]
            store.append(self.other, "user", "非分享原文")
            store.save_memory("合成私有记忆")
        finally:
            store.close()
        self.transport = FixtureTransport()
        self.model_reply = lambda _: 200
        port, self.calls = self.enterContext(_synthetic_provider(lambda req: self.model_reply(req)))
        self.peer = DesktopOutboundPeer("mock-deploy", "desktop-A", "phone-A", "mock-session")
        self.ready = []
        self.config = DesktopOutboundLaunch("local-workspace", self.peer, "https://coordinator.invalid",
                                            self.transport, "synthetic", port, self.ready.append)

    def windows(self, config=None):
        backend = Backend(self.db, 0, desktop_outbound=config)
        self.addCleanup(backend.close)
        return backend, backend.start()

    def history(self, port, thread=None):
        code, body = request(port, "/api/assistant/threads/" + (thread or self.thread))
        self.assertEqual(code, 200)
        return [(message["role"], message["text"]) for message in body["messages"]]

    def approve(self, runtime):
        review = runtime.prepare_review(self.thread)
        self.assertIs(review.peer, self.peer)
        self.assertEqual(review.coordinator, "coordinator.invalid")
        self.assertEqual(review.thread_label, "核对的合成对话")
        self.assertEqual(runtime.state(review), "pending")
        self.assertFalse(runtime.approve(replace(review), confirmed=True))
        self.assertTrue(runtime.approve(review, confirmed=True))
        self.assertEqual(runtime.state(review), "active")
        return review

    def test_ordinary_launcher_has_no_outbound_runtime_or_network_routes(self):
        backend, port = self.windows()
        self.assertIsNone(backend.desktop_outbound_owner)
        self.assertEqual(self.ready, [])
        self.assertEqual(self.transport.polls, [])
        self.assertEqual(self.calls(), ())
        self.assertFalse(request(port, "/api/assistant")[1]["model_enabled"])
        for action in ("allow", "poll", "publish"):
            self.assertEqual(request(port, "/api/desktop-outbound/" + action, {})[0], 404)

    def test_real_service_native_review_is_the_only_authority_and_web_stays_offline(self):
        backend, port = self.windows(self.config)
        runtime = backend.desktop_outbound_owner
        self.assertIs(type(runtime), DesktopOutboundRuntime)
        self.assertEqual(self.ready, [runtime])
        self.assertTrue(runtime.owns_local_view(port))
        self.assertFalse(runtime.owns_local_view(str(port)))
        self.assertFalse(runtime.owns_local_view(self.config.model_port))
        self.assertFalse(request(port, "/api/assistant")[1]["model_enabled"])
        self.assertIsNone(backend.phone_setup_context(self.thread))
        self.assertEqual(request(port, "/api/desktop-outbound/approve",
                                 {"thread": self.thread, "confirmed": True})[0], 404)
        review = runtime.prepare_review(self.thread)
        self.assertIsNone(runtime.prepare_review(self.other))
        self.assertFalse(runtime.approve(review, confirmed=1))
        self.assertEqual(runtime.state(review), "ended")
        self.assertFalse(runtime.approve(review, confirmed=True))
        self.assertFalse(self.transport.admitted.wait(0.10))
        expected = []
        for n in range(2):
            self.transport.items.put((str(uuid4()), f"本机合成消息 {n}"))
            expected += [("user", f"本机合成消息 {n}"), ("assistant", _ANSWER)]
        current = self.approve(runtime)
        self.assertEqual(self.transport.receipts.get(timeout=6), _ANSWER)
        self.assertEqual(self.transport.receipts.get(timeout=6), _ANSWER)
        self.assertEqual(self.history(port), expected)
        self.assertEqual(self.history(port, self.other), [("user", "非分享原文")])
        self.assertEqual([body["messages"][1:] for _, body in self.calls()], [
            [{"role": "user", "content": "本机合成消息 0"}],
            [{"role": "user", "content": "本机合成消息 1"}]])
        self.assertFalse(runtime.revoke(review))
        self.assertTrue(runtime.revoke(current))
        self.assertIsNone(runtime.prepare_review(self.thread))

    def test_approval_snapshot_cannot_be_retained_when_thread_title_changes(self):
        backend, _ = self.windows(self.config)
        runtime = backend.desktop_outbound_owner
        review = runtime.prepare_review(self.thread)
        store = backend._server.assistant.store
        with store._tx(True):
            store._db.execute("UPDATE assistant_threads SET title=? WHERE id=?", ("新标题", self.thread))
        self.assertFalse(runtime.approve(review, confirmed=True))
        self.assertEqual(runtime.state(review), "ended")
        self.assertEqual(runtime.prepare_review(self.thread).thread_label, "新标题")
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.transport.polls, [])

    def test_revoke_mid_publication_leaves_local_reply_but_releases_no_text(self):
        ready, release = Event(), Event()

        def block():
            ready.set()
            release.wait(4)

        self.transport.publish_barrier = block
        self.transport.items.put((str(uuid4()), "等本机撤销的合成消息"))
        self.addCleanup(release.set)
        backend, port = self.windows(self.config)
        runtime = backend.desktop_outbound_owner
        review = self.approve(runtime)
        try:
            self.assertTrue(ready.wait(5))
            self.assertEqual(self.history(port), [("user", "等本机撤销的合成消息"), ("assistant", _ANSWER)])
            self.assertTrue(runtime.revoke(review))
            self.assertEqual(runtime.state(review), "ended")
        finally:
            release.set()
        self.assertIsNone(self.transport.receipts.get(timeout=4))
        self.assertEqual(self.transport.replies, [])
        self.assertEqual(len(self.calls()), 1)

    def selected_workspace(self):
        self.db = self.db.resolve(strict=True)
        self.db.chmod(0o600)
        selected = select_local_outbound_workspace(
            enabled=True, launch=self.config, db=self.db, thread_id=self.thread,
            confirmed_thread_id=self.thread)
        return self.windows(selected)

    def pause_delivery_after(self, step):
        operation, prompt = str(uuid4()), "仅限私有工作区"
        entered, resume = Event(), Event()

        def paused(*args, **kwargs):
            result = step(*args, **kwargs)
            entered.set()
            if not resume.wait(5):
                raise TimeoutError
            return result

        self.transport.items.put((operation, prompt))
        return paused, entered, resume, operation, prompt

    @unittest.skipUnless(os.name == "posix", "isolated POSIX file modes")
    def test_poll_cannot_admit_turn_to_newly_shared_workspace(self):
        backend, port = self.selected_workspace()
        runtime = backend.desktop_outbound_owner
        paused, entered, resume, _, _ = self.pause_delivery_after(self.transport.poll_verified)
        self.transport.poll_verified = paused
        review = self.approve(runtime)
        try:
            self.assertTrue(entered.wait(4))
            self.db.chmod(0o640)
        finally:
            resume.set()
        self.assertTrue(runtime._stopped.wait(2), f"model calls: {len(self.calls())}")
        self.assertEqual(runtime.state(review), "ended")
        self.assertEqual(self.history(port), [])
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.transport.replies, [])

    @unittest.skipUnless(os.name == "posix", "isolated POSIX file modes")
    def test_directory_privacy_lost_mid_model_needs_fresh_review_without_replay(self):
        backend, port = self.selected_workspace()
        runtime = backend.desktop_outbound_owner
        paused, entered, resume, operation, prompt = self.pause_delivery_after(self.model_reply)
        self.model_reply = paused
        review = self.approve(runtime)
        try:
            self.assertTrue(entered.wait(4))
            self.assertEqual(self.history(port), [("user", prompt)])
            self.db.parent.chmod(0o750)
        finally:
            resume.set()
        self.assertTrue(runtime._stopped.wait(2), f"released: {len(self.transport.replies)}")
        self.db.parent.chmod(0o700)
        self.assertEqual(runtime.state(review), "ended")
        self.assertIsNone(runtime.prepare_review(self.thread))
        self.assertEqual(self.transport.replies, [])
        self.assertEqual(len(self.calls()), 1)
        backend.close()

        fresh = FixtureTransport()
        fresh.items.put((operation, prompt))
        fresh.items.put((str(uuid4()), "重新批准后的新问题"))
        self.model_reply = lambda _: 200
        self.peer = replace(self.peer, session="new-session")
        self.config = replace(self.config, peer=self.peer, transport=fresh)
        reopened, second_port = self.selected_workspace()
        self.assertEqual(self.history(second_port), [("user", prompt)])
        self.assertFalse(reopened.desktop_outbound_owner.approve(review, confirmed=True))
        self.assertFalse(fresh.admitted.wait(0.1))
        self.approve(reopened.desktop_outbound_owner)
        self.assertEqual(fresh.receipts.get(timeout=5), _ANSWER)
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.history(second_port), [
            ("user", prompt), ("user", "重新批准后的新问题"), ("assistant", _ANSWER)])

    @unittest.skipUnless(os.name == "posix", "isolated POSIX file modes")
    def test_workspace_no_longer_private_after_final_read_blocks_reply_handoff(self):
        backend, port = self.selected_workspace()
        runtime = backend.desktop_outbound_owner
        store = backend._server.assistant.store
        paused, entered, resume, _, prompt = self.pause_delivery_after(
            store.read_completed_mobile_model_reply_for_count)
        store.read_completed_mobile_model_reply_for_count = paused
        review = self.approve(runtime)
        try:
            self.assertTrue(entered.wait(4))
            self.db.chmod(0o640)
        finally:
            resume.set()
        self.assertIsNone(self.transport.receipts.get(timeout=4))
        self.assertTrue(runtime._stopped.wait(2))
        self.assertEqual(runtime.state(review), "ended")
        self.assertEqual(self.history(port), [("user", prompt), ("assistant", _ANSWER)])
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.transport.replies, [])

    def test_shutdown_fences_inflight_reply_before_store_reopen_or_provider_release(self):
        ready, release = Event(), Event()

        def block(_):
            ready.set()
            return 200 if release.wait(5) else 503

        self.model_reply = block
        operation, prompt = str(uuid4()), "重启后不得重发"
        self.transport.items.put((operation, prompt))
        self.addCleanup(release.set)
        backend, port = self.windows(self.config)
        runtime = backend.desktop_outbound_owner
        review = self.approve(runtime)
        self.assertTrue(ready.wait(5))
        self.assertEqual(self.history(port), [("user", prompt)])
        stopped = Event()

        def shutdown():
            backend.close()
            stopped.set()

        closer = Thread(target=shutdown, daemon=True)
        closer.start()
        try:
            self.assertTrue(stopped.wait(2))
            self.assertEqual(runtime.state(review), "ended")
            self.assertIsNone(backend.desktop_outbound_owner)
        finally:
            release.set()
            closer.join(4)
        fresh = FixtureTransport()
        fresh.items.put((operation, prompt))
        fresh.items.put((str(uuid4()), "新批准后的新操作"))
        new_config = replace(self.config, peer=replace(self.peer), transport=fresh)
        self.peer = new_config.peer
        reopened, second_port = self.windows(new_config)
        self.assertEqual(self.history(second_port), [("user", prompt)])
        self.approve(reopened.desktop_outbound_owner)
        self.assertEqual(fresh.receipts.get(timeout=6), _ANSWER)
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.history(second_port), [
            ("user", prompt), ("user", "新批准后的新操作"), ("assistant", _ANSWER)])
        self.assertEqual(self.transport.replies, [])

    def test_unix_owned_service_binds_the_same_native_runtime_and_closes_it(self):
        phases = Queue()

        def owner_ready(owner):
            self.config.on_owner_ready(owner)
            phases.put(("owner ready", owner))

        def observed_serve(*args, **kwargs):
            try:
                serve(*args, **kwargs)
            except Exception as exc:
                phases.put(("serve raised " + type(exc).__name__, None))
                raise
            else:
                phases.put(("serve returned", None))

        config = replace(self.config, on_owner_ready=owner_ready)
        backend = _OwnedService(self.db, 0, observed_serve, LoopbackPortUnavailable, desktop_outbound=config)
        self.addCleanup(backend.close)
        backend.worker.start()
        # Cold schema/SQLite startup precedes the owner-to-launcher handoff.
        # Bound that fixture phase separately, and report an early exit/error.
        try:
            phase, announced = phases.get(timeout=30)
        except Empty:
            self.fail("real serve did not construct an outbound owner or exit during startup")
        self.assertEqual(phase, "owner ready")
        self.assertTrue(backend.available.wait(5), "outbound owner was not handed to the launcher")
        self.assertTrue(backend.worker.is_alive())
        self.assertFalse(backend.finished.is_set())
        self.assertIsNotNone(backend.server)
        self.assertEqual(backend.server.server_address[0], "127.0.0.1")
        owner = backend.desktop_outbound_owner
        self.assertIs(type(owner), DesktopOutboundRuntime)
        self.assertIs(owner, announced)
        self.assertEqual(self.ready, [owner])
        review = owner.prepare_review(self.thread)
        self.assertEqual(owner.state(review), "pending")
        self.assertEqual(self.transport.polls, [])
        backend.close()
        self.assertTrue(backend.finished.is_set())
        self.assertFalse(backend.worker.is_alive())
        self.assertEqual(owner.state(review), "ended")
        self.assertIsNone(backend.desktop_outbound_owner)
        self.assertEqual(self.calls(), ())

    def test_invalid_startup_modes_do_not_create_another_workspace(self):
        absent = self.db.parent / "invalid.sqlite"
        for kwargs in ({"model": "synthetic"}, {"enable_file_watch": True}, {"mobile_loopback": object()}):
            with self.assertRaises(ValueError):
                serve(absent, port=0, desktop_outbound=self.config, **kwargs)
        for origin in ("http://coordinator.invalid", "https://coordinator.invalid/extra", "https://user@coordinator.invalid"):
            with self.assertRaises(ValueError):
                serve(absent, port=0, desktop_outbound=replace(self.config, coordinator=origin))
        with self.assertRaises(ValueError):
            serve(absent, port=self.config.model_port, desktop_outbound=self.config)
        self.assertFalse(absent.exists())
        self.assertEqual(self.ready, [])
        self.assertEqual(self.transport.polls, [])
        self.assertEqual(self.calls(), ())
