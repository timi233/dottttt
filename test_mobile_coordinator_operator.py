"""Product opt-in local entry, isolated synthetic app, existing certificate assets."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import shutil
import sqlite3
import ssl
from subprocess import DEVNULL, run
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from evidence.mobile.test_outbound_owner_process_ipc import _answer, _model
from evidence.mobile.test_outbound_transport_acceptance import _HOST, _certificates, _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate
from mobile_coordinator_operator import OperatorTLS, LoopbackOperatorSettings, open_loopback_operator
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import MobileSessionStore


class LocalConsole:
    def __init__(self, choice):
        self.choice, self.lines = choice, []

    def usable(self):
        return True

    def write(self, value):
        self.lines.append(value)

    def read(self):
        return self.choice


class InertOperator(unittest.TestCase):
    def test_default_off_and_requires_explicit_double_confirmation(self):
        with patch("mobile_coordinator_operator._fresh_workspace", side_effect=AssertionError("opened workspace")):
            self.assertIsNone(open_loopback_operator())
            self.assertIsNone(open_loopback_operator(enabled=True))
            self.assertIsNone(open_loopback_operator(enabled=1, confirmed=True))


@unittest.skipUnless(os.name == "posix" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
                     "private POSIX TLS fixture required")
class ExplicitOperator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            raise unittest.SkipTest("an isolated runtime without ambient OpenSSL roots is required")
        cls.keydir = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        _certificates(cls.keydir)
        run(["openssl", "req", "-new", "-x509", "-newkey", "ec",
             "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1",
             "-subj", "/CN=private phone fixture", "-addext", "subjectAltName=IP:127.0.0.1",
             "-out", "phone.pem", "-keyout", "phone.key"],
            cwd=cls.keydir, check=True, timeout=10, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)

    def setUp(self):
        private = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.app = private / "application"
        self.app.mkdir(mode=0o700)
        self.db = self.app / "app.sqlite"
        with closing(AssistantStore(self.db)) as store:
            self.thread = store.new_thread("独立合成会话")["id"]
        self.db.chmod(0o600)
        directory = private / "registered"
        directory.mkdir(mode=0o700)
        pin = DesktopCertificatePin("local", "desktop", "trial",
                                    sha256(_der(self.keydir / "desktop.pem")).hexdigest())
        self.assertTrue(enroll_desktop_certificate(enabled=True, confirmed=True, expected=pin, directory=directory))
        self.port, self.started, self.release, self.capture = self.enterContext(_model())
        self.settings = LoopbackOperatorSettings(
            workspace_directory=self.app, thread_id=self.thread, enrollment_directory=directory,
            desktop_pin=pin, coordinator_name=_HOST,
            coordinator_sha256=sha256(_der(self.keydir / "primary.pem")).hexdigest(),
            coordinator_tls=self.pair("primary"), desktop_tls=self.pair("desktop"),
            phone_tls=self.pair("phone"), desktop_client_ca=self.keydir / "client.pem",
            coordinator_server_ca=self.keydir / "server.pem", model_name="synthetic", model_port=self.port)
        self.op = str(uuid4())
        self.prompt = "这是一条等待人工确认的合成消息"
        self.release.set()

    def pair(self, stem):
        return OperatorTLS(self.keydir / (stem + ".pem"), self.keydir / (stem + ".key"))

    def open(self, **kwargs):
        return open_loopback_operator(enabled=True, confirmed=True, settings=replace(self.settings, **kwargs))

    def paired(self, owner):
        origin = owner.phone_origin
        self.assertTrue(origin.startswith("https://127.0.0.1:"))
        port = int(origin.rsplit(":", 1)[1])
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=self.keydir / "phone.pem")
        cookie = None

        def post(route, payload, proof=None):
            headers = {"Content-Type": "application/json", "Origin": origin,
                       "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
                       "Sec-Fetch-Dest": "empty"}
            if cookie is not None:
                headers["Cookie"] = cookie
            if route == BOOTSTRAP_ROUTE:
                headers["X-Dot-Mobile-Chat-Bootstrap"] = "v1"
            if proof is not None:
                headers["X-Dot-Mobile-Chat-CSRF"] = proof
            conn = HTTPSConnection("127.0.0.1", port, timeout=3, context=context)
            try:
                conn.request("POST", route, body=json.dumps(payload).encode("ascii"), headers=headers)
                with conn.getresponse() as response:
                    return response.status, json.loads(response.read()), response.getheader("Set-Cookie")
            finally:
                conn.close()

        before = set(owner.pairing_view().phones)
        self.assertIsNone(owner.invite())
        invite = owner.invite(confirmed=True)
        status, claim, _ = post(CLAIM_ROUTE, {"invite": invite.secret})
        self.assertEqual(status, 200)
        comparison = owner.pairing_view().comparison
        self.assertFalse(owner.confirm_pair(comparison, "bad proof"))
        self.assertTrue(owner.confirm_pair(comparison, claim["code"]))
        status, _, raw_cookie = post(REDEEM_ROUTE, {"claim": claim["claim"]})
        self.assertEqual(status, 200)
        cookie = raw_cookie.partition(";")[0]
        phone, = set(owner.pairing_view().phones) - before
        return phone, post

    def active(self, owner, phone, post):
        self.assertEqual(post(BOOTSTRAP_ROUTE, {})[0], 403)
        self.assertIsNone(owner.prepare_desktop(phone))
        review = owner.prepare_desktop(phone, confirmed=True)
        self.assertIsNotNone(review)
        self.assertEqual(review.thread_id, self.thread)
        self.assertIsNotNone(owner.desktop_port)
        self.assertEqual(owner.desktop_state(review), "pending")
        self.assertEqual(post(BOOTSTRAP_ROUTE, {})[0], 403)
        self.assertFalse(owner.approve_desktop(review))
        self.assertTrue(owner.approve_desktop(review, confirmed=True))
        end = monotonic() + 4
        while monotonic() < end:
            status, boot, _ = post(BOOTSTRAP_ROUTE, {})
            if status == 200:
                return boot
            sleep(.035)
        self.fail("approved desktop did not poll the exact enrolled scope")

    def pending(self, post, boot):
        packet = dict(thread_id=self.thread, operation_id=self.op)
        self.assertEqual(post(SEND_ROUTE, dict(packet, prompt=self.prompt), boot["send_csrf"])[:2],
                         (200, {"state": "pending_review"}))
        self.assertEqual(self.capture(), [])
        return packet

    def test_actual_installed_source_backend_quarantine_approval_and_shutdown(self):
        with self.open() as owner:
            phone, post = self.paired(owner)
            self.assertIsNone(owner.desktop_port)
            boot = self.active(owner, phone, post)
            packet = self.pending(post, boot)
            local = LocalConsole("APPROVE")
            self.assertEqual(owner.review_next(_terminal=local), "queued")
            self.assertTrue(any(self.prompt in line for line in local.lines))
            self.assertTrue(self.started.wait(3))
            end = monotonic() + 4
            while monotonic() < end:
                status, payload, _ = post(REPLY_ROUTE, packet, boot["reply_csrf"])
                if status == 200 and payload == {"text": _answer(1)}:
                    break
                sleep(.035)
            else:
                self.fail("no original reply via the operator entry")
            self.assertEqual(self.capture(), [[{"role": "user", "content": self.prompt}]])
            # Advance only this local watch's test deadline. With no browser
            # or operator action pending, clear the retained approved prompt.
            owner._grant_deadline = monotonic()
            until = monotonic() + 2
            while owner._authority._review is not None and monotonic() < until:
                sleep(.03)
            self.assertIsNone(owner._authority._review)
        with closing(AssistantStore(self.db)) as store:
            self.assertEqual([(row["role"], row["text"]) for row in store.history(self.thread)],
                             [("user", self.prompt), ("assistant", _answer(1))])
        pairing_db = self.app / ".operator-pairing" / "pair.sqlite"
        for suffix in ("-wal", "-shm"):
            self.assertFalse(pairing_db.with_name(pairing_db.name + suffix).exists())
        sessions = MobileSessionStore(pairing_db, "trial")
        self.assertEqual(sessions.devices(), ())
        with self.assertRaises(ValueError):
            self.open()  # Never reopen a workspace reused by the pilot.

    def test_unrelated_pairing_writer_cannot_strand_the_approved_original_reply(self):
        # The model call starts, but hold its result until a benign pairing
        # SQLite writer is active. This is the publication window, not SEND.
        self.release.clear()
        with self.open() as owner:
            phone, post = self.paired(owner)
            boot = self.active(owner, phone, post)
            packet = self.pending(post, boot)
            self.assertEqual(owner.review_next(_terminal=LocalConsole("APPROVE")), "queued")
            self.assertTrue(self.started.wait(3))
            pairing_db = self.app / ".operator-pairing" / "pair.sqlite"
            self.assertFalse(owner._pairing_db.in_transaction)
            for suffix in ("-wal", "-shm"):
                self.assertEqual(pairing_db.with_name(pairing_db.name + suffix).stat().st_mode & 0o077, 0)
            with closing(sqlite3.connect(pairing_db, timeout=1, isolation_level=None)) as writer:
                writer.execute("BEGIN EXCLUSIVE")
                try:
                    # No device/grant is removed or changed. A PC poll/read
                    # must see the last committed pairing, not treat SQL busy
                    # as a permanent transport break.
                    writer.execute("UPDATE mobile_meta SET last_time=last_time")
                    self.release.set()
                    end = monotonic() + 2
                    phase = None
                    while monotonic() < end:
                        box = owner._service._box
                        phase = box.status(owner._service._ref, self.op) if box is not None else None
                        if phase == "reply":
                            break
                        sleep(.025)
                    self.assertEqual(phase, "reply", "approved reply stranded by an unrelated pairing writer")
                finally:
                    writer.rollback()
            self.assertEqual(post(REPLY_ROUTE, packet, boot["reply_csrf"])[:2], (200, {"text": _answer(1)}))
            self.assertEqual(self.capture(), [[{"role": "user", "content": self.prompt}]])

    def native_window(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("a private native Tk display is required")
        try:
            window = tk.Tk()
        except (RuntimeError, OSError, tk.TclError):
            self.skipTest("a private native Tk display is required")
        self.addCleanup(lambda: window.destroy() if window.winfo_exists() else None)
        window.geometry("760x520")
        window.update()
        return window

    def test_optional_native_dialog_has_no_effect_until_both_checks_then_exact_reply(self):
        window = self.native_window()
        with self.open() as owner:
            phone, post = self.paired(owner)
            boot = self.active(owner, phone, post)
            packet = self.pending(post, boot)
            decisions = []
            self.assertIsNone(owner.review_next_dialog(parent=window, on_status=decisions.append))
            dialog = owner.review_next_dialog(enabled=True, parent=window, on_status=decisions.append)
            self.assertIsNotNone(dialog)
            window.update()
            self.assertTrue(dialog.window.winfo_viewable())
            self.assertEqual(owner.review_next(), "unavailable")
            self.assertIsNone(owner.review_next_dialog(enabled=True, parent=window))
            dialog._send.set(True)
            dialog._refresh()
            dialog._approve.invoke()
            self.assertEqual(decisions, [])
            self.assertEqual(self.capture(), [])
            self.assertEqual(post(REPLY_ROUTE, packet, boot["reply_csrf"])[:2],
                             (200, {"state": "pending_review"}))
            dialog._read.set(True)
            dialog._refresh()
            dialog._approve.invoke()
            self.assertEqual(decisions, ["queued"])
            self.assertTrue(self.started.wait(3), "approved native operation was not processed")
            until = monotonic() + 4
            while monotonic() < until:
                if post(REPLY_ROUTE, packet, boot["reply_csrf"])[:2] == (200, {"text": _answer(1)}):
                    break
                sleep(.035)
            else:
                self.fail("no original reply after both native choices")
            self.assertEqual(self.capture(), [[{"role": "user", "content": self.prompt}]])
            self.assertIsNone(owner._operation_dialog)

    def test_exact_device_revoke_closes_waiting_native_dialog_without_inference(self):
        window = self.native_window()
        with self.open() as owner:
            phone, post = self.paired(owner)
            boot = self.active(owner, phone, post)
            packet = self.pending(post, boot)
            decisions = []
            dialog = owner.review_next_dialog(enabled=True, parent=window, on_status=decisions.append)
            self.assertIsNotNone(dialog)
            self.assertTrue(owner.revoke_phone(phone, confirmed=True))
            self.assertTrue(dialog.closed)
            self.assertEqual(decisions, ["unavailable"])
            self.assertEqual(self.capture(), [])
            self.assertEqual(post(REPLY_ROUTE, packet, boot["reply_csrf"])[0], 403)

    def test_exact_selected_revoke_clears_pending_but_leaves_other_pair(self):
        with self.open() as owner:
            _, other_post = self.paired(owner)
            phone, post = self.paired(owner)
            boot = self.active(owner, phone, post)
            packet = self.pending(post, boot)
            self.assertTrue(owner.revoke_phone(phone, confirmed=True))
            self.assertIsNone(owner._gate._draft)
            self.assertEqual(len(owner.pairing_view().phones), 1)
            self.assertEqual(post(REPLY_ROUTE, packet, boot["reply_csrf"])[0], 403)
            self.assertEqual(other_post(BOOTSTRAP_ROUTE, {})[0], 403)
            self.assertEqual(self.capture(), [])

    def test_declining_operator_console_clears_without_model(self):
        with self.open() as owner:
            phone, post = self.paired(owner)
            boot = self.active(owner, phone, post)
            packet = self.pending(post, boot)
            self.assertEqual(owner.review_next(_terminal=LocalConsole("")), "declined")
            self.assertIsNone(owner._gate._draft)
            self.assertEqual(post(REPLY_ROUTE, packet, boot["reply_csrf"])[:2], (200, {"state": "declined"}))
            self.assertEqual(self.capture(), [])

    def test_path_pin_and_nonempty_workspace_fail_before_opening_sockets(self):
        with patch("mobile_coordinator_operator.open_loopback_coordinator",
                   side_effect=AssertionError("opened listener")):
            with self.assertRaises(ValueError):
                self.open(coordinator_sha256="00" * 32)
            with self.assertRaises(ValueError):
                self.open(phone_tls=self.pair("primary"))
            # Distinct files alone are insufficient: prove every key parses
            # and pairs with its selected cert before opening any listener.
            invalid = self.keydir / "not-a-private-key"
            invalid.write_text("opaque test data", encoding="ascii")
            invalid.chmod(0o600)
            with self.assertRaises(ssl.SSLError):
                self.open(phone_tls=OperatorTLS(self.keydir / "phone.pem", invalid))
            self.assertFalse((self.app / ".operator-pairing").exists())
            with closing(AssistantStore(self.db)) as store:
                store.append(self.thread, "user", "existing content must not enter the pilot")
            with self.assertRaises(ValueError):
                self.open()
            self.assertFalse((self.app / ".operator-pairing").exists())
