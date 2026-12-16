"""Actual kernel/TLS metadata-only enrolled bootstrap and native app consent."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
import json
import os
import sqlite3
import ssl
import sys
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import ENROLLED_BOOTSTRAP_HEADER, ENROLLED_BOOTSTRAP_ROUTE, ENROLLED_COOKIE, CONFIRM_ROUTE
from mobile_enrolled_phone_request import PhoneRequestPhase as Phase
from mobile_pairing_owner import PairedPhone
from server import Workbench
import test_mobile_enrolled_pairing_listener as fixture


@unittest.skipUnless(sys.platform == "linux" and ssl.HAS_TLSv1_3, "sealed Linux TLS evidence")
class EnrolledConversationKernel(unittest.TestCase):
    setUpClass = classmethod(fixture.RealEnrolledPairing.setUpClass.__func__)
    digest = fixture.RealEnrolledPairing.digest
    server = fixture.RealEnrolledPairing.server
    approve = fixture.RealEnrolledPairing.approve
    native_revoke = fixture.RealEnrolledPairing.native_revoke
    open_listener = fixture.RealEnrolledPairing.open_listener
    start = fixture.RealEnrolledPairing.start
    client_for = fixture.RealEnrolledPairing.client_for
    connection = fixture.RealEnrolledPairing.connection
    wire = fixture.RealEnrolledPairing.wire
    challenge = fixture.RealEnrolledPairing.challenge
    approved = fixture.RealEnrolledPairing.approved
    candidate = fixture.RealEnrolledPairing.candidate
    active_rows = fixture.RealEnrolledPairing.active_rows
    provisional = fixture.RealEnrolledPairing.provisional
    assert_confirmed = fixture.RealEnrolledPairing.assert_confirmed

    def setUp(self):
        fixture.RealEnrolledPairing.setUp(self)
        app_dir = self.sessions._path.parent.parent / "app"
        app_dir.mkdir(mode=0o700)
        self.app_path = app_dir / "owner.sqlite"
        os.close(os.open(self.app_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        self.assistant = self.enterContext(closing(AssistantStore(self.app_path)))
        self.workbench = self.enterContext(closing(Workbench(self.app_path)))
        self.selected = self.assistant.new_thread("Desktop named private conversation")
        self.other = self.assistant.new_thread("Another private conversation")
        self.original = self.assistant.append(self.selected["id"], "user", "Existing original text stays on the desktop.")
        self.start()
        self.owner = self.open_scope()
        self.assertIsNotNone(self.owner)
        self.addCleanup(self.owner.close)

    def open_scope(self, **overrides):
        return open_enrolled_conversation_owner(**(dict(
            enabled=True, confirmed=True, listener=self.listener_handle,
            assistant=self.assistant, workbench=self.workbench) | overrides))

    def boot(self, cookie, *, body=b"{}", cert=None, path=ENROLLED_BOOTSTRAP_ROUTE, **overrides):
        fields = ({"Host": self.endpoint.authority, "Origin": self.endpoint.origin,
                   "Content-Type": "application/json", "Content-Length": str(len(body)),
                   "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
                   "Sec-Fetch-Dest": "empty", "Connection": "close", "Cookie": cookie,
                   ENROLLED_BOOTSTRAP_HEADER: "v1"} | overrides)
        request = (f"POST {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
                   + "\r\n").encode("ascii") + body
        response = bytearray()
        with closing(self.connection(cert or self.client, self.host)) as conn:
            conn.sendall(request)
            while len(response) < 4096:
                try:
                    got = conn.recv(4096 - len(response))
                except (ConnectionResetError, ssl.SSLEOFError):
                    break
                if not got:
                    break
                response += got
        return bytes(response)

    def confirm(self):
        cookie, attempt = self.provisional()
        self.assertIsNone(self.owner.phone())
        self.assertEqual(self.boot(cookie), b"")
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, attempt, Cookie=cookie), attempt)
        self.assertIsNotNone(self.owner.phone())
        return cookie

    def select(self, thread=None, *, duration=120):
        shown = self.owner.review(self.owner.phone(), thread or self.selected["id"])
        self.assertIsNotNone(shown)
        grant = self.owner.grant(shown, confirmed=True, duration=duration)
        self.assertIsNotNone(grant)
        return grant

    def status(self, cookie, grant):
        headers, sep, body = self.boot(cookie).partition(b"\r\n\r\n")
        self.assertTrue(headers.startswith(b"HTTP/1.1 200 OK\r\n"))
        self.assertTrue(sep)
        self.assertNotIn(b"Set-Cookie", headers)
        self.assertEqual(json.loads(body), {"state": "scope_ready", "thread_id": grant.thread,
                                            "expires_at": grant.expires})

    def durable_scope(self):
        with closing(sqlite3.connect(self.sessions._path)) as db:
            return db.execute("SELECT thread_id,expires_at FROM mobile_enrolled_chat_scope").fetchall()

    def test_explicit_native_existing_scope_after_confirm_only(self):
        self.assertIsNone(self.open_scope(confirmed=False))
        self.assertIsNone(self.open_scope())  # At most one exact native controller can bind.
        self.assertIsNone(self.owner.phone())
        cookie = self.confirm()
        phone = self.owner.phone()
        self.assertEqual(self.boot(cookie), b"")  # Exact paired cookie by itself discloses no metadata.
        self.assertEqual(self.durable_scope(), [])
        self.assertIsNone(self.owner.review(PairedPhone("d" * 32), self.selected["id"]))
        self.assertIsNone(self.owner.review(phone, "e" * 32))
        shown = self.owner.review(phone, self.selected["id"])
        self.assertEqual(shown.title, self.selected["title"])
        self.assertIsNone(self.owner.grant(shown))
        self.assertIsNone(self.owner.grant(replace(shown), confirmed=True))
        with ThreadPoolExecutor(max_workers=1) as unrelated_thread:
            self.assertIsNone(unrelated_thread.submit(self.owner.grant, shown, confirmed=True).result(2))
        grant = self.owner.grant(shown, confirmed=True)
        self.status(cookie, grant)
        self.assertEqual(self.durable_scope(), [(self.selected["id"], grant.expires)])
        self.assertEqual(self.boot(cookie, body=b'{"thread_id":"' + self.other["id"].encode() + b'"}'), b"")
        self.assertEqual(self.boot(cookie, path="/api/mobile/chat/bootstrap"), b"")
        self.assertEqual(self.boot(cookie, path="/api/mobile/chat/send"), b"")
        self.assertEqual(self.boot(cookie, path="/api/mobile/chat/reply"), b"")
        self.assertEqual(self.boot(cookie, Origin="https://other.invalid"), b"")
        self.assertEqual(self.boot(cookie, Host="other.invalid"), b"")
        self.assertEqual(self.boot(cookie, **{ENROLLED_BOOTSTRAP_HEADER: "invalid"}), b"")
        self.assertEqual(self.boot(ENROLLED_COOKIE + "=" + "x" * 43), b"")
        self.assertEqual(self.boot(cookie, cert=self.probe), b"")  # Same issuing CA, wrong client leaf.
        self.assertEqual([m["text"] for m in self.assistant.history(self.selected["id"])],
                         ["Existing original text stays on the desktop."])
        self.assertIsNone(self.listener_handle._pairing.open_joined(confirmed=True))

    def test_exact_revoke_and_replacement_never_restore_old_scope(self):
        cookie = self.confirm()
        first = self.select()
        self.status(cookie, first)
        second = self.select(self.other["id"])
        self.assertFalse(self.owner.revoke(first, confirmed=True))
        self.status(cookie, second)
        self.assertTrue(self.owner.revoke(second, confirmed=True))
        self.assertEqual(self.durable_scope(), [])
        self.assertEqual(self.boot(cookie), b"")
        self.assertEqual(len(self.active_rows()), 1)  # Thread revoke is not phone revoke.
        current = self.select()
        old_dialog = self.owner.review(self.owner.phone(), self.other["id"])
        self.assertIsNotNone(old_dialog)
        self.assertTrue(self.owner.revoke(current, confirmed=True))
        self.assertIsNone(self.owner.grant(old_dialog, confirmed=True))
        self.assertEqual(self.boot(cookie), b"")
        self.status(cookie, self.select(self.other["id"]))

    def test_persisted_scope_removed_between_phases_returns_zero_bytes(self):
        cookie = self.confirm()
        self.select()
        original = self.pairer._take
        removed = []

        @contextmanager
        def remove_grant_after_check(connection, request, phase):
            if phase is Phase.FINALIZATION:
                with closing(sqlite3.connect(self.sessions._path, isolation_level=None)) as writer:
                    removed.append(writer.execute("DELETE FROM mobile_enrolled_chat_scope").rowcount)
            with original(connection, request, phase) as checked:
                yield checked

        with patch.object(self.pairer, "_take", remove_grant_after_check):
            self.assertEqual(self.boot(cookie), b"")
        self.assertEqual(removed, [1])
        self.assertEqual(self.boot(cookie), b"")

    def test_desktop_thread_removed_between_phases_returns_zero_bytes(self):
        cookie = self.confirm()
        grant = self.select(self.other["id"])
        original = self.pairer._take
        removed = []

        @contextmanager
        def remove_thread_after_check(connection, request, phase):
            if phase is Phase.FINALIZATION:
                with closing(sqlite3.connect(self.app_path, isolation_level=None)) as writer:
                    removed.append(writer.execute("DELETE FROM assistant_threads WHERE id=?",
                                                  (grant.thread,)).rowcount)
            with original(connection, request, phase) as checked:
                yield checked

        with patch.object(self.pairer, "_take", remove_thread_after_check):
            self.assertEqual(self.boot(cookie), b"")
        self.assertEqual(removed, [1])
        self.assertEqual(self.boot(cookie), b"")
        self.assertIsNone(self.owner.review(self.owner.phone(), grant.thread))

    def test_registries_and_app_writer_reservation_actually_cover_tls_release(self):
        cookie = self.confirm()
        grant = self.select(self.other["id"])
        original = self.pairer._take
        held = []

        @contextmanager
        def adjacent_writers(connection, request, phase):
            with original(connection, request, phase) as checked:
                if phase is Phase.FINALIZATION:
                    for file in (self.app_path, self.sessions._path,
                                 self.phone_dir / "phone-enrollment.sqlite",
                                 self.desktop_dir / "desktop-enrollment.sqlite"):
                        with closing(sqlite3.connect(file, timeout=0, isolation_level=None)) as writer:
                            try:
                                writer.execute("BEGIN IMMEDIATE")
                            except sqlite3.OperationalError as denied:
                                self.assertEqual(denied.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                                held.append(file.name)
                yield checked

        with patch.object(self.pairer, "_take", adjacent_writers):
            self.status(cookie, grant)
        self.assertEqual(len(held), 4)

    def test_scope_expiry_and_deleted_session_do_not_leak_again(self):
        cookie = self.confirm()
        offer = self.select(duration=1)
        self.status(cookie, offer)
        self.wall[0] += 1
        self.assertEqual(self.boot(cookie), b"")
        self.wall[0] -= 1
        self.assertEqual(self.boot(cookie), b"")  # observed expiry cannot revive on wall rollback.
        self.wall[0] += 2
        grant = self.select()
        self.status(cookie, grant)
        self.assertTrue(self.sessions.revoke(grant.phone.device_id))
        self.assertEqual(self.boot(cookie), b"")
        self.assertIsNone(self.owner.phone())

    def test_real_phone_revoke_after_initial_boot_take_has_no_handoff(self):
        cookie = self.confirm()
        self.select()
        original = self.pairer._take
        revoked = []

        @contextmanager
        def revoke_after_check(connection, request, phase):
            if phase is Phase.FINALIZATION:
                revoked.append(self.native_revoke("phone"))
            with original(connection, request, phase) as checked:
                yield checked

        with patch.object(self.pairer, "_take", revoke_after_check):
            self.assertEqual(self.boot(cookie), b"")
        self.assertEqual(revoked, [True])
        self.assertEqual(self.boot(cookie), b"")


    def test_lease_expires_after_final_selection_before_actual_handoff(self):
        cookie = self.confirm()
        grant = self.select(duration=2)
        original = self.owner._release_current
        sampled = []
        def expires(scope):
            self.wall[0] = grant.expires
            sampled.append(scope)
            return original(scope)

        with patch.object(self.owner, "_release_current", expires):
            self.assertEqual(self.boot(cookie), b"")
        self.assertEqual(sampled, [grant])
        self.assertEqual(self.listener_handle.latest().handoff, "not_attempted")
