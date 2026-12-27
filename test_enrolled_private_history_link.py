"""Conditional real virtual-link QA, not a network setup tool.

The fixture never creates/moves an interface, opens a host socket, discovers
a LAN, or runs unless a disposable private topology was explicitly prepared.
The positive test is unverified in executors lacking veth/netns facilities.
"""
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import struct
from subprocess import PIPE, Popen, run
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import OFFLINE
from evidence.mobile.run_enrolled_pairing_provisional_wire import (HANDSET_HOST, fixture_certs, tls_client, tls_server)
from evidence.mobile.test_outbound_transport_acceptance import _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate, open_desktop_verifier
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import open_enrolled_pairing
from mobile_enrolled_pairing_listener import _PairingRelease, open_enrolled_pairing_listener
from mobile_enrolled_phone_identity import (EnrolledPhonePin, approve_enrolled_phone_listener, bind_enrolled_phone_sni,
    enroll_phone_certificate, open_enrolled_phone_verifier)
from mobile_readonly_protocol import TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore
from test_enrolled_direct_history_acceptance import Reader, _CLIENT
from test_proposal_http import request
from test_task_alerts import running_httpd

DESK, PHONE = "dot-e2e-d", "dot-e2e-p"
DESK_IP, PHONE_IP, NETWORK = "192.168.231.1", "192.168.231.2", "192.168.231.0/30"
_HISTORY_READ = "/api/mobile/enrolled/history/read"
_NS_GET_USERNS = 0xB701


class FixtureBlocked(Exception):
    """The independent synthetic network topology is not proven."""


def require(ok, message):
    if not ok:
        raise FixtureBlocked(message)


def identity(fd):
    stat = os.fstat(fd)
    return stat.st_dev, stat.st_ino


def namespace_owner(fd):
    # Linux nsfs API obtains the owning user namespace without entering it.
    from fcntl import ioctl
    try:
        owner = ioctl(fd, _NS_GET_USERNS)
        try:
            return identity(owner)
        finally:
            os.close(owner)
    except OSError:
        raise FixtureBlocked("cannot prove network namespace user ownership") from None


def check_inventory(link, address, v4, v6, *, name, local):
    """Strict fixture boundary, not a general-purpose network validator."""
    require(type(link) is list and len(link) == 2 and
            {row.get("ifname") for row in link} == {"lo", name}, "unexpected interface")
    row, = [item for item in link if item.get("ifname") == name]
    require(row.get("linkinfo", {}).get("info_kind") == "veth" and
            {"UP", "LOWER_UP"}.issubset(row.get("flags", ())) and
            type(row.get("ifindex")) is int and row["ifindex"] > 0 and
            type(row.get("link_index")) is int and row["link_index"] > 0, "not a live reciprocal veth")
    require(type(address) is list and len(address) == 1 and address[0].get("ifname") == name,
            "unexpected address inventory")
    items = address[0].get("addr_info")
    require(type(items) is list and len(items) == 1 and items[0].get("family") == "inet"
            and items[0].get("local") == local and items[0].get("prefixlen") == 30,
            "not the fixed private IPv4 subnet")
    network_targets = {NETWORK, "192.168.231.0", local, "192.168.231.3"}
    lo_targets = {"127.0.0.0/8", "127.0.0.1", "127.255.255.255"}
    require(type(v4) is list and any(r.get("dst") == NETWORK and r.get("dev") == name
            and r.get("scope") == "link" and r.get("table", "main") == "main" for r in v4),
            "missing exact local connected route")
    for route in v4:
        require("gateway" not in route and "nexthops" not in route and route.get("table", "main") in ("main", "local")
                and ((route.get("dev") == name and route.get("dst") in network_targets)
                     or (route.get("dev") == "lo" and route.get("dst") in lo_targets)),
                "unexpected IPv4 route (possibly external)")
    require(type(v6) is list and all(r.get("dev") == "lo" and r.get("dst") in ("::1", "::1/128", "ff00::/8")
                                    and "gateway" not in r and "nexthops" not in r for r in v6),
            "unexpected IPv6 route")
    return row["ifindex"], row["link_index"], row["link_netnsid"]


class LinkLab:
    """Inspect only externally prepared, disposable namespace interfaces."""

    def __init__(self, stack, phone_pid, *, outer_network, outer_user):
        require(sys.platform == "linux" and hasattr(socket, "SO_BINDTODEVICE"), "Linux device pin required")
        require(type(outer_network) is str and type(outer_user) is str and
                outer_network.startswith("net:[") and outer_network.endswith("]") and
                outer_user.startswith("user:[") and outer_user.endswith("]"), "outer namespace IDs required")
        require(type(phone_pid) is int and phone_pid > 1, "separate handset namespace holder required")
        require(os.readlink("/proc/self/ns/net") != outer_network and
                os.readlink("/proc/self/ns/user") != outer_user, "refusing outer/host namespaces")
        # Reject the initial/multi-user namespace independently of the
        # supplied outer IDs; this fixture is designed for single-user -Ur.
        for mapping in ("/proc/self/uid_map", "/proc/self/gid_map"):
            values = Path(mapping).read_text(encoding="ascii").split()
            require(len(values) == 3 and values[0] == "0" and values[2] == "1",
                    "disposable single-user namespace required")
        current_user = os.open("/proc/self/ns/user", os.O_RDONLY | os.O_CLOEXEC)
        stack.callback(os.close, current_user)
        current_net = os.open("/proc/self/ns/net", os.O_RDONLY | os.O_CLOEXEC)
        stack.callback(os.close, current_net)
        phone_net = os.open(f"/proc/{phone_pid}/ns/net", os.O_RDONLY | os.O_CLOEXEC)
        stack.callback(os.close, phone_net)
        self.phone_fd = phone_net
        self.phone_ns = os.readlink(f"/proc/self/fd/{phone_net}")
        require(self.phone_ns != outer_network and identity(phone_net) != identity(current_net),
                "refusing same or outer phone namespace")
        owner = identity(current_user)
        require(namespace_owner(current_net) == namespace_owner(phone_net) == owner,
                "both synthetic networks must be owned by this disposable user namespace")
        self.parent_net = os.readlink("/proc/self/ns/net")
        self.ip = shutil.which("ip")
        self.nsenter = shutil.which("nsenter")
        require(self.ip and self.nsenter, "iproute2/nsenter required; no fallback")
        self.desk_index = self.review()

    def prefix(self, remote):
        return ([self.nsenter, "--no-fork", f"--net=/proc/self/fd/{self.phone_fd}", "--"] if remote else [])

    def ip_json(self, remote, *args):
        command = [*self.prefix(remote), self.ip, "-j", *args]
        res = run(command, pass_fds=(self.phone_fd,) if remote else (), capture_output=True, timeout=3, check=False)
        require(res.returncode == 0 and len(res.stdout) < 65536, "cannot inspect disposable link (netlink unavailable)")
        try:
            return json.loads(res.stdout)
        except (UnicodeError, ValueError):
            raise FixtureBlocked("invalid kernel inventory") from None

    def peer_namespace_id(self):
        # Read an existing kernel NSID for the pinned phone namespace FD.
        # Reciprocal ifindices alone can collide across unrelated namespaces.
        # This is RTM_GETNSID + NETNSA_FD, never RTM_NEWNSID or a mutation.
        try:
            with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as netlink:
                netlink.settimeout(1)
                netlink.bind((0, 0))
                body = struct.pack("=BxxxHHi", socket.AF_UNSPEC, 8, 3, self.phone_fd)
                query = struct.pack("=IHHII", 16 + len(body), 90, 1, 1, 0) + body
                netlink.sendto(query, (0, 0))
                reply, sender = netlink.recvfrom(4096)
            require(sender == (0, 0) and len(reply) >= 20, "unexpected NSID reply")
            size, kind, flags, seq, _pid = struct.unpack_from("=IHHII", reply)
            require(size == len(reply) and kind == 88 and not flags & 2 and seq == 1,
                    "kernel did not verify an existing peer NSID")
            cursor = 20  # nlmsghdr + aligned rtgenmsg
            result = []
            while cursor < size:
                require(cursor + 4 <= size, "invalid NSID attributes")
                length, field = struct.unpack_from("=HH", reply, cursor)
                require(4 <= length <= size - cursor, "invalid NSID attribute length")
                if field == 1:  # NETNSA_NSID
                    require(length == 8, "invalid NSID value")
                    result.append(struct.unpack_from("=i", reply, cursor + 4)[0])
                cursor += (length + 3) & ~3
            require(cursor == size and len(result) == 1 and result[0] >= 0, "unmapped peer NSID")
            return result[0]
        except (OSError, struct.error, AttributeError):
            raise FixtureBlocked("cannot verify exact pinned peer namespace via netlink") from None

    def review(self):
        require(os.readlink("/proc/self/ns/net") == self.parent_net and
                os.readlink(f"/proc/self/fd/{self.phone_fd}") == self.phone_ns,
                "namespace identity changed")
        result = []
        for remote, name, address in ((False, DESK, DESK_IP), (True, PHONE, PHONE_IP)):
            result.append(check_inventory(self.ip_json(remote, "-d", "link", "show"),
                 self.ip_json(remote, "addr", "show", "dev", name),
                 self.ip_json(remote, "-4", "route", "show", "table", "all"),
                 self.ip_json(remote, "-6", "route", "show", "table", "all"), name=name, local=address))
        require(result[0][:2] == (result[1][1], result[1][0]), "veth peer indices do not match")
        require(result[0][2] == self.peer_namespace_id(), "desktop veth points to another namespace")
        return result[0][0]

    def drop_link(self):
        # The only mutation is the deliberate final test fault, after the
        # actual isolated pair and peer identities were re-verified.
        require(self.review() == self.desk_index, "reviewed synthetic link changed")
        finished = run([self.ip, "link", "set", "dev", DESK, "down"], capture_output=True, timeout=2, check=False)
        require(finished.returncode == 0, "could not induce isolated link-down fault")


class LinkedReader(Reader):
    def __init__(self, lab, home, port, server_pin):
        # Reuse the reviewed independent fixture client, changing only its
        # fixed destination and additionally checking the handset namespace.
        literal = 'socket.create_connection(("127.0.0.1", port), timeout=3)'
        assert _CLIENT.count(literal) == 1
        client = _CLIENT.replace(literal, f'socket.create_connection(("{DESK_IP}", port), timeout=3, '
                                         f'source_address=("{PHONE_IP}", 0))')
        # A changed veth can leave the accepted connection with no further
        # bytes until its bounded timeout. It is still no disclosure.
        client = client.replace("except (ssl.SSLEOFError, ConnectionResetError):",
                                "except (ssl.SSLEOFError, ConnectionResetError, TimeoutError):")
        client = (f'import os\nassert os.readlink("/proc/self/ns/net") == {lab.phone_ns!r}\n' + client)
        self.proc = Popen([*lab.prefix(True), sys.executable, "-IS", "-B", "-u", "-c", client,
                           HANDSET_HOST, str(port), server_pin, str(home / "server.pem"),
                           str(home / "phone-client.pem"), str(home / "phone-client.key")],
                          cwd=home, stdin=PIPE, stdout=PIPE, stderr=PIPE, pass_fds=(lab.phone_fd,))
        try:
            self.pid = self.receive()["pid"]
            if self.pid != self.proc.pid or self.pid == os.getpid():
                raise AssertionError("independent phone did not enter its own namespace")
        except BaseException:
            self.close()
            raise


def setup_listener(stack, root, assets, lab):
    # Import the new product seam only after isolation validation.
    from mobile_enrolled_phone_loopback import EnrolledPrivateEndpoint

    phone_home, desktop_registry, phone_registry = (root / s for s in ("reader", "desktop", "handset"))
    for directory in (phone_home, desktop_registry, phone_registry):
        directory.mkdir(mode=0o700)
    listener = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, DESK.encode("ascii") + b"\0")
    listener.bind((DESK_IP, 0))
    listener.listen(4)
    port = listener.getsockname()[1]
    origin = f"https://{HANDSET_HOST}:{port}"
    endpoint = TrustedMobileEndpoint(origin)
    desktop_pin = DesktopCertificatePin("private-veth-fixture", "desktop", "workspace",
                                            sha256(_der(assets / "desktop.pem")).hexdigest())
    phone_pin = EnrolledPhonePin(desktop_pin.deployment, desktop_pin.desktop, desktop_pin.workspace,
                uuid4().hex, origin, sha256(_der(assets / "phone-client.pem")).hexdigest(),
                sha256(_der(assets / "phone-root.pem")).hexdigest())
    server_pin = sha256(_der(assets / "phone-server.pem")).hexdigest()
    issuer_pin = sha256(_der(assets / "server.pem")).hexdigest()
    phone_tls, desktop_tls = tls_server(assets, "phone-server", "phone-root"), tls_server(assets, "primary", "client")
    assert bind_enrolled_phone_sni(enabled=True, confirmed=True, expected=phone_pin, tls_context=phone_tls)
    profile = approve_enrolled_phone_listener(enabled=True, confirmed=True, expected=phone_pin,
             tls_context=phone_tls, desktop_issuer_sha256=sha256(_der(assets / "client.pem")).hexdigest())
    assert profile is not None
    assert enroll_phone_certificate(enabled=True, confirmed=True, expected=phone_pin, directory=phone_registry)
    assert enroll_desktop_certificate(enabled=True, confirmed=True, expected=desktop_pin, directory=desktop_registry)
    phone = open_enrolled_phone_verifier(enabled=True, directory=phone_registry, listener=profile)
    desktop = open_desktop_verifier(enabled=True, directory=desktop_registry, expected=desktop_pin,
                                    tls_context=desktop_tls)
    assert phone is not None and desktop is not None
    pairing = open_enrolled_pairing(enabled=True, confirmed=True, endpoint=endpoint,
              phone_verifier=phone, phone_listener=profile, desktop_verifier=desktop,
              sessions=MobileSessionStore(root / "pair.sqlite", desktop_pin.workspace))
    assert pairing is not None
    stack.callback(pairing.close)
    handle = open_enrolled_pairing_listener(enabled=True, confirmed=True, listener=listener,
        pairing=pairing, fixed_port=port, trusted_name_binding=(HANDSET_HOST, (DESK_IP,)),
        probe_tls=tls_client(assets, "different"), expected_server_leaf_sha256=server_pin,
        expected_server_issuer_sha256=issuer_pin, history_confirmed=True,
        private_endpoint=EnrolledPrivateEndpoint(DESK, lab.desk_index, DESK_IP + "/30", PHONE_IP),
        private_confirmed=True)
    assert handle is not None
    stack.callback(handle.close)
    for name in ("server.pem", "phone-client.pem", "phone-client.key"):
        shutil.copyfile(assets / name, phone_home / name)
        (phone_home / name).chmod(0o600)
    reader = LinkedReader(lab, phone_home, port, server_pin)
    stack.callback(reader.close)
    return handle, pairing, reader


@unittest.skipUnless(sys.platform == "linux", "Linux namespace identity prerequisite")
class PrivateLinkIsolationPrerequisite(unittest.TestCase):
    def test_same_network_namespace_cannot_be_a_separate_phone(self):
        # Actual local namespace identity, no network creation or netlink.
        outer_network = os.environ.get("DOT_TEST_PARENT_NETNS", os.readlink("/proc/self/ns/net"))
        outer_user = os.environ.get("DOT_TEST_PARENT_USERNS", os.readlink("/proc/self/ns/user"))
        nested = (os.readlink("/proc/self/ns/net") != outer_network and
                  os.readlink("/proc/self/ns/user") != outer_user)
        expected = "same or outer phone namespace" if nested else "outer/host namespaces"
        with ExitStack() as stack, self.assertRaisesRegex(FixtureBlocked, expected):
            LinkLab(stack, os.getpid(), outer_network=outer_network, outer_user=outer_user)

    def test_inventory_gate_refuses_external_routes_and_non_veth(self):
        link = [{"ifname": "lo"}, {"ifname": DESK, "ifindex": 7, "link_index": 8, "link_netnsid": 0,
                "flags": ["UP", "LOWER_UP"], "linkinfo": {"info_kind": "veth"}}]
        addr = [{"ifname": DESK, "addr_info": [{"family": "inet", "local": DESK_IP, "prefixlen": 30}]}]
        route = [{"dev": DESK, "dst": NETWORK, "scope": "link"}]
        self.assertEqual(check_inventory(link, addr, route, [], name=DESK, local=DESK_IP), (7, 8, 0))
        for changed in (route + [{"dst": "default", "dev": DESK, "gateway": PHONE_IP}],
                        route + [{"dst": "10.0.0.0/8", "dev": DESK}],
                        [{"dev": "lo", "dst": NETWORK, "scope": "link"}]):
            with self.subTest(changed=changed), self.assertRaises(FixtureBlocked):
                check_inventory(link, addr, changed, [], name=DESK, local=DESK_IP)
        with self.assertRaises(FixtureBlocked):
            check_inventory(link, addr, route, [{"dev": DESK, "dst": "::/0"}], name=DESK, local=DESK_IP)
        with self.assertRaises(FixtureBlocked):
            check_inventory([link[0], link[1] | {"linkinfo": {"info_kind": "dummy"}}], addr,
                            route, [], name=DESK, local=DESK_IP)


@unittest.skipUnless(sys.platform == "linux" and os.environ.get("DOT_TEST_PRIVATE_LINK") == "1",
                     "requires explicitly preconfigured disposable two-namespace veth fixture")
class EnrolledPrivateLinkEndToEnd(unittest.TestCase):
    def test_exact_private_phone_read_and_fail_closed_on_link_drift(self):
        stack = self.enterContext(ExitStack())
        lab = LinkLab(stack, int(os.environ["DOT_TEST_PRIVATE_PHONE_PID"]),
            outer_network=os.environ["DOT_TEST_PARENT_NETNS"], outer_user=os.environ["DOT_TEST_PARENT_USERNS"])
        root = Path(stack.enter_context(TemporaryDirectory(prefix="private-history-virtual-"))).resolve()
        assets = root / "assets"
        assets.mkdir(mode=0o700)
        fixture_certs(assets)
        db = root / "app.sqlite"
        db.touch(mode=0o600)
        probe = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        probe.bind(("127.0.0.1", 0))
        probe.listen(1)
        probe.setblocking(False)
        desktop = stack.enter_context(running_httpd(db,
                                  model_url=f"http://127.0.0.1:{probe.getsockname()[1]}/v1/chat/completions"))
        path = "/api/assistant/threads"
        def local(route, body=None):
            status, payload = request(desktop.server_port, route, body)
            self.assertEqual(status, 200)
            return payload
        chosen, other = [local(path, {"title": "同名合成会话"})["id"] for _ in range(2)]
        texts = ("北门。", "九点。", "合成核对文字。")
        for tid, text in ((other, "另一个会话原文"), *[(chosen, t) for t in ("窗外旧消息", *texts)]):
            self.assertEqual(local(f"{path}/{tid}/turns", {"id": str(uuid4()), "text": text})["turn"]["state"], "complete")
        handle, pairing, reader = setup_listener(stack, root, assets, lab)
        reviewed = handle.private_endpoint_review()
        self.assertIsNotNone(reviewed)
        self.assertEqual((reviewed.interface_name, reviewed.interface_index, reviewed.interface_cidr,
                          reviewed.peer_ipv4, reviewed.origin),
                         (DESK, lab.desk_index, DESK_IP + "/30", PHONE_IP,
                          f"https://{HANDSET_HOST}:{reviewed.port}"))
        self.assertEqual(reviewed.server_leaf_sha256, sha256(_der(assets / "phone-server.pem")).hexdigest())
        self.assertEqual(reviewed.phone_leaf_sha256, sha256(_der(assets / "phone-client.pem")).hexdigest())
        call = reader.command
        status, claim = call("claim", invite=pairing.new_invitation(confirmed=True).secret)
        self.assertEqual(status, 200)
        shown = pairing.pending_comparison()
        self.assertEqual(shown.code, claim["code"])
        self.assertTrue(pairing.approve(shown, shown.code, confirmed=True))
        self.assertEqual(call("redeem")[0], 200)
        self.assertEqual(call("confirm"), (200, {"state": "paired", "attempt": claim["attempt"]}))
        owner = stack.enterContext(open_enrolled_conversation_owner(enabled=True, confirmed=True, listener=handle,
                                            assistant=desktop.assistant.store, workbench=desktop.workbench))
        self.assertIsNotNone(owner)
        scope = owner.grant(owner.review(owner.phone(), chosen), confirmed=True)
        self.assertIsNotNone(scope)
        self.assertEqual(call("metadata"), (200, {"state": "scope_ready", "thread_id": chosen, "expires_at": scope.expires}))
        self.assertEqual(call("history_boot"), (None, None))
        self.assertEqual(call("send_status"), (None, None))
        def grant_read(expected):
            rows = [row for text in expected for row in ({"role": "user", "text": text},
                                                    {"role": "assistant", "text": OFFLINE})]
            shown = owner.history_review(scope)
            self.assertEqual([{"role": row.role, "text": row.text} for row in shown.messages], rows)
            grant = owner.grant_history(shown, confirmed=True)
            self.assertIsNotNone(grant)
            status, boot = call("history_boot")
            self.assertEqual(status, 200)
            self.assertEqual(boot["thread_id"], chosen)
            self.assertEqual(boot["expires_at"], grant.expires)
            del boot["history_proof"]
            disclosure = (200, boot | {"messages": rows})
            self.assertEqual(call("read"), disclosure)
            return grant, disclosure
        grant, approved_snapshot = grant_read(texts)
        self.assertEqual(call("send_status"), (None, None))
        later = "桌面另写：改到南门。"
        self.assertEqual(local(f"{path}/{chosen}/turns", {"id": str(uuid4()), "text": later})["turn"]["state"], "complete")
        self.assertEqual(call("read"), approved_snapshot)
        self.assertTrue(owner.revoke_history(grant, confirmed=True))
        self.assertEqual(call("read"), (None, None))
        replacement, _ = grant_read((*texts[1:], later))
        self.assertEqual(call("read_retired"), (None, None))

        # Real accepted request in the independent phone namespace. Park at
        # the original egress check, induce only verified fixture link-down,
        # and demand that the original product guard refuses before any send.
        reached, release = Event(), Event()
        outcomes = []
        original = _PairingRelease.write_once
        def park(boundary, reply, witness, **kwargs):
            if boundary.owner is not handle or boundary.target != _HISTORY_READ:
                return original(boundary, reply, witness, **kwargs)
            reached.set()
            if not release.wait(1.5):
                raise AssertionError("fixture link mutation did not finish")
            decision = original(boundary, reply, witness, **kwargs)
            outcomes.append((decision, boundary.attempted))
            return decision
        with patch.object(_PairingRelease, "write_once", park), ThreadPoolExecutor(1) as pool:
            future = pool.submit(call, "read")
            try:
                self.assertTrue(reached.wait(2), "real peer request did not reach final disclosure gate")
                lab.drop_link()
            finally:
                release.set()
            self.assertEqual(future.result(timeout=8), (None, None))
        self.assertEqual(outcomes, [(False, False)])
        self.assertIsNone(handle.private_endpoint_review())
        self.assertFalse(owner.history_current(replacement))
        self.assertIsNone(pairing._text_channel)
        self.assertEqual(len(local(f"{path}/{chosen}")["messages"]), 10)
        self.assertEqual(len(local(f"{path}/{other}")["messages"]), 2)
        with self.assertRaises(BlockingIOError):
            probe.accept()


if __name__ == "__main__":
    unittest.main()
