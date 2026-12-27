"""Independent programmatic handset process -> pinned direct mTLS -> same desktop DB.

The fixed handset code is local and never loaded from the TLS endpoint. Only
synthetic fixtures in a sealed Linux loopback namespace; no coordinator, real
device, model, browser, public interface, installation or account.
"""
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import select
import shutil
import socket
import ssl
from subprocess import Popen, PIPE
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from assistant_store import OFFLINE
from evidence.mobile.run_enrolled_pairing_provisional_wire import HANDSET_HOST, fixture_certs, tls_client, tls_server
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.test_outbound_transport_acceptance import _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate, open_desktop_verifier
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import open_enrolled_pairing
from mobile_enrolled_pairing_listener import open_enrolled_pairing_listener
from mobile_enrolled_phone_identity import (EnrolledPhonePin, approve_enrolled_phone_listener, bind_enrolled_phone_sni,
    enroll_phone_certificate, open_enrolled_phone_verifier)
from mobile_readonly_protocol import TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore
from test_proposal_http import request
from test_task_alerts import running_httpd


# No product-code imports, DB path, desktop private key, downloaded page or
# server-supplied executable in this process. The handset cookie, claim,
# proof and original attempt are retained internally, not copied out to a
# desktop control or browser.
_CLIENT = r"""
import hashlib, json, os, re, socket, ssl, sys

host, port, leaf_digest, ca, cert, key = sys.argv[1:]
port = int(port)
origin = f"https://{host}:{port}"
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
tls.minimum_version = ssl.TLSVersion.TLSv1_3
tls.hostname_checks_common_name = False
tls.load_verify_locations(cafile=ca)
tls.load_cert_chain(cert, key)
cookie = claim = attempt = proof = retired_proof = None

def post(route, doc, header=None):
    raw = json.dumps(doc, separators=(",", ":")).encode("ascii")
    fields = {"Host": f"{host}:{port}", "Origin": origin, "Sec-Fetch-Mode": "same-origin",
              "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "empty",
              "Content-Type": "application/json", "Content-Length": str(len(raw)), "Connection": "close"}
    if cookie:
        fields["Cookie"] = cookie
    if header:
        fields[header[0]] = header[1]
    packet = ("POST " + route + " HTTP/1.1\r\n" +
              "".join(f"{k}: {v}\r\n" for k, v in fields.items()) + "\r\n").encode("ascii") + raw
    with socket.create_connection(("127.0.0.1", port), timeout=3) as transport:
        with tls.wrap_socket(transport, server_hostname=host) as conn:
            assert conn.version() == "TLSv1.3" and not conn.session_reused
            assert hashlib.sha256(conn.getpeercert(binary_form=True)).hexdigest() == leaf_digest
            conn.sendall(packet)
            wire = bytearray()
            while len(wire) < 32768:
                try:
                    part = conn.recv(2048)
                except (ssl.SSLEOFError, ConnectionResetError):
                    break
                if not part:
                    break
                wire.extend(part)
            assert len(wire) < 32768
    if not wire:
        return None, None, {}
    head, marker, body = bytes(wire).partition(b"\r\n\r\n")
    assert marker
    status, *lines = head.split(b"\r\n")
    headers = {}
    for line in lines:
        name, delim, value = line.partition(b":")
        assert delim and name.lower() not in headers
        headers[name.lower()] = value.strip()
    assert int(headers[b"content-length"]) == len(body)
    assert headers[b"cache-control"] == b"no-store"
    return int(status.split()[1]), json.loads(body), headers

print(json.dumps({"pid": os.getpid()}), flush=True)
for line in sys.stdin:
    command = json.loads(line)
    action = command["action"]
    if action == "claim":
        status, doc, headers = post("/api/mobile/pair/claim", {"invite": command["invite"]})
        if status == 200:
            claim, attempt = doc.pop("claim"), doc["attempt"]
    elif action == "redeem":
        status, doc, headers = post("/api/mobile/pair/redeem", {"claim": claim})
        if status == 200:
            assert doc["attempt"] == attempt and doc["state"] == "provisional"
            raw = headers[b"set-cookie"]
            cookie = raw.split(b";", 1)[0].decode("ascii")
            assert b"Secure" in raw and b"HttpOnly" in raw and b"SameSite=Strict" in raw
            claim = None
    elif action == "confirm":
        status, doc, headers = post("/api/mobile/pair/confirm", {"attempt": attempt})
    elif action == "metadata":
        status, doc, headers = post("/api/mobile/enrolled/chat/bootstrap", {},
            ("x-dot-mobile-enrolled-bootstrap", "v1"))
    elif action == "send_status":
        status, doc, headers = post("/api/mobile/enrolled/chat/reply", {},
            ("x-dot-mobile-enrolled-text", "v1"))
    elif action == "history_boot":
        status, doc, headers = post("/api/mobile/enrolled/history/bootstrap", {},
            ("x-dot-enrolled-history-bootstrap", "v1"))
        if status == 200:
            assert set(doc) == {"thread_id", "history_scope", "history_proof", "expires_at"}
            assert re.fullmatch("[a-f0-9]{64}", doc["history_scope"])
            assert re.fullmatch("[a-f0-9]{64}", doc["history_proof"])
            retired_proof, proof = proof, doc["history_proof"]
            doc["history_proof"] = "<retained only in handset>"
    elif action in ("read", "read_retired"):
        chosen = proof if action == "read" else retired_proof
        assert chosen is not None
        status, doc, headers = post("/api/mobile/enrolled/history/read", {},
            ("x-dot-enrolled-history-proof", chosen))
    else:
        raise ValueError("unrecognized synthetic fixture command")
    if action != "redeem":
        assert b"set-cookie" not in headers
    print(json.dumps({"status": status, "body": doc}, ensure_ascii=True), flush=True)
"""


class Reader:
    def __init__(self, home, port, server_pin):
        # Only phone credential paths and the independently chosen server
        # trust/pin go to this subprocess. Everything is ephemeral.
        self.proc = Popen([sys.executable, "-IS", "-B", "-u", "-c", _CLIENT,
                           HANDSET_HOST, str(port), server_pin,
                           str(home / "server.pem"), str(home / "phone-client.pem"),
                           str(home / "phone-client.key")],
                          cwd=home, stdin=PIPE, stdout=PIPE, stderr=PIPE)
        try:
            self.pid = self.receive()["pid"]
            if self.pid != self.proc.pid or self.pid == os.getpid():
                raise AssertionError("handset fixture did not launch independently")
        except BaseException:
            self.close()
            raise

    def receive(self):
        if not select.select([self.proc.stdout], [], [], 7)[0]:
            raise AssertionError("separate handset response timed out")
        line = self.proc.stdout.readline(32768)
        if not line.endswith(b"\n"):
            raise AssertionError("separate handset exited or returned an invalid frame")
        return json.loads(line)

    def command(self, action, **fields):
        payload = json.dumps({"action": action, **fields}, separators=(",", ":")).encode("ascii") + b"\n"
        self.proc.stdin.write(payload)
        self.proc.stdin.flush()
        doc = self.receive()
        return doc["status"], doc["body"]

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
            self.proc.wait(timeout=3)
        finally:
            self.proc.stdout.close()
            self.proc.stderr.close()


class DirectFixture:
    """Actual direct listener with joined enrollment proof, no coordinator."""

    def __init__(self, stack, root, assets):
        phone_home, desk_dir, phone_dir = (root / name for name in ("independent-reader", "desktop", "handset"))
        for directory in (phone_home, desk_dir, phone_dir):
            directory.mkdir(mode=0o700)
        sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        sock.bind(("127.0.0.1", 0))
        sock.listen(4)
        port = sock.getsockname()[1]
        origin = f"https://{HANDSET_HOST}:{port}"
        endpoint = TrustedMobileEndpoint(origin)
        desktop_pin = DesktopCertificatePin("direct-fixture", "desktop", "workspace",
                                                sha256(_der(assets / "desktop.pem")).hexdigest())
        phone_pin = EnrolledPhonePin(desktop_pin.deployment, desktop_pin.desktop, desktop_pin.workspace,
                    uuid4().hex, origin, sha256(_der(assets / "phone-client.pem")).hexdigest(),
                    sha256(_der(assets / "phone-root.pem")).hexdigest())
        server_pin = sha256(_der(assets / "phone-server.pem")).hexdigest()
        issuer_pin = sha256(_der(assets / "server.pem")).hexdigest()
        phone_tls = tls_server(assets, "phone-server", "phone-root")
        desktop_tls = tls_server(assets, "primary", "client")
        assert bind_enrolled_phone_sni(enabled=True, confirmed=True, expected=phone_pin, tls_context=phone_tls)
        profile = approve_enrolled_phone_listener(enabled=True, confirmed=True, expected=phone_pin,
                            tls_context=phone_tls, desktop_issuer_sha256=sha256(_der(assets / "client.pem")).hexdigest())
        assert profile is not None
        assert enroll_phone_certificate(enabled=True, confirmed=True, expected=phone_pin, directory=phone_dir)
        assert enroll_desktop_certificate(enabled=True, confirmed=True, expected=desktop_pin, directory=desk_dir)
        handset = open_enrolled_phone_verifier(enabled=True, directory=phone_dir, listener=profile)
        desktop = open_desktop_verifier(enabled=True, directory=desk_dir, expected=desktop_pin,
                                        tls_context=desktop_tls)
        assert handset is not None and desktop is not None
        self.path = root / "pair.sqlite"
        sessions = MobileSessionStore(self.path, desktop_pin.workspace)
        self.pairing = open_enrolled_pairing(enabled=True, confirmed=True, endpoint=endpoint,
                       phone_verifier=handset, phone_listener=profile, desktop_verifier=desktop, sessions=sessions)
        assert self.pairing is not None
        stack.callback(self.pairing.close)
        self.handle = open_enrolled_pairing_listener(enabled=True, confirmed=True, listener=sock,
            pairing=self.pairing, fixed_port=port, trusted_name_binding=(HANDSET_HOST, ("127.0.0.1",)),
            probe_tls=tls_client(assets, "different"), expected_server_leaf_sha256=server_pin,
            expected_server_issuer_sha256=issuer_pin, history_confirmed=True)
        assert self.handle is not None
        stack.callback(self.handle.close)
        for name in ("server.pem", "phone-client.pem", "phone-client.key"):
            shutil.copyfile(assets / name, phone_home / name)
            (phone_home / name).chmod(0o600)
        self.reader = Reader(phone_home, port, server_pin)
        stack.callback(self.reader.close)


@unittest.skipUnless(sys.platform == "linux" and shutil.which("openssl"),
                     "actual direct enrolled Linux TLS fixture")
class EnrolledDirectHistoryAcceptance(unittest.TestCase):
    def test_explicit_read_fixed_ordinary_snapshot_through_independent_handset(self):
        if not _isolated() or ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            self.skipTest("sealed network namespace and dedicated roots required")
        stack = self.enterContext(ExitStack())
        root = Path(stack.enter_context(TemporaryDirectory(prefix="direct-history-e2e-"))).resolve()
        assets = root / "assets"
        assets.mkdir(mode=0o700)
        fixture_certs(assets)
        db = root / "assistant.sqlite"
        db.touch(mode=0o600)
        # An unaccepted TCP probe is the only configured model address;
        # ordinary desktop remains offline. Any attempt is an acceptance failure.
        probe = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        probe.bind(("127.0.0.1", 0))
        probe.listen(4)
        probe.setblocking(False)
        http = stack.enter_context(running_httpd(db,
                                 model_url=f"http://127.0.0.1:{probe.getsockname()[1]}/v1/chat/completions"))
        app, work = http.assistant.store, http.workbench
        base = "/api/assistant/threads"

        def desktop(route, body=None):
            status, value = request(http.server_port, route, body)
            self.assertEqual(status, 200)
            return value

        title = {"title": "独立同名会话"}
        chosen, other = [desktop(base, title)["id"] for _ in range(2)]
        prior, later = ("车站：北门。", "集合：九点。", "另带伞。"), "改为南门。"
        for tid, text in ((other, "其他会话，不得读取"), *[(chosen, t) for t in ("超出最近窗口", *prior)]):
            turn = desktop(f"{base}/{tid}/turns", {"id": str(uuid4()), "text": text})["turn"]
            self.assertEqual(turn["state"], "complete")

        fixture = DirectFixture(stack, root, assets)
        read = fixture.reader.command
        invitation = fixture.pairing.new_invitation(confirmed=True)
        status, claim = read("claim", invite=invitation.secret)
        self.assertEqual(status, 200)
        shown = fixture.pairing.pending_comparison()
        self.assertEqual(claim["code"], shown.code)
        self.assertTrue(fixture.pairing.approve(shown, shown.code, confirmed=True))
        self.assertEqual(read("redeem"), (200, {"state": "provisional", "attempt": claim["attempt"]}))
        self.assertEqual(read("history_boot"), (None, None))
        self.assertEqual(read("confirm"), (200, {"state": "paired", "attempt": claim["attempt"]}))
        owner = stack.enter_context(open_enrolled_conversation_owner(enabled=True, confirmed=True,
                                    listener=fixture.handle, assistant=app, workbench=work))
        self.assertIsNotNone(owner)
        phone = owner.phone()
        scope = owner.grant(owner.review(phone, chosen), confirmed=True)
        self.assertIsNotNone(scope)
        metadata = {"state": "scope_ready", "thread_id": chosen, "expires_at": scope.expires}
        self.assertEqual(read("metadata"), (200, metadata))
        self.assertEqual(read("send_status"), (None, None))
        self.assertEqual(read("history_boot"), (None, None))

        def rows(texts):
            return [row for t in texts for row in ({"role": "user", "text": t},
                                                  {"role": "assistant", "text": OFFLINE})]

        def grant_for(expected):
            shown = owner.history_review(scope)
            self.assertEqual([{"role": row.role, "text": row.text} for row in shown.messages], expected)
            grant = owner.grant_history(shown, confirmed=True)
            self.assertIsNotNone(grant)
            self.assertTrue(owner.history_current(grant))
            self.assertEqual(read("metadata"), (200, metadata))  # Not an automatic history fetch.
            status, boot = read("history_boot")
            self.assertEqual(status, 200)
            self.assertEqual(set(boot), {"thread_id", "history_scope", "history_proof", "expires_at"})
            self.assertEqual(boot["thread_id"], chosen)
            self.assertEqual(boot["history_proof"], "<retained only in handset>")
            self.assertEqual(boot["expires_at"], grant.expires)
            del boot["history_proof"]
            return grant, boot | {"messages": expected}

        original_grant, original = grant_for(rows(prior))
        self.assertEqual(read("read"), (200, original))
        self.assertEqual(read("send_status"), (None, None))
        before = desktop(f"{base}/{chosen}")["messages"]
        other_before = desktop(f"{base}/{other}")["messages"]

        # Real later ordinary local desktop write. Re-read never expands the
        # already displayed/approved snapshot, nor changes its expiry/scope.
        self.assertEqual(desktop(f"{base}/{chosen}/turns",
                                {"id": str(uuid4()), "text": later})["turn"]["state"], "complete")
        self.assertTrue(owner.history_current(original_grant))
        self.assertEqual(read("read"), (200, original))
        self.assertEqual(desktop(f"{base}/{chosen}")["messages"][:-2], before)
        self.assertEqual(desktop(f"{base}/{other}")["messages"], other_before)

        self.assertTrue(owner.revoke_history(original_grant, confirmed=True))
        self.assertEqual(read("read"), (None, None))
        self.assertEqual(read("history_boot"), (None, None))
        self.assertEqual(read("metadata"), (200, metadata))  # Revocation is separate.
        fresh_grant, fresh = grant_for(rows((*prior[1:], later)))
        self.assertNotEqual(original["history_scope"], fresh["history_scope"])
        self.assertEqual(read("read_retired"), (None, None))
        self.assertEqual(read("read"), (200, fresh))
        self.assertEqual(read("send_status"), (None, None))
        self.assertTrue(owner.revoke(scope, confirmed=True))
        self.assertFalse(owner.history_current(fresh_grant))
        self.assertEqual(read("history_boot"), (None, None))
        self.assertEqual(read("read"), (None, None))
        self.assertEqual(read("metadata"), (None, None))
        self.assertIsNone(fixture.pairing._text_channel)
        with app._tx():
            self.assertEqual(app._db.execute("SELECT COUNT(*) FROM assistant_mobile_turn_origins").fetchone()[0], 0)
        with self.assertRaises(BlockingIOError):
            probe.accept()
        local = desktop(f"{base}/{chosen}")["messages"]
        self.assertEqual([(row["role"], row["text"]) for row in local[-2:]],
                         [("user", later), ("assistant", OFFLINE)])
        self.assertEqual(len(local), len(before) + 2)
        self.assertEqual(desktop(f"{base}/{other}")["messages"], other_before)


if __name__ == "__main__":
    unittest.main()
