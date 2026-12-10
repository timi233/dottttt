"""One-command pilot contract: all Feishu activity is synthetic; HTTP only on loopback."""
from contextlib import closing
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import feishu_pilot as pilot
from feishu_intake import FeishuIntake
from feishu_live import ENABLE, TOKEN_PATH, read_settings
from server import Workbench
from test_feishu_live import ENV, TOKEN, envelope, fake_sdk, httpx, typed


OPT_IN = {**ENV, ENABLE: "1"}


class PilotFixture(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "pilot.sqlite3"

    def args(self, port=0, *extras):
        return ["--run", "--db", str(self.db), "--port", str(port), *extras]



class PilotTests(PilotFixture):
    def test_disabled_check_and_invalid_config_touch_no_sdk_socket_or_database(self):
        for args, env, expected in (
            (self.args(), ENV, 2),
            (["--check-config", "--db", str(self.db)], OPT_IN, 0),
            (["--check-config", "--retry-one-file"], OPT_IN, 2),
            (self.args(65536), OPT_IN, 2),
            (self.args(), {**OPT_IN, "HTTPS_PROXY": "https://proxy.invalid"}, 2),
            (["--run", "--db", ":memory:"], OPT_IN, 2),
        ):
            with self.subTest(args=args), patch.object(pilot, "serve") as serve:
                sdk, http = Mock(), Mock()
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(expected, pilot.main(
                    args, env=env, sdk_loader=sdk, http_loader=http, out=out, err=err))
                sdk.assert_not_called()
                http.assert_not_called()
                serve.assert_not_called()
                self.assertFalse(self.db.exists())
                self.assertNotIn(ENV["DOT_FEISHU_APP_SECRET"], out.getvalue() + err.getvalue())

    @unittest.skipUnless(os.name == "posix", "Unix directory permissions only")
    def test_public_directory_rejected_without_sdk_or_database(self):
        public = self.db.parent / "public"
        public.mkdir()
        public.chmod(0o755)
        self.db = public / "pilot.sqlite"
        load = Mock()
        err = io.StringIO()
        self.assertEqual(2, pilot.main(self.args(), env=OPT_IN, sdk_loader=load, err=err))
        self.assertIn("0700", err.getvalue())
        self.assertFalse(self.db.exists())
        load.assert_not_called()

    def test_port_collision_does_not_start_sdk_or_touch_database(self):
        modes = [False, True] if hasattr(socket, "SO_EXCLUSIVEADDRUSE") else [False]
        for exclusive in modes:
            with self.subTest(exclusive=exclusive), closing(socket.socket()) as blocking:
                if exclusive:
                    blocking.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                blocking.bind(("127.0.0.1", 0))
                blocking.listen()
                port = blocking.getsockname()[1]
                sdk, http = Mock(), Mock()
                err = io.StringIO()
                self.assertEqual(1, pilot.main(self.args(port), env=OPT_IN, sdk_loader=sdk,
                                               http_loader=http, err=err))
                self.assertIn("port already in use", err.getvalue())
                self.assertFalse(self.db.exists())
                sdk.assert_not_called()
                http.assert_not_called()


@unittest.skipUnless(httpx, "optional HTTPX not installed")
class PilotFlowTests(PilotFixture):
    def request(self, port, path, data=None, expected=200):
        with closing(HTTPConnection("127.0.0.1", port, timeout=4)) as link:
            link.request("POST" if data is not None else "GET", path,
                         None if data is None else json.dumps(data).encode(),
                         {"Content-Type": "application/json"})
            result = link.getresponse()
            body = json.loads(result.read())
            self.assertEqual(expected, result.status, body)
            return body

    def wait_until(self, get):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            answer = get()
            if answer:
                return answer
            time.sleep(.02)
        self.fail("pilot did not reach its expected local state")

    def alert(self, port):
        return self.request(port, "/api/assistant")["alerts"]

    def launch(self, callback, *, options=(), expect=0, downloaded=None):
        out, err = io.StringIO(), io.StringIO()
        external, failures, sdk_ports = [], [], []
        caller = threading.get_ident()

        def resource_requests(req):
            self.assertEqual(("https", "open.feishu.cn"), (req.url.scheme, req.url.host))
            external.append((req.method, req.url.path))
            if req.method == "POST":
                self.assertEqual(TOKEN_PATH, req.url.path)
                self.assertEqual(ENV["DOT_FEISHU_APP_SECRET"], json.loads(req.content)["app_secret"])
                return httpx.Response(200, json={"code": 0, "tenant_access_token": TOKEN, "expire": 3600})
            self.assertEqual("GET", req.method)
            match = re.fullmatch(r"/open-apis/im/v1/messages/om_([a-z0-9]+)/resources/file_v2_\1", req.url.path)
            self.assertIsNotNone(match, "only pinned resource downloads are permitted")
            self.assertEqual({"type": "file"}, dict(req.url.params))
            self.assertEqual(f"Bearer {TOKEN}", req.headers["Authorization"])
            name = match[1]
            if downloaded is not None:
                downloaded.append(name)
            return httpx.Response(200, content=f"synthetic resource {name}\n".encode())

        def fake_http(**kwargs):
            return httpx.AsyncClient(**kwargs, transport=httpx.MockTransport(resource_requests))

        def start(handler):
            try:
                self.assertEqual(caller, threading.get_ident(), "SDK must run on the CLI thread")
                port = int(re.search(r"http://127\.0\.0\.1:(\d+)/assistant", out.getvalue())[1])
                sdk_ports.append(port)
                self.assertEqual("offline", self.request(port, "/api/config")["mode"])
                callback(port, handler, external)
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as exc:
                failures.append(exc)
                raise

        sdk = fake_sdk(start)
        code = pilot.main(self.args(0, *options), env=OPT_IN, out=out, err=err,
                          sdk_loader=lambda: sdk,
                          http_loader=lambda: SimpleNamespace(AsyncClient=fake_http, HTTPError=httpx.HTTPError))
        if failures:
            raise failures[0]
        self.assertEqual(expect, code, err.getvalue())
        self.assertNotIn(ENV["DOT_FEISHU_APP_SECRET"], out.getvalue() + err.getvalue())
        self.assertNotIn(TOKEN, out.getvalue() + err.getvalue())
        if sdk_ports:
            with closing(socket.socket()) as probe:
                probe.settimeout(.5)
                self.assertNotEqual(0, probe.connect_ex(("127.0.0.1", sdk_ports[0])),
                                    "pilot left its Workbench listener running")
        return external, err.getvalue()

    def test_single_entry_receives_three_and_delivers_exactly_one_local_result(self):
        fetched = []
        def callback(port, stage, external):
            stage(typed(envelope("start")))
            stage(typed(envelope("other", kind="file", owner="ou_not_authorized")))
            for i, name in enumerate(("one", "two", "three"), 1):
                stage(typed(envelope(name, kind="file")))
                self.wait_until(lambda: len(fetched) == i)
                if i < 3:
                    self.assertEqual([], self.request(port, "/api/tasks")["tasks"])
                    self.assertEqual([], self.alert(port))
            [notice] = self.wait_until(lambda: self.alert(port))
            self.assertEqual("complete", notice["outcome"])
            answer = self.request(port, f"/api/tasks/{notice['task_id']}")
            self.assertEqual("feishu", answer["source"])
            self.assertEqual(["one.txt", "two.txt", "three.txt"],
                             [f["filename"] for f in answer["result"]["files"]])
            for part in ("one", "two", "three"):
                self.assertIn("synthetic resource " + part, answer["result"]["text"])
            stage(typed(envelope("three", kind="file")))
            self.assertEqual([notice], self.alert(port))
            self.request(port, "/api/feishu/register", {"batch_id": notice["task_id"]}, expected=404)

        calls, err = self.launch(callback, downloaded=fetched)
        self.assertEqual("", err)
        self.assertEqual(["POST", "GET", "GET", "GET"], [method for method, _ in calls])
        self.assertEqual(["one", "two", "three"], fetched)

    def test_startup_recovers_unregistered_outbox_and_replay_preserves_read_state(self):
        route = read_settings(ENV).route
        with FeishuIntake(self.db, route, lambda resource, limit: b"disconnected fixture") as intake:
            key = intake.submit_authenticated(envelope("start"))["batch_id"]
            for entry in ("one", "two", "three"):
                intake.submit_authenticated(envelope(entry, kind="file"))
        def first(port, stage, external):
            [notice] = self.wait_until(lambda: self.alert(port))
            self.assertEqual(key, notice["task_id"])
            self.request(port, "/api/assistant/alerts", {"id": notice["id"], "dismiss": True})
            raise KeyboardInterrupt  # CLI shutdown must also stop and release Workbench.
        self.assertEqual([], self.launch(first, expect=130)[0])
        def second(port, stage, external):
            stage(typed(envelope("three", kind="file")))
            self.assertEqual([], self.alert(port))
            self.assertEqual("complete", self.request(port, f"/api/tasks/{key}")["state"])
        self.assertEqual([], self.launch(second)[0])

    def test_opt_in_retry_repairs_no_more_than_one_previously_failed_file(self):
        route = read_settings(ENV).route
        with FeishuIntake(self.db, route, lambda resource, limit: None) as intake:
            key = intake.submit_authenticated(envelope("start"))["batch_id"]
            for entry in ("one", "two", "three"):
                intake.submit_authenticated(envelope(entry, kind="file"))
        idle, _ = self.launch(lambda port, stage, external: self.assertEqual([], self.alert(port)))
        self.assertEqual([], idle)
        fetched = []
        def retry(port, stage, external):
            self.wait_until(lambda: fetched)
            self.assertEqual([], self.alert(port))
        calls, _ = self.launch(retry, options=("--retry-one-file",), downloaded=fetched)
        self.assertEqual(["one"], fetched)
        self.assertEqual(["POST", "GET"], [method for method, _ in calls])
        with FeishuIntake(self.db, route, Mock()) as intake:
            self.assertEqual(1, intake.inbox.status(route.scope("om_start"), key)["ready"])

    def test_handoff_error_stays_local_and_is_not_retried_by_timer(self):
        route = read_settings(ENV).route
        with FeishuIntake(self.db, route, lambda resource, limit: b"ready fixture") as intake:
            key = intake.submit_authenticated(envelope("start"))["batch_id"]
            for entry in ("one", "two", "three"):
                intake.submit_authenticated(envelope(entry, kind="file"))
        with patch.object(Workbench, "register_feishu_jobs",
                          side_effect=sqlite3.OperationalError("secret synthetic details")) as handoff:
            def deferred(port, stage, external):
                self.wait_until(lambda: handoff.call_count)
                time.sleep(.55)  # Cross the receive worker's idle wake, with no new event.
                self.assertEqual(1, handoff.call_count)
                self.assertEqual([], self.request(port, "/api/tasks")["tasks"])
            calls, err = self.launch(deferred)
            self.assertEqual([], calls)
            self.assertIn("handoff deferred", err)
            self.assertNotIn("secret synthetic details", err)
        def recovered(port, stage, external):
            [notice] = self.wait_until(lambda: self.alert(port))
            self.assertEqual(key, notice["task_id"])
        self.assertEqual([], self.launch(recovered)[0])


if __name__ == "__main__":
    unittest.main()
