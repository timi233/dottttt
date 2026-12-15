"""Anonymous-pipe acceptance for the desktop owner/turn composition only.

A spawned desktop owns the peer, consent, bounded delivery, model and app DB.
Phone simulator lifetimes are separately spawned, send JSON bytes, and can
exit without reading a result. The test retains the same anonymous pipe
across lifetimes to model reopening a client of a *still-live* fixture session.
This is not reconnecting a revoked/expired transport or authenticating a
remote peer. No sockets other than a synthetic model on isolated 127.0.0.1.
Before production, independently verify enrollment and the desktop outbound
HTTPS session, add native confirmation, and fence actual reply publication
across revoke/disconnect. Nothing here is an implementation of those steps.
"""
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import multiprocessing
from multiprocessing.connection import wait
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, sleep
import unittest
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_owner import DesktopOutboundPeer, open_desktop_outbound_owner
from server import Workbench


_MAX_FRAME = 256 * 1024
_DENIED = {"result": None}
_ROOT = "/api/assistant/threads/"
_OLD_TEXT = "这条旧的合成用户消息不能进入手机模型"
_OLD_REPLY = "这条旧的合成回复不能进入手机模型"
_MEMORY = "这条合成记忆不能进入手机模型"


def _isolated():
    parent = os.environ.get("DOT_TEST_PARENT_NETNS")
    return bool(parent and Path("/proc/self/ns/net").exists()
                and parent != os.readlink("/proc/self/ns/net")
                and not Path("/proc/self/net/route").read_text().splitlines()[1:]
                and all(row.split()[-1] == "lo"
                        for row in Path("/proc/self/net/ipv6_route").read_text().splitlines())
                and {line.split(":")[0].strip() for line in
                     Path("/proc/self/net/dev").read_text().splitlines()[2:]} == {"lo"})


def _write(channel, document):
    channel.send_bytes(json.dumps(document, ensure_ascii=False).encode("utf-8"))


def _read(channel, timeout=8):
    if not channel.poll(timeout):
        raise AssertionError("fixture pipe timed out")
    return json.loads(channel.recv_bytes(_MAX_FRAME))


def _answer(number):
    return f"第 {number} 条独立合成答复"


@contextmanager
def _model():
    started, release = Event(), Event()
    lock = Lock()
    traces = []

    def capture():
        with lock:
            return list(traces)

    class SyntheticModel(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.connection.settimeout(4)
            length = int(self.headers.get("Content-Length", "0"))
            if self.path != "/v1/chat/completions" or not 0 < length <= _MAX_FRAME:
                self.send_error(400)
                return
            body = json.loads(self.rfile.read(length))
            with lock:
                traces.append(body["messages"][1:])
                number = len(traces)
            started.set()
            if not release.wait(5):
                self.send_error(503)
                return
            payload = json.dumps({"choices": [{"finish_reason": "stop", "message":
                                 {"role": "assistant", "content": _answer(number)}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), SyntheticModel) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield server.server_port, started, release, capture
        finally:
            release.set()
            server.shutdown()
            thread.join(4)
            if thread.is_alive():
                raise AssertionError("model fixture did not terminate")


def _host(base, control, phone):
    if not _isolated():
        raise AssertionError("host escaped the no-egress namespace")
    with ExitStack() as stack:
        bench = Workbench(base)
        stack.callback(bench.close)
        store = AssistantStore(base)
        stack.callback(store.close)
        thread = store.new_thread("合成的本机续聊")["id"]
        other = store.new_thread("拒绝分享的另一个会话")["id"]
        store.append(thread, "user", _OLD_TEXT)
        store.append(thread, "assistant", _OLD_REPLY)
        store.append(other, "user", "另一个会话的合成正文")
        store.save_memory(_MEMORY)
        api = AssistantAPI(store)
        port, started, release, capture = stack.enter_context(_model())
        model = LoopbackMobileTextProvider("synthetic-process-fixture", port, enabled=True, timeout_seconds=6)
        owner = open_desktop_outbound_owner(enabled=True, workspace="isolated-fixture",
                                            assistant=store, workbench=bench, local_model=model)
        stack.callback(owner.close)
        # This peer exists only in the host process, tied to the harness's
        # fixture endpoint. No key, password or verifier is simulated.
        peer = DesktopOutboundPeer("fixture", "desktop", "phone", "live-pipe")
        share = delivery = selector = submitter = None

        def drain_model():
            release.set()
            if submitter is not None:
                submitter.join(7)
                if submitter.is_alive():
                    raise AssertionError("desktop turn did not terminate")

        stack.callback(drain_model)
        _write(control, {"ready": os.getpid(), "thread": thread})
        while True:
            for source in wait([control, phone], timeout=8):
                request = _read(source)
                command = request.get("command")
                if source is control:  # private to the harness, never accepted on the phone pipe
                    if command == "stop":
                        return
                    if command == "approve":
                        review = owner.propose_share(peer=peer, thread_id=thread)
                        share = owner.confirm_share(review, confirmed=True)
                        result = share is not None
                    elif command == "wait_model":
                        result = started.wait(4)
                    elif command == "finish_model":
                        drain_model()
                        result = True
                    elif command == "revoke":
                        result = owner.revoke(share)
                    elif command == "disconnect":
                        result = owner.disconnect(peer)
                    elif command == "snapshot":
                        def rows(path):
                            return [[r["role"], r["text"]] for r in api.handle("GET", path)["messages"]]

                        result = {"thread": rows(_ROOT + thread), "other": rows(_ROOT + other),
                                  "calls": capture()}
                    else:
                        raise AssertionError("unknown test control")
                    _write(control, {"result": result})
                    continue
                if set(request) != {"command", "operation", "text"}:
                    _write(phone, _DENIED)
                    continue
                requested = (request["operation"], request["text"])
                if command == "send":
                    # Transport acknowledges nothing. This deliberately
                    # simulates the initiating client leaving before receipt.
                    candidate = owner.accept_verified_delivery(
                        share=share, peer=peer, operation_id=requested[0], prompt=requested[1])
                    if candidate is not None and candidate is not delivery:
                        if submitter is not None and submitter.is_alive():
                            raise AssertionError("fixture tried to overlap turns")
                        selector, delivery = requested, candidate
                        release.clear()
                        started.clear()
                        submitter = Thread(target=owner.submit, args=(delivery,), daemon=True)
                        submitter.start()
                    continue
                result = None
                if delivery is not None and requested == selector:
                    if command == "status":
                        result = owner.status(delivery)
                    elif command == "reply":
                        # Read live, never queue/cache an earlier reply in the
                        # harness. This does not prove remote egress fencing.
                        result = owner.original_reply(delivery)
                    elif command == "release":
                        result = owner.release_delivery(delivery)
                        if result:
                            delivery = selector = None
                _write(phone, {"result": result})


def _phone(channel, report, commands):
    if not _isolated():
        raise AssertionError("phone fixture escaped the no-egress namespace")
    with channel, report:
        results = []
        for command, operation, text in commands:
            _write(channel, {"command": command, "operation": operation, "text": text})
            if command != "send":
                results.append(_read(channel))
        _write(report, {"phone": os.getpid(), "results": results})


@unittest.skipUnless(_isolated(), "explicit disposable Linux loopback namespace required")
class OutboundOwnerProcessIpcTests(unittest.TestCase):
    def setUp(self):
        self.context = multiprocessing.get_context("spawn")
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-outbound-owner-ipc-")))
        self.db = root / "synthetic-only.sqlite"
        self.control, admin_child = self.context.Pipe()
        self.phone_wire, phone_host = self.context.Pipe()
        self.host = self.context.Process(target=_host, args=(self.db, admin_child, phone_host))
        self.host.start()
        admin_child.close()
        phone_host.close()
        self.addCleanup(self.stop_host)
        self.ready = _read(self.control)
        self.assertEqual(self.ready["ready"], self.host.pid)

    def stop_host(self):
        if self.host.is_alive():
            _write(self.control, {"command": "stop"})
            self.host.join(10)
        if self.host.is_alive():
            self.host.terminate()
            self.host.join(3)
        self.control.close()
        self.phone_wire.close()
        self.assertEqual(self.host.exitcode, 0)

    def admin(self, command):
        _write(self.control, {"command": command})
        return _read(self.control)["result"]

    def phone(self, *commands):
        read, report = self.context.Pipe(duplex=False)
        phone = self.context.Process(target=_phone, args=(self.phone_wire, report, commands))
        phone.start()
        report.close()
        try:
            observed = _read(read)
            self.assertEqual(observed["phone"], phone.pid)
            self.assertNotIn(phone.pid, {self.host.pid, os.getpid()})
        finally:
            read.close()
            phone.join(3)
            if phone.is_alive():
                phone.terminate()
                phone.join(3)
            self.assertEqual(phone.exitcode, 0)
        return phone.pid, [entry["result"] for entry in observed["results"]]

    def snapshot(self):
        return self.admin("snapshot")

    @staticmethod
    def fresh():
        # Generated after the desktop started; never put in its args or
        # control pipe, nor preshared as a digest.
        return str(uuid4()), "只处理本次手机合成请求 " + uuid4().hex

    def begin_without_receipt(self, operation, text):
        pid, responses = self.phone(("send", operation, text))
        self.assertEqual(responses, [])
        self.assertTrue(self.admin("wait_model"))
        return pid

    def query(self, kind, operation, text):
        _, result = self.phone((kind, operation, text))
        return result[0]

    def expect_running(self, sent_by, operation, text):
        moment = monotonic() + 3
        while monotonic() < moment:
            pid, result = self.phone(("status", operation, text), ("reply", operation, text),
                                     ("reply", operation, text + " wrong"))
            self.assertNotEqual(pid, sent_by)
            if result == ["running", None, None]:
                return pid
            self.assertEqual(result, [None, None, None])
            sleep(0.01)
        self.fail("the reopened phone never observed a live first dispatch")

    def test_lost_receipts_two_distinct_same_thread_turns_and_process_reopen(self):
        wrong = self.fresh()
        self.assertIsNone(self.query("approve", *wrong))
        self.phone(("send", *wrong))
        self.assertIsNone(self.query("status", *wrong))  # Same pipe, ordering barrier.
        self.assertEqual(self.snapshot()["calls"], [])
        self.assertTrue(self.admin("approve"))
        expected = [["user", _OLD_TEXT], ["assistant", _OLD_REPLY]]
        calls = []
        for n in (1, 2):
            operation, text = self.fresh()
            initial = self.begin_without_receipt(operation, text)
            checking = self.expect_running(initial, operation, text)
            self.assertTrue(self.admin("finish_model"))
            receiving, result = self.phone(("status", operation, text), ("reply", operation, text))
            self.assertNotIn(receiving, {initial, checking})
            self.assertEqual(result, ["complete", _answer(n)])
            self.assertEqual(self.phone(("send", operation, text), ("status", operation, text))[1],
                             ["complete"])
            self.assertTrue(self.query("release", operation, text))
            self.assertEqual(self.phone(("send", operation, text), ("reply", operation, text))[1], [None])
            expected += [["user", text], ["assistant", _answer(n)]]
            calls.append([{"role": "user", "content": text}])
            self.assertEqual(self.snapshot(), {"thread": expected,
                "other": [["user", "另一个会话的合成正文"]], "calls": calls})
        # Process lifecycle ends and desktop history still reads from disk.
        self.stop_for_reopen()
        with ExitStack() as stack:
            reopened = AssistantStore(self.db)
            stack.callback(reopened.close)
            history = AssistantAPI(reopened).handle("GET", _ROOT + self.ready["thread"])["messages"]
            self.assertEqual([[r["role"], r["text"]] for r in history], expected)

    def stop_for_reopen(self):
        _write(self.control, {"command": "stop"})
        self.host.join(10)
        self.assertEqual(self.host.exitcode, 0)

    def denied_late(self, reason):
        self.assertTrue(self.admin("approve"))
        operation, text = self.fresh()
        initial = self.begin_without_receipt(operation, text)
        self.expect_running(initial, operation, text)
        self.assertTrue(self.admin(reason))
        self.assertTrue(self.admin("finish_model"))
        self.assertEqual(self.phone(("send", operation, text), ("status", operation, text),
                                    ("reply", operation, text))[1], [None, None])
        self.assertEqual(self.snapshot(), {"thread": [
            ["user", _OLD_TEXT], ["assistant", _OLD_REPLY], ["user", text]],
            "other": [["user", "另一个会话的合成正文"]],
            "calls": [[{"role": "user", "content": text}]]})

    def test_revoke_while_model_in_flight_drops_late_reply(self):
        self.denied_late("revoke")

    def test_disconnect_while_model_in_flight_drops_late_reply(self):
        self.denied_late("disconnect")


if __name__ == "__main__":
    unittest.main()
