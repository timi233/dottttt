"""Positive official Feishu SDK contract, only in a sealed Linux test process.

Run via the separate workflow (or FEISHU_OFFLINE_CI.md). Never an app entry point.
"""
from contextlib import ExitStack
import ctypes
import errno
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import socket
import stat
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
OUTER_NET_NS = "SEALED_FEISHU_OUTSIDE_NET_NS"
LOCK_PATTERN = re.compile(r"([a-z0-9-]+)==([0-9.]+) --hash=sha256:[0-9a-f]{64}\Z")
NS_PATTERN = re.compile(r"net:\[[0-9]+\]\Z")
DENIED_SYSCALLS = ("socket", "connect", "bind", "listen", "accept", "accept4",
                   "io_uring_setup", "setns")
DENIED_AUDIT = frozenset({
    "socket.connect", "socket.bind", "socket.getaddrinfo", "socket.getnameinfo",
    "socket.gethostbyname", "socket.gethostbyname_ex", "socket.gethostbyaddr", "socket.sendto",
    "socket.sendmsg",
})


def _require_isolation():
    if (sys.platform != "linux" or platform.machine() != "x86_64"
            or platform.python_implementation() != "CPython"
            or sys.version_info[:3] != (3, 12, 16)):
        raise RuntimeError("Offline SDK gate requires Linux x86_64 / CPython 3.12.16")
    outside = os.environ.get(OUTER_NET_NS, "")
    inside = os.readlink("/proc/self/ns/net")
    if not NS_PATTERN.fullmatch(outside) or not NS_PATTERN.fullmatch(inside) or outside == inside:
        raise RuntimeError("Start the gate in a fresh kernel network namespace")
    interfaces = {line.split(":", 1)[0].strip()
                  for line in Path("/proc/net/dev").read_text().splitlines()[2:] if ":" in line}
    routes = [line.split() for line in Path("/proc/net/route").read_text().splitlines() if line.strip()]
    if routes and routes[0][0] == "Iface":
        routes = routes[1:]
    if interfaces != {"lo"} or routes:
        raise RuntimeError("The offline namespace has an unexpected interface or IPv4 route")
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
                  if ":" in line)
    if (os.geteuid() == 0 or status.get("NoNewPrivs", "").strip() != "1"
            or any(int(status[key], 16) for key in ("CapEff", "CapPrm"))):
        raise RuntimeError("Run as an unprivileged user with no-new-privs")
    if any(name.startswith(("DOT_", "FEISHU_", "LARK_", "GITHUB_", "ACTIONS_")) or
           name.endswith(("_TOKEN", "_SECRET", "_API_KEY")) for name in os.environ):
        raise RuntimeError("Use an empty environment with only the documented local settings")
    # The firewall below prevents new network sockets, so ensure none were
    # already open and inherited by this process.
    for path in Path("/proc/self/fd").iterdir():
        try:
            info = os.fstat(int(path.name))
        except OSError as exc:
            if exc.errno == errno.EBADF:  # proc listing's own closed descriptor
                continue
            raise
        if stat.S_ISSOCK(info.st_mode):
            raise RuntimeError("An unexpected socket was inherited")


def _deny_network_syscalls():
    # Use the OS-provided libseccomp2; no libraries are downloaded at runtime.
    # Anonymous Unix socketpair remains available for asyncio's self-pipe.
    sec = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    sec.seccomp_init.argtypes = (ctypes.c_uint32,)
    sec.seccomp_init.restype = ctypes.c_void_p
    sec.seccomp_syscall_resolve_name.argtypes = (ctypes.c_char_p,)
    sec.seccomp_syscall_resolve_name.restype = ctypes.c_int
    sec.seccomp_rule_add.argtypes = (ctypes.c_void_p, ctypes.c_uint32,
                                    ctypes.c_int, ctypes.c_uint)
    sec.seccomp_rule_add.restype = ctypes.c_int
    sec.seccomp_load.argtypes = (ctypes.c_void_p,)
    sec.seccomp_load.restype = ctypes.c_int
    sec.seccomp_release.argtypes = (ctypes.c_void_p,)
    sec.seccomp_release.restype = None

    allow, deny = 0x7fff0000, 0x00050000 | errno.EPERM
    ctx = sec.seccomp_init(allow)
    if not ctx:
        raise RuntimeError("Cannot initialize the offline syscall policy")
    try:
        for name in DENIED_SYSCALLS:
            number = sec.seccomp_syscall_resolve_name(name.encode("ascii"))
            if number < 0 or sec.seccomp_rule_add(ctx, deny, number, 0) != 0:
                raise RuntimeError(f"Cannot block the {name} syscall")
        if sec.seccomp_load(ctx) != 0:
            raise RuntimeError("Could not activate the offline syscall policy")
    finally:
        sec.seccomp_release(ctx)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM):
            pass
    except PermissionError as exc:
        if exc.errno == errno.EPERM:
            return
        raise
    raise RuntimeError("Kernel socket deny policy did not take effect")


def _assert_locked_dependencies():
    pins = {}
    for raw in (REPO / "requirements-feishu-ci.txt").read_text(encoding="ascii").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = LOCK_PATTERN.fullmatch(line)
        if not match or match[1] in pins:
            raise RuntimeError("Unexpected wheel lock format")
        pins[match[1]] = match[2]
    if not {"lark-oapi", "httpx"} <= pins.keys():
        raise RuntimeError("The contract requires the official SDK and HTTPX")
    for dist, expected in sorted(pins.items()):
        actual = metadata.version(dist)
        if expected != actual:
            raise RuntimeError(f"Wrong installed version for {dist}")
        print(f"pinned {dist}=={actual}")


class OfficialSdkToInbox(unittest.TestCase):
    def test_real_sdk_typed_dispatch_to_persistent_synthetic_inbox(self):
        import lark_oapi as lark
        from feishu_intake import FeishuIntake
        from feishu_live import _receiver, read_settings
        from test_feishu_live import ENV, envelope

        settings = read_settings(ENV)
        wake = Event()
        fetched = []

        def download(resource, limit):
            self.assertEqual(limit, 256 * 1024)
            fetched.append(resource.message_id)
            return f"verified synthetic body for {resource.message_id}".encode("ascii")

        with TemporaryDirectory() as work, ExitStack() as stack:
            path = Path(work) / "fixture.sqlite3"
            start = stack.enter_context(patch.object(
                lark.ws.Client, "start", side_effect=AssertionError("no live SDK startup")))
            bootstrap = stack.enter_context(patch.object(
                lark.ws.Client, "_get_conn_url", side_effect=AssertionError("no SDK bootstrap")))
            with FeishuIntake(path, settings.route, download) as inbox:
                sdk = _receiver(lark, settings, inbox, wake)
                # This private SDK method is deliberately version-fenced. It
                # exercises actual typed event dispatch without authenticating
                # a real WebSocket or treating synthetic bytes as live events.
                dispatch = sdk._event_handler._do_without_validation
                event = lambda record: dispatch(json.dumps(record).encode("utf-8"))
                event(envelope("start"))
                event(envelope("not_owner", kind="file", owner="ou_not_owner"))
                event(envelope("not_p2p", kind="file", chat_type="group"))
                for key in ("one", "two", "two", "three"):
                    event(envelope(key, kind="file"))
                self.assertTrue(wake.is_set())
                self.assertEqual(fetched, [], "SDK callback must only stage, never download")
                self.assertEqual(inbox.queued_jobs(), [])
                inbox.drain()
                self.assertEqual(fetched, ["om_one", "om_two", "om_three"])
            with FeishuIntake(path, settings.route, download) as restarted:
                job, = restarted.queued_jobs()
                self.assertEqual(job["instruction"], "Summarize the reports")
                for member in job["files"]:
                    expected = f"verified synthetic body for {member['event_id']}".encode("ascii")
                    self.assertEqual(restarted.inbox.read_bytes(
                        job["scope"], job["batch_id"], member["event_id"]), expected)
                self.assertEqual(len(job["files"]), 3)
                self.assertEqual(restarted.drain(), [])
            start.assert_not_called()
            bootstrap.assert_not_called()


def main():
    _require_isolation()
    _deny_network_syscalls()
    attempts, blocked_probes = [], []

    def audit(event, args):
        if event == "socket.__new__" and args[1] == socket.AF_INET6 and not blocked_probes:
            # urllib3 2.8.0 checks for IPv6 once at import time. Recognize
            # exactly this callsite, but keep the kernel socket prohibition:
            # the feature probe receives EPERM before it could even bind.
            caller = sys._getframe(1)
            if caller.f_globals.get("__name__") == "socket":
                caller = caller.f_back
            if (caller is not None and caller.f_code.co_name == "_has_ipv6" and
                    caller.f_globals.get("__name__") == "urllib3.util.connection"):
                blocked_probes.append("urllib3 IPv6 capability probe")
                return
        if event in DENIED_AUDIT or (
                event == "socket.__new__" and args[1] != socket.AF_UNIX):
            attempts.append(event)
            raise PermissionError("Offline SDK gate blocked network activity")

    sys.addaudithook(audit)
    # Verify the audit hook just once. Even a library which catches the
    # PermissionError cannot erase later recorded attempts.
    try:
        sys.audit("socket.connect")
    except PermissionError:
        if attempts != ["socket.connect"]:
            raise RuntimeError("Offline Python audit guard failed its self-check") from None
        attempts.clear()
    else:
        raise RuntimeError("Offline Python audit guard not active")

    _assert_locked_dependencies()
    sys.path.insert(0, str(REPO))
    cases = unittest.defaultTestLoader.loadTestsFromNames(("test_feishu_live", "test_feishu_intake"))
    cases.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(OfficialSdkToInbox))
    installed_test = "test_feishu_live.TestOfficialSdkContract.test_optional_real_sdk_event_model_and_registration_offline"
    ids = [test.id() for suite in cases for test in _flatten(suite)]
    if installed_test not in ids or len(ids) < 2:
        raise RuntimeError("The positive official SDK test was not collected")
    result = unittest.TextTestRunner(verbosity=2).run(cases)
    if attempts:
        raise RuntimeError(f"Tests attempted blocked network activity: {', '.join(sorted(set(attempts)))}")
    if not result.wasSuccessful() or result.skipped or result.expectedFailures:
        raise RuntimeError("Offline Feishu CI requires real tests to pass with no skips")
    print(f"PASS: {result.testsRun} Feishu tests, real SDK, zero skips, zero network attempts; "
          f"{len(blocked_probes)} local IPv6 capability probe(s) denied by the kernel")


def _flatten(item):
    if isinstance(item, unittest.TestSuite):
        for entry in item:
            yield from _flatten(entry)
    else:
        yield item


if __name__ == "__main__":
    main()
