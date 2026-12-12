"""Real Chromium plus independent outbound desktop subprocess, isolated loopback.

Run only inside an isolated Linux namespace with loopback up, verified CHROME,
OpenSSL and certutil. A temporary CA is trusted solely in disposable Chromium
NSS homes and the worker's SSLContext. No system/user trust or proxy changes.
"""
from contextlib import closing
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import select
import socket
import ssl
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from playwright.sync_api import Error as BrowserError, expect, sync_playwright

from assistant_store import AssistantStore
from evidence.mobile.outbound_coordinator_fixture import FixtureScope
from evidence.mobile.outbound_tls_roundtrip_fixture import (
    ANSWER, APPROVED_PHONE, ASSET, DESK_HEADER, LOCAL_WORKER, PAGE, PHONE, PHONE_HEADER, QUESTION, WORK,
    Bridge, broker, require_isolation,
)


ROOT = Path(__file__).resolve().parents[2]
_CHILD = "evidence.mobile.outbound_tls_roundtrip_fixture"
_DENIED = {"state": "denied"}
_OTHER = "已选会话中新出现的本机消息"
_SOCK = re.compile(r"socket:\[([0-9]+)\]\Z")


def _run(*args):
    done = run(args, capture_output=True, timeout=15, check=False)
    if done.returncode != 0:
        raise RuntimeError("could not create isolated certificate fixture")


def certs(folder):
    ca, ca_key = folder / "ca.pem", folder / "ca.key"
    cert, key, csr = folder / "leaf.pem", folder / "leaf.key", folder / "leaf.csr"
    ext = folder / "leaf.cnf"
    ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                   "extendedKeyUsage=serverAuth\nsubjectAltName=IP:127.0.0.1\n", encoding="ascii")
    _run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj",
         "/CN=Disposable loopback proof CA", "-keyout", str(ca_key), "-out", str(ca),
         "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    _run("openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=127.0.0.1",
         "-keyout", str(key), "-out", str(csr))
    _run("openssl", "x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(ca_key),
         "-set_serial", "101", "-days", "1", "-extfile", str(ext), "-out", str(cert))
    return ca, cert, key


def browser_home(home, ca=None):
    home.mkdir()
    # Support both current Linux Chromium NSS locations; neither exists
    # outside this disposable browser HOME in this test.
    for path in (home / ".pki/nssdb", home / ".local/share/pki/nssdb"):
        path.mkdir(parents=True)
        _run("certutil", "-N", "-d", "sql:" + str(path), "--empty-password")
        if ca is not None:
            _run("certutil", "-A", "-d", "sql:" + str(path), "-n", "disposable fixture trust",
                 "-t", "C,,", "-i", str(ca))
    return dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                XDG_DATA_HOME=str(home / ".local/share"), XDG_CACHE_HOME=str(home / ".cache"))


def listeners_for(pid):
    """Kernel evidence for one owned child, not a scan of user processes/interfaces."""
    root = Path(f"/proc/{pid}")
    if not root.is_dir():
        raise AssertionError("desktop fixture process is not alive")
    inodes = set()
    for f in (root / "fd").iterdir():
        try:
            result = _SOCK.fullmatch(os.readlink(f))
        except FileNotFoundError:
            continue
        if result:
            inodes.add(result[1])
    owned = []
    for ip in ("tcp", "tcp6"):
        table = root / "net" / ip
        if table.exists():
            rows = table.read_text().splitlines()[1:]
            for row in rows:
                parts = row.split()
                if parts[3] == "0A" and parts[9] in inodes:
                    owned.append(parts[1])
    return owned


class OutboundChromiumRoundTrip(unittest.TestCase):
    def setUp(self):
        require_isolation()
        self.temp = Path(self.enterContext(TemporaryDirectory(prefix="dot-tls-outbound-synthetic-")))
        self.coordinator_root = self.temp / "broker"
        self.coordinator_root.mkdir()
        self.ca, cert, key = certs(self.coordinator_root)
        self.broker_files = {f.name for f in self.coordinator_root.iterdir()}
        desktop = self.temp / "desktop"
        desktop.mkdir()
        self.db = desktop / "private.sqlite"
        self.app = self.enterContext(closing(AssistantStore(self.db)))
        self.thread = self.app.new_thread("合成手机桌面共享会话")["id"]
        foreign = self.app.new_thread("别的合成会话")["id"]
        self.app.append(foreign, "user", "not-visible-in-proof")
        self.app.save_memory("synthetic-memory-not-forwarded")
        self.scope = FixtureScope("fixture-workspace", "fixture-phone", self.thread, str(uuid4()))
        self.bridge = Bridge(self.scope)
        self.server = self.enterContext(broker(cert, key, self.bridge))
        self.chrome = os.environ.get("CHROME")
        self.assertTrue(self.chrome and Path(self.chrome).is_file())
        self.playwright = None
        self.trust = ssl.create_default_context(cafile=str(self.ca))

    def browser(self, *, trust=True):
        # The raw HTTP contract case does not need a browser. Starting a
        # sync driver there can leave its initialization pending at teardown.
        if self.playwright is None:
            self.playwright = self.enterContext(sync_playwright())
        env = browser_home(self.temp / ("trusted-home" if trust else "untrusted-home"),
                           self.ca if trust else None)
        launch = self.playwright.chromium.launch(executable_path=self.chrome, env=env,
            args=["--disable-background-networking", "--disable-quic", "--no-proxy-server"])
        self.addCleanup(launch.close)
        return launch

    def page(self, launch, *, approved=True, width=390):
        hdr = {PHONE_HEADER: APPROVED_PHONE} if approved else {}
        context = self.enterContext(closing(launch.new_context(viewport={"width": width, "height": 844},
            is_mobile=True, has_touch=True, ignore_https_errors=False, service_workers="block",
            extra_http_headers=hdr)))
        requests, outside = [], []
        self.requests = requests
        self.outside = outside

        def gate(route):
            url = route.request.url
            if url.startswith(self.server.origin + "/"):
                requests.append((route.request.method, url))
                route.continue_()
            else:
                outside.append(url)
                route.abort()

        page = context.new_page()
        self.addCleanup(self._close_page, page)
        page.route("**/*", gate)
        response = page.goto(self.server.origin + PAGE, wait_until="domcontentloaded")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertTrue(page.evaluate("isSecureContext"))
        return page

    @staticmethod
    def _close_page(page):
        if not page.is_closed():
            # Drain one in-flight status poll before destroying the context.
            page.evaluate("() => dispatchEvent(new Event('pagehide'))")
            page.unroute_all(behavior="wait")
            page.close()

    def send(self, page, body=QUESTION):
        field = page.get_by_role("textbox", name="本次消息")
        # This evidence supplies only the fixed synthetic draft; it is not
        # a keyboard/IME test. The actual Chromium Send tap, HTTPS, browser
        # polling, result rendering and acknowledgement below are unmocked.
        field.evaluate("(node, value) => { node.value = value; }", body)
        expect(field).to_have_value(body)
        with page.expect_response(lambda response: response.url == self.server.origin + PHONE + "send",
                                  timeout=6000) as evidence:
            page.get_by_role("button", name="发送消息").tap()
        return evidence.value.status

    @staticmethod
    def status(page, text):
        expect(page.locator("#status")).to_have_text(text, timeout=5500)

    def child(self):
        worker = Popen([os.sys.executable, "-B", "-m", _CHILD, "--worker", str(self.db), str(self.ca),
                       str(self.server.server_port), self.scope.thread, self.scope.turn],
                       cwd=ROOT, stdin=PIPE, stdout=PIPE, stderr=PIPE, text=True)
        self.addCleanup(self._cleanup_worker, worker)
        self.line(worker, "desktop-connected")
        return worker

    @staticmethod
    def _cleanup_worker(worker):
        if worker.poll() is None:
            try:
                worker.communicate(input="stop\n", timeout=3)
            except Exception:
                worker.kill()
                worker.communicate(timeout=3)
        else:
            worker.communicate(timeout=3)

    def line(self, worker, expected):
        ready, _, _ = select.select([worker.stdout], [], [], 6)
        self.assertTrue(ready, "synthetic desktop did not reach its bounded checkpoint")
        observed = worker.stdout.readline().strip()
        self.assertEqual(observed, expected)

    @staticmethod
    def signal(worker, command):
        worker.stdin.write(command + "\n")
        worker.stdin.flush()

    def retained(self):
        messages = [(item["role"], item["text"]) for item in self.app.history(self.thread)]
        with self.app._tx():
            row = self.app._db.execute("""SELECT state,attempts FROM assistant_turn_operations
                                         WHERE id=? AND thread_id=?""", (self.scope.turn, self.thread)).fetchone()
        return messages, tuple(row) if row else None

    def raw(self, path, body=b"{}", headers=(), context=None, host="127.0.0.1"):
        with closing(HTTPSConnection(host, self.server.server_port, context=context or self.trust, timeout=3)) as client:
            client.putrequest("POST", path)
            client.putheader("Content-Length", str(len(body)))
            for key, value in headers:
                client.putheader(key, value)
            client.endheaders(body)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read(4000))

    def test_320_offline_no_queue_then_actual_outbound_worker_and_browser_same_chat_once(self):
        page = self.page(self.browser(), width=320)
        self.status(page, "电脑未连接")
        self.assertEqual(self.send(page), 200)
        self.status(page, "电脑未连接")
        self.assertEqual(self.retained(), ([], None))
        self.assertIsNone(self.bridge.core._text)
        self.assertIsNone(self.bridge.core._fingerprint)
        worker = self.child()
        self.status(page, "电脑已连接")
        self.assertEqual(self.retained(), ([], None))
        self.assertEqual(self.send(page), 200)
        self.line(worker, "provider-started")
        self.status(page, "电脑已保存，处理中")
        self.assertEqual(self.retained(), ([("user", QUESTION)], ("running", 1)))
        self.assertEqual(listeners_for(worker.pid), [])
        endpoint = f"0100007F:{self.server.server_port:04X}"
        self.assertIn(endpoint, listeners_for(os.getpid()))
        self.assertIsNone(self.bridge.core._text)
        self.assertEqual(self.send(page), 200)  # identical action while already claimed
        self.status(page, "电脑已保存，处理中")
        self.assertEqual(self.retained(), ([("user", QUESTION)], ("running", 1)))
        self.signal(worker, "continue")
        self.line(worker, "desktop-finished:200:reply")
        self.status(page, "已回复")
        expect(page.locator("#reply")).to_have_text(ANSWER)
        self.assertEqual(self.retained(), ([("user", QUESTION), ("assistant", ANSWER)], ("complete", 1)))
        page.get_by_role("button", name="确认收到").tap()
        self.status(page, "已确认收到")
        self.assertIsNone(self.bridge.core._reply)
        self.assertEqual(self.send(page), 200)
        self.status(page, "已确认收到")
        self.assertEqual(self.retained(), ([("user", QUESTION), ("assistant", ANSWER)], ("complete", 1)))
        for op in ("saved", "begin", "finish"):
            self.assertEqual(self.bridge.events[WORK + op], 1)
        self.assertEqual(self.bridge.events[PHONE + "send"], 4)  # offline, live, in-flight replay, completed replay
        self.assertEqual(self.outside, [])
        self.assertTrue(page.evaluate("!document.cookie && !localStorage.length && !sessionStorage.length"))
        self.assertEqual({f.name for f in self.coordinator_root.iterdir()}, self.broker_files)
        for file in self.coordinator_root.iterdir():
            self.assertNotIn(QUESTION.encode(), file.read_bytes())
            self.assertNotIn(ANSWER.encode(), file.read_bytes())
        for _, url in self.requests:
            self.assertNotIn("?", url)
            self.assertNotIn(QUESTION, url)
        self.assertNotIn("synthetic-memory-not-forwarded", page.locator("main").inner_text())
        self.assertNotIn("not-visible-in-proof", page.locator("main").inner_text())
        self.signal(worker, "stop")
        self.assertEqual(worker.wait(3), 0)

    def test_390_local_and_broker_revocation_while_desktop_provider_is_paused(self):
        page = self.page(self.browser(), width=390)
        worker = self.child()
        self.status(page, "电脑已连接")
        self.assertEqual(self.send(page), 200)
        self.line(worker, "provider-started")
        self.status(page, "电脑已保存，处理中")
        self.assertTrue(self.bridge.revoke())
        self.status(page, "没有续聊权限")
        self.signal(worker, "revoke")
        self.line(worker, "desktop-finished:403:none")
        expect(page.locator("#reply")).to_be_hidden()
        self.assertIsNone(self.bridge.core._reply)
        self.assertEqual(self.retained(), ([("user", QUESTION)], ("running", 1)))
        self.signal(worker, "stop")
        self.assertEqual(worker.wait(3), 0)

    def test_430_newer_desktop_chat_suppresses_old_reply(self):
        page = self.page(self.browser(), width=430)
        worker = self.child()
        self.status(page, "电脑已连接")
        self.assertEqual(self.send(page), 200)
        self.line(worker, "provider-started")
        self.app.append(self.thread, "user", _OTHER)
        self.signal(worker, "continue")
        self.line(worker, "desktop-finished:200:none")
        self.status(page, "未生成回复")
        expect(page.locator("#reply")).to_be_hidden()
        self.assertEqual(self.retained(), ([("user", QUESTION), ("user", _OTHER)], ("running", 1)))
        self.signal(worker, "stop")
        self.assertEqual(worker.wait(3), 0)

    def test_coordinator_cannot_substitute_text_outside_native_exact_approval(self):
        page = self.page(self.browser())
        worker = self.child()
        self.status(page, "电脑已连接")
        self.assertEqual(self.send(page, "这不是电脑已确认的文本。"), 200)
        self.line(worker, "local-approval-denied")
        self.status(page, "是否送达未知")
        self.assertEqual(self.retained(), ([], None))
        self.assertNotIn(WORK + "saved", self.bridge.events)
        self.assertIsNone(self.bridge.core._text)
        self.assertEqual(worker.wait(3), 0)

    def test_expired_broker_lease_drops_late_reply_even_if_desktop_saved_it(self):
        page = self.page(self.browser())
        worker = self.child()
        self.status(page, "电脑已连接")
        self.assertEqual(self.send(page), 200)
        self.line(worker, "provider-started")
        self.bridge.expire_lease()
        self.status(page, "是否送达未知")
        self.signal(worker, "continue")
        self.line(worker, "desktop-finished:403:reply")
        self.assertEqual(self.retained(), ([("user", QUESTION), ("assistant", ANSWER)], ("complete", 1)))
        expect(page.locator("#reply")).to_be_hidden()
        self.assertIsNone(self.bridge.core._reply)
        self.signal(worker, "stop")
        self.assertEqual(worker.wait(3), 0)

    def test_real_browser_untrusted_cert_and_unapproved_fixture_context_are_refused(self):
        untrusted_session = self.enterContext(closing(self.browser(trust=False).new_context(ignore_https_errors=False)))
        untrusted = untrusted_session.new_page()
        try:
            with self.assertRaisesRegex(BrowserError, "ERR_CERT_AUTHORITY_INVALID"):
                untrusted.goto(self.server.origin + PAGE, wait_until="domcontentloaded", timeout=6000)
        finally:
            untrusted.close()
        trusted = self.browser()
        unapproved = self.page(trusted, approved=False)
        self.status(unapproved, "没有续聊权限")
        expect(unapproved.get_by_role("button", name="发送消息")).to_be_disabled()
        armed = self.page(trusted)
        self.status(armed, "电脑未连接")
        self.assertEqual(self.outside, [])
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.raw(WORK + "connect", context=ssl.create_default_context(),
                     headers=(("Content-Type", "application/json"), (DESK_HEADER, LOCAL_WORKER)))
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.raw(WORK + "connect", host="localhost",
                     headers=(("Content-Type", "application/json"), (DESK_HEADER, LOCAL_WORKER)))

    def test_fixed_target_closed_media_and_origin_refuse_extra_scope_files_and_generic_paths(self):
        good = (("Content-Type", "application/json"), ("Origin", self.server.origin),
                ("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Mode", "same-origin"),
                ("Sec-Fetch-Dest", "empty"), (PHONE_HEADER, APPROVED_PHONE))
        for path in ("/api/assistant", PHONE + "history", PHONE + "memory", PHONE + "file", PHONE + "status?x=1",
                     "/_proof/desk/admin", "//_proof/phone/status"):
            self.assertEqual(self.raw(path, headers=good), (403, _DENIED))
        for headers in (good[1:] + (("Content-Type", "text/plain"),),
                        good[:1]+(("Origin", "https://example.invalid"),)+good[2:],
                        good+(("Cookie", "fake-role=yes"),),
                        good+(("Content-Type", "application/json"),),
                        good+(("X-Forwarded-Host", "127.0.0.1"),),
                        good[:-1]+((DESK_HEADER, LOCAL_WORKER),)):
            self.assertEqual(self.raw(PHONE + "status", headers=headers), (403, _DENIED))
        for body in (b'{"thread":"other","text":"x"}', b'{"text":"a","text":"b"}', b'{"files":[]}',
                     b'{"text":{"text":"nested"}}', b'{"text":"x","url":"file:///tmp/path"}'):
            self.assertEqual(self.raw(PHONE + "send", body, good), (403, _DENIED))
        self.assertEqual(self.bridge.events, {})
        self.assertEqual(self.retained(), ([], None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
