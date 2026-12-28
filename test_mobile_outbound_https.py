"""Network-free adapter contract tests. Scripted sockets are NOT TLS evidence."""
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import socket
import ssl
from subprocess import run
import sys
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_client import _ApprovedRoute, open_desktop_outbound_client
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import DesktopOutboundLaunch
from server import Workbench


_DER = b"synthetic server identity"
_HOST = "outbound.example.invalid"
_URL = "https://" + _HOST


def _response(doc, *, status=200, extra="", length=None):
    body = doc if type(doc) is bytes else json.dumps(doc).encode()
    size = len(body) if length is None else length
    return (f"HTTP/1.1 {status} Test\r\nContent-Type: application/json\r\n"
            f"Content-Length: {size}\r\n{extra}\r\n").encode() + body


class _Socket:
    """Expose real http.client parsing/framing without opening any port."""

    def __init__(self, raw, der=_DER):
        self.raw, self.der, self.sent = raw, der, b""
        self.connect, self.settimeout, self.do_handshake = Mock(), Mock(), Mock()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        pass

    def getpeercert(self, *, binary_form):
        return self.der if binary_form else None

    def sendall(self, chunk):
        self.sent += chunk

    def makefile(self, mode):
        return BytesIO(self.raw)


# Failure-only observation of the existing fixture worker. Do not query
# SQLite, start a request, retry, sample arbitrary threads, or disclose
# frame locals/arguments. Fixed module/line labels tell us which original
# phase was last visible at the unchanged two-second assertion.
_ADMITTED_WRITE_PHASES = {
    "test_mobile_outbound_https": "fixture",
    "mobile_outbound_client": "client", "mobile_outbound_https": "adapter",
    "mobile_outbound_identity": "identity", "mobile_outbound_owner": "owner",
    "mobile_outbound_turn": "turn", "mobile_model_coordinator": "coordinator",
    "mobile_model_context": "context", "mobile_model_call": "provider-call",
    "mobile_loopback_text_provider": "provider", "assistant_store": "store",
}


def _admitted_write_timeout(future, worker_id, *, dials, verified, provider_entered, writer_entered):
    phase = []
    if future.running() and worker_id is not None:
        frame = sys._current_frames().get(worker_id)
        for _ in range(40):
            if frame is None or len(phase) == 8:
                break
            label = _ADMITTED_WRITE_PHASES.get(frame.f_globals.get("__name__"))
            if label:
                phase.append(f"{label}:{frame.f_lineno}")
            frame = frame.f_back
        del frame
    if future.done():
        # No result body or exception message enters the host diagnostic.
        phase = []
        try:
            result = future.result(timeout=0)
            state = "returned-none" if result is None else "returned-true" if result is True else (
                "returned-false" if result is False else "unexpected-result")
        except BaseException:
            state = "worker-exception"
    else:
        state = "running" if future.running() else "not-started"
    return ("admitted writer not entered at original two-second gate; "
            f"worker={state}; stages={' <- '.join(phase) or 'not sampled'}; "
            f"dials={dials}; verified={verified}; provider_entered={int(provider_entered)}; "
            f"writer_entered={int(writer_entered)}")


class AdmittedWriterDiagnostics(unittest.TestCase):
    def test_finished_worker_classification_has_no_payload_or_exception_text(self):
        for result, label in ((None, "returned-none"), (True, "returned-true"), (False, "returned-false"),
                              ("fixture-secret-must-not-be-rendered", "unexpected-result")):
            with self.subTest(label=label):
                future = Future(); future.set_result(result)
                note = _admitted_write_timeout(future, None, dials=1, verified=1,
                                               provider_entered=False, writer_entered=False)
                self.assertIn(f"worker={label}", note)
                self.assertIn("stages=not sampled", note)
                self.assertNotIn("fixture-secret", note)
        future = Future(); future.set_exception(ValueError("private-exception-text"))
        note = _admitted_write_timeout(future, None, dials=0, verified=0,
                                       provider_entered=False, writer_entered=False)
        self.assertIn("worker=worker-exception", note)
        self.assertNotIn("private-exception-text", note)

    def test_running_worker_reports_only_bounded_fixed_stage_labels(self):
        seen, release = Event(), Event()
        worker = [None]

        def pending():
            private_frame_local = "fixture-frame-local-must-not-be-rendered"
            worker[0] = get_ident()
            seen.set()
            release.wait(2)
            return private_frame_local

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(pending)
            try:
                self.assertTrue(seen.wait(1))
                note = _admitted_write_timeout(future, worker[0], dials=1, verified=1,
                                               provider_entered=True, writer_entered=False)
                self.assertIn("worker=running", note)
                self.assertIn("fixture:", note)
                self.assertIn("provider_entered=1; writer_entered=0", note)
                self.assertNotIn("fixture-frame-local", note)
            finally:
                release.set()


class DesktopHTTPSTests(unittest.TestCase):
    def test_ordinary_adapter_import_does_not_require_linux_operation_control(self):
        source = """import sys
sys.modules["mobile_desktop_operation_permit"] = None
sys.modules["mobile_local_operation_ipc"] = None
import mobile_outbound_https
assert callable(mobile_outbound_https.open_loopback_desktop_https)
"""
        result = run([sys.executable, "-B", "-c", source], cwd=Path(__file__).resolve().parent,
                     capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def setUp(self):
        self.sockets = []
        self.dial = self.enterContext(patch("socket.socket", side_effect=lambda *_: self.sockets.pop(0)))
        self.wrap = self.enterContext(patch.object(ssl.SSLContext, "wrap_socket", autospec=True,
                                                  side_effect=lambda _, raw, **kwargs: raw))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("no DNS")))
        self.enterContext(patch.object(ssl.SSLContext, "load_cert_chain"))
        self.enterContext(patch.object(ssl.SSLContext, "load_verify_locations"))
        self.start()

    def start(self):
        peer = DesktopOutboundPeer("site", "desktop", "phone", "session")
        pin = OutboundIdentityPin(peer, "workspace", _URL, sha256(_DER).hexdigest(), port=8443)
        channel = AuthenticatedChannel(replace(peer), "workspace", _URL, monotonic() + 90, _DER, port=8443)
        self.identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        self.verify = Mock(return_value=True)
        self.args = dict(identity=self.identity, channel=channel, port=8443, ca_pem="local test CA",
                         certfile="client.pem", keyfile="client.key", verify_delivery=self.verify)
        self.transport = open_loopback_desktop_https(enabled=True, **self.args)
        self.route = _ApprovedRoute(self.identity.peer, "workspace", uuid4().hex, uuid4().hex, monotonic() + 60)
        self.scope = dict(workspace="workspace", deployment="site", desktop="desktop", device="phone",
                          session="session", thread_id=self.route.thread_id, generation=self.route.generation)
        self.op, self.prompt = str(uuid4()), "只传这一条"
        self.fields = dict(scope=self.scope, operation_id=self.op)
        self.offer = dict(self.fields, state="delivery", prompt=self.prompt, send_allowed=True,
                          original_reply_allowed=True)
        self.ready = dict(self.fields, state="ready", original_reply_allowed=True)
        self.ack = dict(self.fields, state="accepted")
        self.take = Mock(return_value="合成回答")

    def stage(self, doc, *, der=_DER, **kwargs):
        stream = _Socket(_response(doc, **kwargs), der)
        self.sockets.append(stream)
        return stream

    def poll(self):
        return self.transport.poll_verified(self.route)

    def publish(self):
        return self.transport.publish(self.route, self.op, self.take)

    def desktop_turn(self, answer):
        """Real store, owner and client. Only model output and sockets are scripted."""
        db = Path(self.enterContext(TemporaryDirectory())) / "workspace.sqlite"
        work = Workbench(db)
        self.addCleanup(work.close)
        app = AssistantStore(db)
        self.addCleanup(app.close)
        thread = app.new_thread("合成会话")["id"]
        model = LoopbackMobileTextProvider("synthetic", enabled=True)
        self.enterContext(patch.object(model, "_request", answer))
        client = open_desktop_outbound_client(
            enabled=True, workspace=self.identity.workspace, assistant=app, workbench=work,
            local_model=model, peer=self.identity.peer, thread_id=thread, transport=self.transport)
        self.addCleanup(client.close)
        self.assertTrue(client.confirm(client.review, confirmed=True))
        self.scope.update(thread_id=thread, generation=client._active[1].generation)
        self.stage(self.offer)

        def history():
            result = AssistantAPI(app).handle("GET", "/api/assistant/threads/" + thread)
            return [(m["role"], m["text"]) for m in result["messages"]]

        return client, history, app

    def test_retirement_immediately_after_poll_prevents_local_admission(self):
        provider = Mock(return_value="无效消息")
        client, history, _ = self.desktop_turn(provider)
        poll = self.transport.poll_verified

        def retire_after_poll(route):
            item = poll(route)
            self.identity.revoke()
            return item

        with patch.object(self.transport, "poll_verified", retire_after_poll):
            self.assertIsNone(client.run_once())
        self.verify.assert_called_once()
        provider.assert_not_called()
        self.assertEqual(history(), [])
        self.assertEqual(self.dial.call_count, 1)

    def test_channel_loss_during_model_drops_late_reply_even_without_ui_tick(self):
        for reason in ("revoke", "disconnect", "rotate"):
            with self.subTest(reason=reason):
                self.start()
                started, release = Event(), Event()

                def answer(_prompts, dispatched):
                    dispatched()
                    started.set()
                    return "迟到回复" if release.wait(5) else None

                client, history, _ = self.desktop_turn(answer)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    turn = pool.submit(client.run_once)
                    try:
                        self.assertTrue(started.wait(2))
                        self.assertEqual(history(), [("user", self.prompt)])
                        channel = self.args["channel"]
                        if reason == "rotate":
                            peer = replace(self.identity.peer, session="new-session")
                            pin = OutboundIdentityPin(peer, "workspace", _URL, sha256(_DER).hexdigest(), port=8443)
                            fresh = pool.submit(self.identity.rotate, expected=pin,
                                                channel=replace(channel, peer=peer)).result(timeout=1)
                            self.assertIsNotNone(fresh)
                            self.addCleanup(fresh.revoke)
                        else:
                            stop = self.identity.revoke if reason == "revoke" else channel.disconnect
                            pool.submit(stop).result(timeout=1)
                    finally:
                        release.set()
                    self.assertIsNone(turn.result(timeout=2))
                self.assertEqual(history(), [("user", self.prompt)])
                self.assertIsNone(client.run_once())
                self.verify.assert_called_once()

    def test_revoke_drains_admitted_write_but_ui_does_not_wait_or_publish(self):
        # A transaction that already passed the completion check may commit.
        # revoke() must drain it; retire() and status must remain nonblocking.
        provider_entered = Event()

        def answer(*_):
            provider_entered.set()
            return "已经获准保存"

        client, history, app = self.desktop_turn(answer)
        entered, release = Event(), Event()
        complete = app.complete_mobile_model_turn
        worker = [None]

        def run_observed():
            worker[0] = get_ident()
            return client.run_once()

        def in_writer(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return complete(*args, **kwargs)

        with (patch.object(app, "complete_mobile_model_turn", in_writer),
              ThreadPoolExecutor(max_workers=3) as pool):
            turn = pool.submit(run_observed)
            try:
                if not entered.wait(2):
                    self.fail(_admitted_write_timeout(turn, worker[0], dials=self.dial.call_count,
                                                     verified=self.verify.call_count,
                                                     provider_entered=provider_entered.is_set(),
                                                     writer_entered=entered.is_set()))
                self.assertIsNotNone(pool.submit(client.active_deadline).result(timeout=1))
                pool.submit(self.identity.retire).result(timeout=1)
                self.assertIsNone(pool.submit(client.active_deadline).result(timeout=1))
                drain = pool.submit(self.identity.revoke)
                with self.assertRaises(TimeoutError):
                    drain.result(timeout=.1)
            finally:
                release.set()
            drain.result(timeout=2)
            self.assertEqual(history(), [("user", self.prompt), ("assistant", "已经获准保存")])
            self.assertIsNone(turn.result(timeout=2))
        self.assertEqual(self.dial.call_count, 1)

    def test_retirement_after_completion_preserves_local_history(self):
        client, history, _ = self.desktop_turn(lambda *_: "已完成回复")
        self.stage(self.ready)
        self.stage(self.ack)
        self.assertTrue(client.run_once())
        self.identity.revoke()
        self.assertIsNone(client.run_once())
        self.assertEqual(history(), [("user", self.prompt), ("assistant", "已完成回复")])
        self.assertEqual(self.dial.call_count, 3)

    def test_configuration_cannot_redirect_a_verified_channel_to_another_port(self):
        # Even when a coordinator serves the identical leaf on both ports,
        # authorization belongs to the independently validated authority.
        with patch.object(ssl, "SSLContext", side_effect=AssertionError("TLS config was touched")):
            with self.assertRaises(ValueError):
                open_loopback_desktop_https(enabled=True, **(self.args | {"port": 9443}))
        self.dial.assert_not_called()
        self.verify.assert_not_called()
        self.assertTrue(self.identity.live())

    def test_no_dial_config_validation_and_exact_review(self):
        self.assertIsNone(open_loopback_desktop_https())
        self.assertIsNone(open_loopback_desktop_https(enabled=1, **self.args))
        for args in ({"port": True}, {"port": 0}, {"port": 65536}, {"identity": object()},
                     {"channel": replace(self.args["channel"])}, {"verify_delivery": None},
                     {"certfile": None}, {"keyfile": None}, {"ca_pem": ""}):
            with self.assertRaises(ValueError):
                open_loopback_desktop_https(enabled=True, **(self.args | args))
        tls = self.transport._tls
        self.assertTrue(tls.check_hostname)
        self.assertFalse(tls.hostname_checks_common_name)
        self.assertEqual(tls.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreaterEqual(tls.minimum_version, ssl.TLSVersion.TLSv1_2)
        launch = DesktopOutboundLaunch("workspace", self.identity.peer, _URL + ":8443",
                                       self.transport, "model", 11434)
        self.assertTrue(self.transport.matches_launch(launch))
        for args in ({"peer": replace(launch.peer)}, {"coordinator": _URL},
                     {"workspace": "other"}, {"transport": object()}):
            self.assertFalse(self.transport.matches_launch(replace(launch, **args)))
        self.transport.retire()
        self.transport.close()
        self.assertFalse(self.transport.matches_launch(launch))
        with self.assertRaises(ConnectionError):
            self.poll()
        self.dial.assert_not_called()

    def test_exact_poll_ready_publish_verification_once_no_secrets(self):
        idle = self.stage(dict(scope=self.scope, state="idle"))
        self.assertIsNone(self.poll())
        self.verify.assert_not_called()
        poll, ready, publication = map(self.stage, (self.offer, self.ready, self.ack))
        item = self.poll()
        self.assertIs(item.route, self.route)
        self.assertEqual((item.operation_id, item.prompt), (self.op, self.prompt))
        self.assertLessEqual(item.expires, monotonic() + 10)
        self.assertIs(self.publish(), True)
        self.take.assert_called_once_with(self.route, self.op)
        self.assertEqual(self.verify.call_count, 2)
        self.verify.assert_called_with(self.route, self.op, self.prompt)
        for stream, action, fields in (
            (idle, "poll", {"scope": self.scope}), (poll, "poll", {"scope": self.scope}),
            (ready, "ready", self.fields), (publication, "publish", dict(self.fields, reply="合成回答"))
        ):
            stream.connect.assert_called_once_with(("127.0.0.1", 8443))
            stream.do_handshake.assert_called_once()
            head, raw = stream.sent.split(b"\r\n\r\n")
            self.assertTrue(head.startswith(f"POST /v1/desktop/{action} HTTP/1.1\r\n".encode()))
            self.assertIn(f"Host: {_HOST}:8443".encode(), head)
            self.assertEqual(json.loads(raw), fields)
        self.assertEqual(self.dial.call_args.args, (socket.AF_INET, socket.SOCK_STREAM))
        self.assertEqual(self.wrap.call_args.kwargs["server_hostname"], _HOST)
        with self.assertRaises(ConnectionError):
            self.publish()
        self.assertEqual(self.dial.call_count, 4)
        self.take.assert_called_once()

    def test_malformed_or_redirected_poll_retires_without_authorizing(self):
        for kwargs in [
            {"status": 302, "extra": "Location: https://other.invalid/\r\n"},
            {"extra": "Content-Length: 123\r\n"},
            {"extra": "Transfer-Encoding: chunked\r\n"},
            {"extra": "Content-Encoding: gzip\r\n"},
            {"extra": "Content-Type: application/json\r\n"},
            {"length": 200000}, {"length": 65535},
        ]:
            self.stage(self.offer, **kwargs)
            with self.assertRaises(ConnectionError):
                self.poll()
            self.assertFalse(self.identity.live())
            self.verify.assert_not_called()
            self.start()

    def test_duplicate_nested_or_top_level_fields_and_non_json_fail_closed(self):
        for key in ("scope", "device", "send_allowed", None):
            raw = json.dumps(self.offer).encode()
            if key is None:
                raw = b"\xff" + raw
            else:
                token = json.dumps(key).encode() + b":"
                raw = raw.replace(token, token + b"null," + token)
            self.stage(raw)
            with self.assertRaises(ConnectionError):
                self.poll()
            self.assertFalse(self.identity.live())
            self.verify.assert_not_called()
            self.start()

    def test_deadline_before_publication_and_new_route_fence(self):
        for changed in (False, True):
            self.stage(self.offer)
            item = self.poll()
            if changed:
                self.route = replace(self.route)
            with patch("mobile_outbound_https.monotonic", return_value=(
                    monotonic() if changed else item.expires)):
                with self.assertRaises(ConnectionError):
                    self.publish()
            self.take.assert_not_called()
            self.assertFalse(self.identity.live())
            self.start()
        self.assertEqual(self.dial.call_count, 2)

    def test_allow_only_one_exact_positive_scoped_delivery(self):
        for changes in ({"send_allowed": 1}, {"original_reply_allowed": 1}, {"extra": True},
                        {"state": "idle"}, {"scope": {}}, {"operation_id": "invalid"},
                        {"prompt": " "}, {"prompt": "x" * 8001}, {"prompt": "\ud800"}):
            self.stage(self.offer | changes)
            with self.assertRaises(ConnectionError):
                self.poll()
            self.verify.assert_not_called()
            self.start()
        self.verify.return_value = 1
        self.stage(self.offer)
        with self.assertRaises(ConnectionError):
            self.poll()
        self.assertFalse(self.identity.live())

    def test_pinned_leaf_checked_before_any_application_bytes(self):
        stream = self.stage(self.offer, der=b"other leaf")
        with self.assertRaises(ConnectionError):
            self.poll()
        self.assertFalse(stream.sent)
        self.verify.assert_not_called()
        self.assertFalse(self.identity.live())

    def test_no_take_on_changed_ready_or_swapped_leaf_or_lost_local_grant(self):
        for case in ("wrong_operation", "unapproved", "other_leaf", "denied", "disconnected"):
            self.stage(self.offer)
            self.poll()
            if case == "wrong_operation":
                self.stage(dict(self.ready, operation_id=str(uuid4())))
            elif case == "unapproved":
                self.stage(dict(self.ready, original_reply_allowed=1))
            else:
                self.stage(self.ready)
                publisher = self.stage(self.ack, der=b"other" if case == "other_leaf" else _DER)
                if case == "denied":
                    self.verify.return_value = False
                if case == "disconnected":
                    self.verify.side_effect = lambda *_: self.args["channel"].disconnect() or True
            with self.assertRaises(ConnectionError):
                self.publish()
            self.take.assert_not_called()
            if case not in ("wrong_operation", "unapproved"):
                self.assertFalse(publisher.sent)
            self.assertFalse(self.identity.live())
            self.start()

    def test_no_retry_on_none_or_unconfirmed_receipt(self):
        for case in ("none", "wrong_receipt", "lost"):
            self.stage(self.offer)
            self.poll()
            self.stage(self.ready)
            if case == "none":
                self.take.return_value = None
            stream = self.stage(dict(self.ack, scope={}))
            if case == "lost":
                stream.raw = b""
            with self.assertRaises(ConnectionError):
                self.publish()
            self.assertEqual(bool(stream.sent), case != "none")
            self.assertFalse(self.identity.live())
            with self.assertRaises(ConnectionError):
                self.publish()
            self.take.assert_called_once()
            self.start()
