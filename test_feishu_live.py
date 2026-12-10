import asyncio
import io
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from feishu_intake import FeishuIntake, Resource, ResourceUnavailable
from feishu_live import (
    ENABLE, ResourceFetcher, TOKEN_PATH, _receiver, _sdk_envelope,
    main, read_settings, run_transport,
)

try:
    import httpx
except ImportError:
    httpx = None


ENV = {
    "DOT_FEISHU_APP_ID": "cli_fake_app",
    "DOT_FEISHU_TENANT_KEY": "tenant_fake",
    "DOT_FEISHU_CHAT_ID": "oc_fake",
    "DOT_FEISHU_OWNER_OPEN_ID": "ou_fake",
    "DOT_FEISHU_APP_SECRET": "sensitive-test-value-only",
}
TOKEN = "synthetic-token-memory-only"
RES = Resource("om_file1", "file_v2_ABC", "summary.txt")


def envelope(key, *, kind="text", owner="ou_fake", tenant="tenant_fake",
             app="cli_fake_app", chat="oc_fake", chat_type="p2p", sender_type="user"):
    return {
        "schema": "2.0",
        "header": {"event_id": f"event_{key}", "event_type": "im.message.receive_v1",
                   "app_id": app, "tenant_key": tenant, "token": "must-not-persist"},
        "event": {
            "sender": {"sender_id": {"open_id": owner, "user_id": "must-not-persist"},
                       "sender_type": sender_type, "tenant_key": tenant},
            "message": {"message_id": f"om_{key}", "create_time": "100" if kind == "text" else "101",
                        "chat_id": chat, "chat_type": chat_type, "message_type": kind,
                        "content": json.dumps({"text": "/collect 3 Summarize the reports"}
                                              if kind == "text" else
                                              {"file_key": f"file_v2_{key}", "file_name": f"{key}.txt"}),
                        "root_id": None, "parent_id": None},
        },
    }


def typed(value):
    return NS(**{k: typed(v) for k, v in value.items()}) if isinstance(value, dict) else value


def fake_sdk(start, on_build=None):
    class Dispatcher:
        @classmethod
        def builder(cls, encrypt_key, verification_token):
            assert (encrypt_key, verification_token) == ("", "")
            return cls()

        def register_p2_im_message_receive_v1(self, callback):
            self.callback = callback
            return self

        def build(self):
            return self.callback

    class Client:
        def __init__(self, app_id, app_secret, *, event_handler, domain, log_level):
            assert app_id == ENV["DOT_FEISHU_APP_ID"]
            assert app_secret == ENV["DOT_FEISHU_APP_SECRET"]
            assert domain == "https://open.feishu.cn"
            assert log_level == "ERROR"
            self.handler = event_handler
            if on_build:
                on_build()

        def start(self):
            start(self.handler)

    return NS(EventDispatcherHandler=Dispatcher, ws=NS(Client=Client), LogLevel=NS(ERROR="ERROR"))


class TestFeishuLive(unittest.TestCase):
    def cli(self, argv, env, loaders=None):
        out, err = io.StringIO(), io.StringIO()
        sdk, http = loaders or (Mock(side_effect=AssertionError("no SDK import")),
                                Mock(side_effect=AssertionError("no HTTP import")))
        value = main(argv, env=env, sdk_loader=sdk, http_loader=http, out=out, err=err)
        return value, out.getvalue(), err.getvalue(), sdk, http

    def test_inactive_and_offline_check_never_import_or_create_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "untouched.sqlite"
            for args, env, want in [
                (["--run", "--db", str(db)], ENV, 2),
                (["--run", "--db", str(db)], dict(ENV, **{ENABLE: "false"}), 2),
                (["--run"], dict(ENV, **{ENABLE: "1"}), 2),
                (["--run", "--db", str(db)], {ENABLE: "1"}, 2),
                (["--run", "--db", str(db)], dict(ENV, **{ENABLE: "1", "SSLKEYLOGFILE": str(db)}), 2),
                (["--run", "--db", str(db)], dict(ENV, **{ENABLE: "1", "https_proxy": "http://proxy.invalid"}), 2),
                (["--check-config", "--db", str(db)], ENV, 0),
                (["--check-config"], {k: v for k, v in ENV.items() if k != "DOT_FEISHU_APP_SECRET"}, 0),
                (["--check-config"], dict(ENV, DOT_FEISHU_PLATFORM="https://evil.invalid"), 2),
            ]:
                with self.subTest(args=args, want=want):
                    rc, out, err, sdk, http = self.cli(args, env)
                    self.assertEqual(rc, want)
                    self.assertFalse(db.exists())
                    sdk.assert_not_called()
                    http.assert_not_called()
                    for fixture in ENV.values():
                        self.assertNotIn(fixture, out + err)

    def test_wire_failure_and_settings_do_not_display_credential(self):
        # SDK startup errors sometimes include connection/network context.
        with tempfile.TemporaryDirectory() as tmp:
            secret = ENV["DOT_FEISHU_APP_SECRET"]
            fake = fake_sdk(lambda callback: (_ for _ in ()).throw(RuntimeError(secret)))
            rc, out, err, *_ = self.cli(
                ["--run", "--db", str(Path(tmp) / "fixture.sqlite")],
                dict(ENV, **{ENABLE: "1"}), (lambda: fake, lambda: NS()))
            self.assertEqual(rc, 1)
            self.assertNotIn(secret, out + err)
            self.assertNotIn(secret, repr(read_settings(ENV)))

    def test_database_failure_is_not_acknowledged_as_success(self):
        error = sqlite3.OperationalError("content which must not be echoed")
        intake = NS(stage_authenticated=Mock(side_effect=error))
        wake = Mock()
        def start(callback):
            with self.assertRaisesRegex(RuntimeError, "safe to redeliver") as exc:
                callback(typed(envelope("start")))
            self.assertNotIn(str(error), str(exc.exception))
        _receiver(fake_sdk(start), read_settings(ENV), intake, wake).start()
        wake.set.assert_not_called()

    def test_sdk_callback_only_stages_then_worker_collects_once(self):
        main_thread = threading.get_ident()
        download_started, unblock = threading.Event(), threading.Event()
        got = []

        def fetch(resource, limit):
            self.assertNotEqual(threading.get_ident(), main_thread)
            self.assertEqual(limit, 256 * 1024)
            got.append(resource.message_id)
            if resource.message_id == "om_one":
                download_started.set()
                if not unblock.wait(2):
                    raise ResourceUnavailable("callback blocked unexpectedly")
            return f"fixture {resource.message_id}".encode()

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "fixture.sqlite"
            settings = read_settings(ENV)
            def start(callback):
                self.assertFalse(logging.getLogger("Lark").isEnabledFor(logging.CRITICAL))
                callback(typed(envelope("start")))
                for i, bad in enumerate([
                    {"owner": "ou_other"}, {"tenant": "tenant_other"},
                    {"app": "cli_other"}, {"chat": "oc_other"}, {"chat_type": "group"},
                    {"sender_type": "app"},
                ]):
                    callback(typed(envelope(f"reject{i}", kind="file", **bad)))
                callback(typed(envelope("one", kind="file")))
                try:
                    self.assertTrue(download_started.wait(1.5))
                    callback(typed(envelope("two", kind="file")))
                    callback(typed(envelope("two", kind="file")))
                    callback(typed(envelope("three", kind="file")))
                finally:
                    unblock.set()
                end = time.monotonic() + 3
                while time.monotonic() < end and len(got) < 3:
                    time.sleep(0.01)
            run_transport(settings, db, fake_sdk(start), fetch, err=io.StringIO())
            self.assertEqual(got, ["om_one", "om_two", "om_three"])
            with FeishuIntake(db, settings.route, Mock()) as observer:
                job, = observer.queued_jobs()
                self.assertEqual(job["instruction"], "Summarize the reports")
                self.assertEqual([f["event_id"] for f in job["files"]], got)
                self.assertEqual(observer.inbox.read_bytes(job["scope"], job["batch_id"], "om_two"),
                                 b"fixture om_two")
            for saved in Path(tmp).glob("*"):
                if saved.is_file():
                    self.assertNotIn(ENV["DOT_FEISHU_APP_SECRET"].encode(), saved.read_bytes())
                    self.assertNotIn(b"must-not-persist", saved.read_bytes())

    def test_projected_event_contains_no_vendor_token_or_secondary_identity(self):
        normalized = _sdk_envelope(typed(envelope("start")))
        self.assertNotIn("token", normalized["header"])
        self.assertNotIn("user_id", normalized["event"]["sender"]["sender_id"])


@unittest.skipUnless(httpx, "optional Feishu transport HTTPX dependency not installed")
class TestBoundedResources(unittest.TestCase):
    def fetcher(self, handler, *, settings=None, **kwargs):
        fetch = ResourceFetcher(settings or read_settings(ENV), httpx,
                                transport=httpx.MockTransport(handler), **kwargs)
        self.addCleanup(fetch.close)
        return fetch

    @staticmethod
    def token():
        return httpx.Response(200, json={"code": 0, "tenant_access_token": TOKEN, "expire": 7200})

    def test_allowlisted_token_and_file_operations_and_memory_token_cache(self):
        for platform, host in (("feishu", "open.feishu.cn"), ("lark", "open.larksuite.com")):
            with self.subTest(platform=platform):
                requests = []
                def handler(req):
                    self.assertEqual(req.url.host, host)
                    self.assertEqual(req.url.scheme, "https")
                    self.assertEqual(req.headers["Accept-Encoding"], "identity")
                    requests.append(req.method)
                    if req.method == "POST":
                        self.assertEqual(req.url.path, TOKEN_PATH)
                        self.assertEqual(json.loads(req.content), {
                            "app_id": ENV["DOT_FEISHU_APP_ID"],
                            "app_secret": ENV["DOT_FEISHU_APP_SECRET"],
                        })
                        self.assertNotIn("authorization", req.headers)
                        return self.token()
                    self.assertEqual(req.url.path, "/open-apis/im/v1/messages/om_file1/resources/file_v2_ABC")
                    self.assertEqual(dict(req.url.params), {"type": "file"})
                    self.assertEqual(req.headers["Authorization"], "Bearer " + TOKEN)
                    return httpx.Response(200, content=b"memo")
                fetch = self.fetcher(handler, settings=read_settings(dict(ENV, DOT_FEISHU_PLATFORM=platform)))
                with patch.dict(os.environ, {"HTTPS_PROXY": "http://evil.invalid:4444"}):
                    self.assertEqual(fetch(RES, 128), b"memo")
                    self.assertEqual(fetch(RES, 128), b"memo")
                self.assertEqual(requests, ["POST", "GET", "GET"])

    def test_disallowed_redirect_and_content_are_never_followed_or_downloaded(self):
        for bad in (
            lambda: httpx.Response(307, headers={"location": "https://evil.invalid/path"}),
            lambda: httpx.Response(200, stream=httpx.ByteStream(b"x"), headers={"Content-Length": "99"}),
            lambda: httpx.Response(200, stream=httpx.ByteStream(b"x"), headers={"Content-Encoding": "gzip"}),
            lambda: httpx.Response(200, stream=httpx.ByteStream(b"x"), headers={"Content-Type": "text/html"}),
            lambda: httpx.Response(200, json={"code": 123}),
        ):
            calls = []
            def handler(req):
                calls.append(req.url.host)
                return self.token() if req.method == "POST" else bad()
            with self.subTest(case=bad):
                fetch = self.fetcher(handler)
                with self.assertRaises(ResourceUnavailable):
                    fetch(RES, 32)
                self.assertEqual(calls, ["open.feishu.cn", "open.feishu.cn"])

    def test_stream_stops_at_byte_cap_even_without_content_length(self):
        touched = []
        class Large(httpx.AsyncByteStream):
            async def __aiter__(self):
                for i in range(500):
                    touched.append(i)
                    yield b"x" * 8
            async def aclose(self):
                touched.append("closed")
        fetch = self.fetcher(lambda req: self.token() if req.method == "POST"
                             else httpx.Response(200, stream=Large()))
        with self.assertRaises(ResourceUnavailable):
            fetch(RES, 32)
        self.assertEqual(touched, [0, 1, 2, 3, 4, "closed"])

    def test_total_deadline_stops_a_response_that_keeps_sending_bytes(self):
        shut = []
        class Trickle(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(100):
                    await asyncio.sleep(0.020)
                    yield b"x"
            async def aclose(self):
                shut.append(True)
        fetch = self.fetcher(lambda req: self.token() if req.method == "POST"
                             else httpx.Response(200, stream=Trickle()), deadline=0.10)
        start = time.monotonic()
        with self.assertRaisesRegex(ResourceUnavailable, "transport unavailable"):
            fetch(RES, 128)
        self.assertLess(time.monotonic() - start, 1)
        self.assertTrue(shut)

    def test_invalid_resource_never_reaches_transport(self):
        handler = Mock(side_effect=AssertionError("invalid request dispatched"))
        fetch = self.fetcher(handler)
        for resource in (Resource("../escape", "file", ""), Resource("ok", "?type=other", ""), RES):
            with self.assertRaises(ResourceUnavailable):
                fetch(resource, 10 if resource != RES else 262145)
        handler.assert_not_called()

    def test_json_attachment_allowed_only_with_attachment_disposition(self):
        fetch = self.fetcher(lambda req: self.token() if req.method == "POST" else httpx.Response(
            200, content=b'{"meaning":42}', headers={
                "Content-Type": "application/json", "Content-Disposition": 'attachment; filename="data.json"',
            }))
        self.assertEqual(fetch(RES, 32), b'{"meaning":42}')


class TestOfficialSdkContract(unittest.TestCase):
    def test_optional_real_sdk_event_model_and_registration_offline(self):
        try:
            import lark_oapi as lark
            from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
        except ModuleNotFoundError:
            self.skipTest("optional official SDK not installed")
        stage = Mock(return_value={"status": "pending"})
        event = P2ImMessageReceiveV1(envelope("vendor"))
        self.assertEqual(_sdk_envelope(event)["event"]["sender"]["sender_id"]["open_id"], "ou_fake")
        wake = Mock()
        # Instantiation + official dispatcher execution, no connecting code.
        with patch.object(lark.ws.Client, "start", side_effect=AssertionError("no connection")) as start:
            with patch.object(lark.ws.Client, "_get_conn_url",
                              side_effect=AssertionError("no SDK bootstrap")) as bootstrap:
                client = _receiver(lark, read_settings(ENV), NS(stage_authenticated=stage), wake)
                client._event_handler._do_without_validation(json.dumps(envelope("vendor")).encode())
                start.assert_not_called()
                bootstrap.assert_not_called()
        stage.assert_called_once()
        wake.set.assert_called_once()


if __name__ == "__main__":
    unittest.main()
