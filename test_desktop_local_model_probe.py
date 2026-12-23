"""Exact wired metadata boundary and native controller races (synthetic loopback only)."""
from contextlib import contextmanager
import errno
import json
import os
import socket
import socketserver
from threading import Event, Thread
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch

from desktop_local_model_dialog import ModelServiceCheck, _CONNECTION_TEXT
from desktop_local_model_probe import ModelAvailability as Available, read_model_availability
from desktop_local_model_settings import ModelSetting


_SELECTED = "demo/model:Q4"
_MARKER = "synthetic-private-provider-field"
_EXPECTED_REQUEST = (
    "GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: application/json\r\n"
    "Accept-Encoding: identity\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n"
)


def catalog(*rows):
    return json.dumps({"object": "list", "data": rows, "internal_notes": _MARKER}).encode()


def http(body=b"", *, status="200 OK", extra=(), length=True, mime=b"application/json"):
    headers = [b"HTTP/1.1 " + status.encode("ascii"), b"Connection: close"]
    if mime is not None:
        headers.append(b"Content-Type: " + mime)
    if length:
        headers.append(b"Content-Length: " + str(len(body)).encode("ascii"))
    return b"\r\n".join([*headers, *extra]) + b"\r\n\r\n" + body


@contextmanager
def provider(response):
    received, entered = [], Event()

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(1)
            raw = bytearray()
            while b"\r\n\r\n" not in raw and len(raw) <= 4096:
                chunk = self.request.recv(1024)
                if not chunk:
                    return
                raw.extend(chunk)
            received.append(bytes(raw))
            entered.set()
            try:
                if callable(response):
                    response(self.request)
                else:
                    self.request.sendall(response)
            except OSError:
                pass  # Cancellation legitimately closes a fixture client.

    with Server(("127.0.0.1", 0), Handler) as srv:
        runner = Thread(target=srv.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        runner.start()
        try:
            yield srv.server_address[1], received, entered
        finally:
            srv.shutdown()
            runner.join(1)
            assert not runner.is_alive()


class TestExplicitLocalModelProbe(TestCase):
    def probe(self, port, *, alias=_SELECTED, assistant_port=1, canceled=None):
        return read_model_availability(ModelSetting(alias, port), assistant_port=assistant_port,
                                       canceled=Event() if canceled is None else canceled)

    def test_real_socket_sends_only_fixed_metadata_request_and_does_not_consult_proxies(self):
        response = http(catalog(
            {"id": "other", "object": "model", "owned_by": _MARKER},
            {"id": _SELECTED, "object": "model", "metadata": {"source": _MARKER}},
        ), extra=(b"Set-Cookie: model-metadata-session=never-adopt",), mime=b"application/json; charset=UTF-8")
        with provider(http(catalog({"id": _SELECTED}))) as (proxy, visits, _):
            with provider(response) as (port, received, _), patch.dict(os.environ, {
                    "HTTP_PROXY": f"http://127.0.0.1:{proxy}",
                    "ALL_PROXY": f"http://127.0.0.1:{proxy}", "NO_PROXY": ""}):
                self.assertIs(self.probe(port), Available.LISTED)
                self.assertIs(self.probe(port), Available.LISTED)
                sent = _EXPECTED_REQUEST.format(port=port).encode()
                self.assertEqual(received, [sent, sent])
                self.assertNotIn(_SELECTED.encode(), sent)
                self.assertNotIn(_MARKER, _CONNECTION_TEXT[Available.LISTED])
            self.assertEqual(visits, [])

    def test_optional_review_formats_never_change_the_metadata_only_probe(self):
        with provider(http(catalog({"id": _SELECTED}))) as (port, received, _):
            for mode in ("gbnf", "json"):
                self.assertIs(read_model_availability(ModelSetting(_SELECTED, port, mode), assistant_port=1,
                                                      canceled=Event()), Available.LISTED)
            self.assertEqual(received, [_EXPECTED_REQUEST.format(port=port).encode()] * 2)

    def test_exact_case_sensitive_alias_only_not_a_display_name_or_substring(self):
        body = catalog({"id": _SELECTED.lower(), "display_name": _SELECTED},
                       {"id": _SELECTED + "-extra", "description": _SELECTED})
        with provider(http(body)) as (port, received, _):
            self.assertIs(self.probe(port), Available.NOT_LISTED)
            self.assertEqual(len(received), 1)
        with provider(http(catalog())) as (port, _, _):
            self.assertIs(self.probe(port), Available.NOT_LISTED)

    def test_redirect_never_leaves_selected_endpoint(self):
        with provider(http(catalog({"id": _SELECTED}))) as (other, visits, _):
            redirect = http(status="302 Found", extra=(f"Location: http://127.0.0.1:{other}/v1/models".encode(),))
            with provider(redirect) as (port, received, _):
                self.assertIs(self.probe(port), Available.UNKNOWN)
                self.assertEqual(len(received), 1)
            self.assertEqual(visits, [])

    def test_self_port_bad_setting_and_pre_cancellation_never_call_service(self):
        with provider(http(catalog({"id": _SELECTED}))) as (port, received, _):
            self.assertIs(self.probe(port, assistant_port=port), Available.UNKNOWN)
            self.assertIs(self.probe(port, alias="https://not-allowed.example"), Available.UNKNOWN)
            self.assertIs(self.probe(False), Available.UNKNOWN)
            cancel = Event()
            cancel.set()
            self.assertIs(self.probe(port, canceled=cancel), Available.CANCELED)
            self.assertEqual(received, [])

    def test_conservative_unknown_on_nonstandard_http_or_json(self):
        valid = catalog({"id": _SELECTED})
        unknowns = (
            http(valid, status="401 Unauthorized"), http(valid, status="404 Not Found"),
            http(valid, mime=b"text/html"), http(valid, extra=(b"Content-Encoding: gzip",)),
            http(valid, extra=(b"Content-Type: application/json",)),
            http(valid, extra=(b"Transfer-Encoding: chunked",)),
            http(valid, extra=(b"Content-Length: 9999",)),
            http(valid[:9], length=False, extra=(b"Content-Length: 9999",)),
            http(valid, length=False, extra=(b"Content-Length: 65537",)),
            http(valid + b" " * 65536, length=False),
            http(b'{"data":[{"id":"demo/model:Q4"}]}'),
            http(b'{"object":"list","data":[{"id":"demo/model:Q4","id":"wrong"}]}'),
            http(catalog({"id": _SELECTED}, {"id": _SELECTED})),
            http(catalog({"id": _SELECTED}, {"id": False})),
            http(catalog({"id": _SELECTED}, {"id": "valid", "object": "file"})),
            http(catalog(*({"id": str(i)} for i in range(257)))),
        )
        for number, wire in enumerate(unknowns):
            with self.subTest(response=number), provider(wire) as (port, _, _):
                self.assertIs(self.probe(port), Available.UNKNOWN)

    def test_standard_chunked_catalog_is_bounded_and_recognized(self):
        valid = catalog({"id": _SELECTED})
        body = f"{len(valid):X}\r\n".encode() + valid + b"\r\n0\r\n\r\n"
        wire = http(body, length=False, extra=(b"Transfer-Encoding: chunked",))
        with provider(wire) as (port, _, _):
            self.assertIs(self.probe(port), Available.LISTED)

    def test_connect_failures_are_not_reported_as_a_missing_alias(self):
        # A reserved but non-listening TCP port does not guarantee an
        # immediate refusal on every OS. Exercise the two distinct connect
        # outcomes at the socket boundary; the live wire timeout is below.
        outcomes = (
            (ConnectionRefusedError(errno.ECONNREFUSED, "synthetic refusal"), Available.UNREACHABLE),
            (socket.timeout("synthetic connect timeout"), Available.TIMEOUT),
        )
        for failure, expected in outcomes:
            with self.subTest(outcome=expected.value):
                conn = Mock(spec=socket.socket)
                conn.connect.side_effect = failure
                with patch("desktop_local_model_probe.socket.socket", return_value=conn) as open_socket:
                    self.assertIs(self.probe(32174), expected)
                open_socket.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)
                conn.connect.assert_called_once_with(("127.0.0.1", 32174))
                conn.sendall.assert_not_called()
                conn.close.assert_called_once_with()

    def test_total_deadline_covers_dripping_http_headers(self):
        def drip(sock):
            for b in http(catalog({"id": _SELECTED})):
                sock.sendall(bytes((b,)))
                sleep(.015)

        with provider(drip) as (port, _, _), patch("desktop_local_model_probe._DEADLINE", .18):
            began = monotonic()
            self.assertIs(self.probe(port), Available.TIMEOUT)
            self.assertLess(monotonic() - began, .9)


class TestModelServiceOwnerController(TestCase):
    def wait(self, predicate):
        until = monotonic() + 2
        while not predicate() and monotonic() < until:
            sleep(.01)
        self.assertTrue(predicate())

    def test_no_probe_until_explicit_start_and_format_off_stays_off(self):
        with patch("desktop_local_model_dialog.read_model_availability", side_effect=AssertionError("unexpected probe")) as start:
            ui = ModelServiceCheck(8765)
            self.assertIs(ui.state, Available.NOT_CHECKED)
            self.assertFalse(ui.start(None))
            self.assertFalse(ui.poll(None))
            ui.invalidate()
            ui.close()
            self.assertFalse(ui.start(ModelSetting(_SELECTED, 24866)))
            start.assert_not_called()

    def test_real_in_flight_cancel_closes_worker_without_stale_success(self):
        releases = Event()

        def held(sock):
            releases.wait(2)
            sock.sendall(http(catalog({"id": _SELECTED})))

        with provider(held) as (port, received, entered):
            setting = ModelSetting(_SELECTED, port)
            ui = ModelServiceCheck(1)
            self.addCleanup(ui.close)
            self.assertTrue(ui.start(setting))
            self.assertIs(ui.state, Available.CHECKING)
            self.assertTrue(entered.wait(1))
            self.assertFalse(ui.start(setting))
            ui.invalidate()
            self.wait(lambda: ui.poll(setting) or not ui.busy)
            self.assertIs(ui.state, Available.NOT_CHECKED)
            self.assertEqual(len(received), 1)
            releases.set()
            self.assertTrue(ui.start(setting))
            self.wait(lambda: ui.poll(setting) or not ui.busy)
            self.assertIs(ui.state, Available.LISTED)
            self.assertEqual(len(received), 2)

    def test_ABA_input_edit_and_window_close_fence_even_late_success(self):
        entered, release, observed, finished = Event(), Event(), [], Event()

        def ignore_cancellation(setting, *, assistant_port, canceled):
            observed.append(canceled)
            entered.set()
            try:
                self.assertTrue(release.wait(1))
                return Available.LISTED
            finally:
                finished.set()

        chosen = ModelSetting(_SELECTED, 18489)
        with patch("desktop_local_model_dialog.read_model_availability", side_effect=ignore_cancellation):
            ui = ModelServiceCheck(8765)
            self.assertTrue(ui.start(chosen))
            self.assertTrue(entered.wait(1))
            ui.invalidate()
            ui.invalidate()  # changed then restored the original raw inputs
            self.assertTrue(observed[0].is_set())
            release.set()
            self.wait(lambda: ui.poll(chosen) or not ui.busy)
            self.assertIs(ui.state, Available.NOT_CHECKED)
            self.assertTrue(finished.wait(1))

            entered.clear()
            finished.clear()
            release.clear()
            self.assertTrue(ui.start(chosen))
            self.assertTrue(entered.wait(1))
            ui.close()
            self.assertTrue(observed[1].is_set())
            release.set()
            self.assertTrue(finished.wait(1))
            self.assertFalse(ui.poll(chosen))
            self.assertIs(ui.state, Available.NOT_CHECKED)


class TestNativeModelProbeButton(TestCase):
    def test_native_button_explicit_then_input_change_clears_only_its_result(self):
        import tkinter as tk
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from desktop_local_model_dialog import LocalModelDialog
        from desktop_local_model_settings import DEFAULT_MODEL_URL, LocalModelPreferences, ModelLaunch

        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")
        self.addCleanup(root.destroy)
        tmp = Path(self.enterContext(TemporaryDirectory(prefix="dot-local-probe-tk-"))).resolve()
        prefs = LocalModelPreferences(tmp)
        dialog = LocalModelDialog(root, prefs, ModelLaunch(None, DEFAULT_MODEL_URL, "missing"), 1)
        self.addCleanup(dialog.close)

        with provider(http(catalog({"id": _SELECTED, "owned_by": _MARKER}))) as (port, visits, _):
            root.update()
            dialog.toggle.invoke()
            dialog.name.set(_SELECTED)
            dialog.port.set(str(port))
            self.assertEqual(str(dialog.test_button["state"]), "disabled")
            dialog.check_button.invoke()
            self.assertEqual(str(dialog.test_button["state"]), "normal")
            self.assertEqual(visits, [])
            dialog.test_button.invoke()
            until = monotonic() + 2
            while dialog.service_check.busy and monotonic() < until:
                root.update()
                sleep(.01)
            self.assertEqual(len(visits), 1)
            self.assertIn("未运行推理", dialog.service_detail.get())
            self.assertNotIn(_MARKER, dialog.service_detail.get())
            self.assertEqual(prefs.load().status, "missing")
            dialog.name.set("different")
            self.assertEqual(dialog.service_detail.get(), "未测试连接。")
            self.assertEqual(str(dialog.test_button["state"]), "disabled")
            self.assertEqual(len(visits), 1)
