"""Packaged launcher entry, not a release/deployment or device test.

Exercise the exact source entry in a disposable private profile and (on
Linux) a loopback-only network namespace with real Tk/X11. Optional bundled
modules are imported to ensure that availability isn't treated as consent.
"""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import select
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / "unix_frozen_entry.py"
MODEL_HINT_PORT = 101
PROXY_HINT_PORT = 102
RELAY_HINT_PORT = 103
_AUDIT = r"""
import json
import os
from pathlib import Path
import runpy
import sys

entry, decoy, audit, *args = sys.argv[1:]
decoy = Path(decoy)
record = os.open(audit, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
def write(kind, value):
    os.write(record, (json.dumps((kind, value), ensure_ascii=True) + "\n").encode("ascii"))

def guard(event, value):
    if event in ("open", "os.listdir", "os.scandir", "os.readlink") and isinstance(value[0], (bytes, str)):
        path = Path(os.path.abspath(os.fsdecode(value[0])))
        if path == decoy or decoy in path.parents:
            write("blocked_open", path.name)
            raise PermissionError("decoy resources must not be opened")
    elif event in ("socket.bind", "socket.connect"):
        address = value[1]
        # The stdlib desktop HTTP client uses IPv4 loopback. OS/Tk local IPC,
        # where present, does not indicate a remote phone/model connection.
        if isinstance(address, tuple):
            write(event, address)
            if len(address) != 2 or address[0] != "127.0.0.1" or address[1] in (101, 102, 103):
                raise PermissionError("unexpected synthetic socket")
    elif event == "socket.getaddrinfo" and value[0] not in ("127.0.0.1", None):
        write("blocked_resolution", value[0])
        raise PermissionError("no DNS resolution by packaged startup")

sys.addaudithook(guard)
# Bundles ship these optional, ordinarily dormant capabilities. Import the
# actual modules, not stand-ins, before invoking the packaged entry point.
import mobile_first_party_host
import mobile_outbound_runtime
import mobile_windows_private_preflight
import desktop_local_model_settings
from mobile_outbound_identity import AuthenticatedChannel

sys.argv = [entry, *args]
runpy.run_path(entry, run_name="__main__")
"""


def http(port, method, target, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=True).encode("ascii")
    headers = {"Origin": f"http://127.0.0.1:{port}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        conn.request(method, target, data, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())


class PackagedDefaultOffTest(unittest.TestCase):
    def setUp(self):
        private = Path(self.enterContext(TemporaryDirectory(prefix="dot-packaged-default-off-"))).resolve()
        self.workspace = private / "explicit"
        self.workspace.mkdir(mode=0o700)
        self.db = self.workspace / "assistant.sqlite"
        self.home = private / "home"
        self.home.mkdir(mode=0o700)
        self.decoy = private / "do-not-discover"
        self.decoy.mkdir(mode=0o700)
        self.audit = private / "audit.jsonl"
        for name in ("assistant.sqlite", "phone-cert.pem", "phone-key.pem", "enrollment.json", "camera.txt"):
            (self.decoy / name).write_bytes(b"synthetic resource; must not be opened")
        self.snapshot = {file.name: file.read_bytes() for file in self.decoy.iterdir()}
        # Only the minimal graphical/process environment is inherited. None
        # of these intentionally invalid hints contains an actual credential.
        allowed = ("PATH", "DISPLAY", "XAUTHORITY", "FONTCONFIG_FILE", "FONTCONFIG_PATH", "LANG",
                   "LC_ALL", "USER", "LOGNAME", "TMPDIR", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
        self.env = {key: os.environ[key] for key in allowed if key in os.environ}
        self.env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / "config"), PYTHONPATH=str(ROOT),
            DOTTTTT_DB=str(self.decoy / "assistant.sqlite"), DOTTTTT_WORKSPACE=str(self.decoy),
            DOTTTTT_MOBILE_HOST=f"https://127.0.0.1:{RELAY_HINT_PORT}", DOTTTTT_PRIVATE_NETWORK="1",
            DOTTTTT_RELAY_URL=f"https://127.0.0.1:{RELAY_HINT_PORT}", DOTTTTT_MOBILE_ENROLLMENT=str(self.decoy / "enrollment.json"),
            DOTTTTT_MOBILE_CERT=str(self.decoy / "phone-cert.pem"), DOTTTTT_MOBILE_KEY=str(self.decoy / "phone-key.pem"),
            DOTTTTT_CAMERA_DEVICE=str(self.decoy / "camera.txt"), DOTTTTT_CHAT_MODEL="synthetic-unused",
            DOTTTTT_CHAT_MODEL_PORT=str(MODEL_HINT_PORT), OLLAMA_HOST=f"http://127.0.0.1:{MODEL_HINT_PORT}",
            OPENAI_API_KEY="not-a-credential-synthetic-fixture", HTTPS_PROXY=f"http://127.0.0.1:{PROXY_HINT_PORT}")

    def cli(self, *args):
        return [sys.executable, "-B", str(ENTRY), *args]

    def test_source_parser_rejects_unix_model_flags_before_opening_workspace(self):
        for switch, arguments in (("--chat-model", ["--chat-model", "synthetic-unused", "--chat-model-port",
                                                    str(MODEL_HINT_PORT)]),
                                  ("--po", ["--po", "0"]),
                                  ("--private-network", ["--private-network"]),
                                  ("--mobile-host", ["--mobile-host", self.env["DOTTTTT_MOBILE_HOST"]])):
            with self.subTest(switch=switch):
                denied = subprocess.run(self.cli("--db", str(self.db), "--port", "0", *arguments),
                    cwd=self.workspace, env=self.env, capture_output=True, text=True, timeout=8)
                self.assertEqual(denied.returncode, 2)
                self.assertIn("参数无效", denied.stderr)
                self.assertNotIn("synthetic-unused", denied.stderr)
                self.assertEqual(list(self.workspace.iterdir()), [])
        self.assertEqual(self.snapshot, {file.name: file.read_bytes() for file in self.decoy.iterdir()})

    def test_source_delegates_only_explicit_db_and_normalized_port(self):
        import unix_frozen_entry
        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(unix_frozen_entry.unix_launcher, "main", return_value=0) as native:
            self.assertEqual(unix_frozen_entry.main(["--db", str(self.db), "--port", "00000"]), 0)
            native.assert_called_once_with(["--db", str(self.db), "--port", "0"])
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_real_source_launch_keeps_optional_phone_and_model_unavailable(self):
        if sys.platform == "linux":
            parent = os.environ.get("DOT_TEST_PARENT_NETNS")
            if (not parent or parent == os.readlink("/proc/self/ns/net") or not os.environ.get("DISPLAY")
                    or [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]] != ["lo"]):
                self.skipTest("requires independent loopback-only namespace and private X11")
        elif sys.platform != "darwin":
            self.skipTest("foreground packaged desktop is a Unix lane")

        p = subprocess.Popen([sys.executable, "-B", "-c", _AUDIT, str(ENTRY), str(self.decoy), str(self.audit),
                              "--db", str(self.db), "--port", "0"], cwd=self.workspace, env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        port = None
        try:
            prefix, deadline = bytearray(), monotonic() + 15
            system = "aqua" if sys.platform == "darwin" else "x11"
            ready = re.compile(rb"^Local Desktop: ready \(" + system.encode() + rb", Tk [^)]+\)$", re.MULTILINE)
            while not ready.search(prefix) and len(prefix) < 8192:
                wait = deadline - monotonic()
                if wait <= 0 or not select.select([p.stdout], [], [], wait)[0]:
                    break
                chunk = os.read(p.stdout.fileno(), 4096)
                if not chunk:
                    break
                prefix.extend(chunk)
            self.assertRegex(prefix, ready)
            listened = re.search(rb"^Local Assistant: http://127\.0\.0\.1:([0-9]+)/  \[offline\]$", prefix, re.MULTILINE)
            self.assertIsNotNone(listened, "expected an explicitly offline local assistant")
            port = int(listened.group(1))
            status, home = http(port, "GET", "/api/assistant")
            self.assertEqual(status, 200)
            self.assertFalse(home["model_enabled"])
            self.assertEqual(home["threads"], [])
            self.assertEqual(http(port, "GET", "/api/config")[1]["mode"], "offline")
            for route in ("/mobile/pair/", "/mobile/chat/", "/api/mobile/pair/claim", "/api/mobile/pair/redeem",
                          "/api/mobile/chat/bootstrap", "/api/mobile/chat/send", "/api/mobile/chat/reply",
                          "/api/mobile/attachments/bootstrap", "/api/mobile/attachments/upload",
                          "/api/mobile/attachments/result/read", "/api/desktop-outbound/approve"):
                requirements = (("GET", None), ("POST", {}))
                for method, envelope in requirements:
                    with self.subTest(route=route, method=method):
                        self.assertEqual(http(port, method, route, envelope)[0], 404)
            self.assertIsNone(p.poll())
            p.send_signal(signal.SIGINT)
            _, errors = p.communicate(timeout=9)
            self.assertEqual(p.returncode, 130)
            self.assertEqual(errors, b"")
        finally:
            if p.poll() is None:
                p.terminate()
                try:
                    p.communicate(timeout=7)
                except subprocess.TimeoutExpired:
                    p.kill()  # The exact isolated child only.
                    p.communicate(timeout=3)
            else:
                p.communicate(timeout=4)

        entries = [json.loads(line) for line in self.audit.read_text().splitlines()]
        self.assertEqual([value for kind, value in entries if kind == "socket.bind"], [["127.0.0.1", 0]])
        self.assertTrue(all(kind in ("socket.bind", "socket.connect") for kind, _ in entries))
        allowed_ports = {port}
        if sys.platform == "linux" and self.env["DISPLAY"].startswith("127.0.0.1:"):
            allowed_ports.add(6000 + int(self.env["DISPLAY"].split(":")[1].split(".")[0]))
        self.assertTrue(all(address[0] == "127.0.0.1" and address[1] in allowed_ports
                            for kind, address in entries if kind == "socket.connect"))
        self.assertEqual(self.snapshot, {file.name: file.read_bytes() for file in self.decoy.iterdir()})
        self.assertEqual(list(self.workspace.glob(".dot-mobile-*")), [])
        self.assertEqual(list(self.home.glob(".dot-mobile-*")), [])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'mobile_%'").fetchone()[0], 0)
