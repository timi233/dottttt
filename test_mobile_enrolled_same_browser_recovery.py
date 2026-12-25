"""Opted-in private recovery from exact native abandonment, real TLS and SQLite."""
from contextlib import closing, contextmanager
from dataclasses import asdict
from email import message_from_bytes
from http.cookiejar import CookieJar
from urllib.request import Request
from unittest.mock import patch
from uuid import uuid4
from time import monotonic, sleep
import gc
import json
import os
import socket
import sqlite3
import ssl
import sys
from pathlib import Path
from subprocess import check_output
from types import SimpleNamespace
from threading import Event
import tkinter as tk
import unittest

from evidence.mobile.run_enrolled_pairing_provisional_wire import decode_complete
from evidence.mobile.run_native_enrolled_launcher_rehearsal import _click_widget, _pump
from mobile_enrolled_pairing import (CONFIRM_ROUTE, ENROLLED_COOKIE, _RECOVERY_BUDGET, _RECOVERY_SECONDS,
                                    open_enrolled_pairing)
from mobile_enrolled_pairing_listener import _PairingRelease
from mobile_enrolled_phone_request import PhoneRequestPhase as Phase
from mobile_enrolled_text import open_enrolled_text_channel, REPLY_ROUTE, SEND_ROUTE
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_native_enrolled_pairing import open_native_enrolled_pairing_dialog
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import _digest
import test_mobile_enrolled_conversation_scope as roots
import test_mobile_enrolled_text as text


class _ResponseHeaders:
    def __init__(self, wire):
        self.headers = message_from_bytes(wire.partition(b"\r\n\r\n")[0].partition(b"\r\n")[2] + b"\r\n\r\n")

    def info(self):
        return self.headers


def _pair_fields(owner, body):
    return {"Host": owner.endpoint.authority, "Origin": owner.endpoint.origin,
            "Content-Type": "application/json", "Content-Length": str(len(body)),
            "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
            "Sec-Fetch-Dest": "empty", "Connection": "close"}


@contextmanager
def _parked_redeem(owner, challenge):
    body = json.dumps({"claim": challenge}).encode("ascii")
    fields = _pair_fields(owner, body)
    request = ("POST " + REDEEM_ROUTE + " HTTP/1.1\r\n" + "".join(
        f"{k}: {v}\r\n" for k, v in fields.items()) + "\r\n").encode("ascii") + body
    with closing(owner.connection(owner.client, owner.host)) as connection:
        connection.sendall(request)
        # The real previous response, including its Set-Cookie header, stays
        # unread at this client until a later exact candidate has confirmed.
        yield connection


def _drain(connection):
    buffer = bytearray()
    while len(buffer) < 4096:
        try:
            block = connection.recv(4096 - len(buffer))
        except (ConnectionResetError, ssl.SSLEOFError):
            break
        if not block:
            break
        buffer.extend(block)
    return bytes(buffer)


class Recovery(roots.EnrolledConversationKernel):
    boot = text.EnrolledTextKernel.boot
    text_wire = text.EnrolledTextKernel.text_wire
    activate = text.EnrolledTextKernel.activate
    state = text.EnrolledTextKernel.state
    tasks = text.EnrolledTextKernel.tasks
    wait_result = text.EnrolledTextKernel.wait_result

    def setUp(self):
        def optional(**kwargs):
            return open_enrolled_pairing(**kwargs, recover_abandoned=True)

        with patch.object(roots.fixture, "open_enrolled_pairing", optional):
            super().setUp()

    def compare(self, invite, *, headers=None, approve=True):
        reply = self.wire(CLAIM_ROUTE, invite, **(headers or {}))
        head, body, fields = decode_complete(reply)
        self.assertNotIn(b"set-cookie", fields)
        shown = self.pairer.pending_comparison()
        self.assertIsNotNone(shown)
        if approve:
            self.assertTrue(self.pairer.approve(shown, body["code"], confirmed=True))
        return body

    def fresh(self, old=None):
        invited = self.pairer.new_invitation(confirmed=True)
        self.assertIsNotNone(invited)
        headers = {"Cookie": old} if old else {}
        claim = self.compare(invited.secret, headers=headers)
        return claim, self.receive(self.wire(REDEEM_ROUTE, claim["claim"], **headers), claim["attempt"])

    def receive(self, wire, attempt):
        _, value, fields = decode_complete(wire)
        self.assertEqual(value, {"state": "provisional", "attempt": attempt})
        cookie, *attributes = fields[b"set-cookie"].decode("ascii").split("; ")
        self.assertTrue(cookie.startswith(ENROLLED_COOKIE + "-a-" + attempt + "="))
        self.assertEqual(set(attributes), {"Path=/", "Secure", "HttpOnly", "SameSite=Strict"})
        self.assertNotIn(cookie.split("=", 1)[1], json.dumps(value))
        return cookie

    def abandoned(self):
        with closing(sqlite3.connect(self.sessions._path)) as db:
            return db.execute("""SELECT cookie_name,session_digest,attempt_id
                FROM mobile_enrolled_abandoned ORDER BY rowid""").fetchall()

    def test_late_actual_cookie_headers_keep_true_b_in_both_orders_and_after_old_ttl(self):
        invite = self.pairer.new_invitation(confirmed=True)
        first = self.compare(invite.secret)
        url = self.endpoint.origin + CONFIRM_ROUTE
        jar = CookieJar()

        with _parked_redeem(self, first["claim"]) as old_connection:
            deadline = monotonic() + 3
            while monotonic() < deadline:
                observed = self.listener_handle.latest()
                if observed.target == REDEEM_ROUTE and observed.candidate_committed:
                    self.assertEqual(observed.handoff, "complete")
                    break
                sleep(.01)
            else:
                self.fail("original actual TLS header never queued")
            old_candidate = self.pairer._candidate
            self.assertEqual(self.active_rows(), [])
            self.assertTrue(self.pairer.abandon_provisional(old_candidate, confirmed=True))
            # Competing fresh tab/cookie jar does not yet know A. Do not
            # require A's stale Cookie to force the new name.
            fresh_invite = self.pairer.new_invitation(confirmed=True)
            second = self.compare(fresh_invite.secret)
            new_response = self.wire(REDEEM_ROUTE, second["claim"])
            new_cookie = self.receive(new_response, second["attempt"])
            jar.extract_cookies(_ResponseHeaders(new_response), Request(url))
            self.assert_confirmed(self.wire(CONFIRM_ROUTE, second["attempt"], Cookie=new_cookie), second["attempt"])
            old_response = _drain(old_connection)
        old_cookie = self.receive(old_response, first["attempt"])
        jar.extract_cookies(_ResponseHeaders(old_response), Request(url))
        actual_request = Request(url)
        jar.add_cookie_header(actual_request)
        jar_cookie = actual_request.get_header("Cookie")
        self.assertEqual(set(jar_cookie.split("; ")), {old_cookie, new_cookie})
        stored = self.abandoned()
        self.assertEqual(stored, [(old_cookie.split("=", 1)[0],
                                  _digest("session", old_cookie.split("=", 1)[1]), first["attempt"])])
        self.assertEqual(len(self.active_rows()), 1)
        self.assertFalse(self.pairer.abandon_provisional(self.pairer._candidate, confirmed=True))
        self.assertEqual(self.wire(CONFIRM_ROUTE, first["attempt"], Cookie=jar_cookie), b"")
        self.assertEqual(self.wire(CONFIRM_ROUTE, second["attempt"], Cookie=old_cookie), b"")
        self.assertEqual(self.wire(CONFIRM_ROUTE, second["attempt"], Cookie=jar_cookie + "; " + new_cookie), b"")
        wrong_value = old_cookie.split("=", 1)[0] + "=" + "v" * 43
        self.assertEqual(self.wire(CONFIRM_ROUTE, second["attempt"], Cookie=new_cookie + "; " + wrong_value), b"")
        self.assertEqual(self.wire(CONFIRM_ROUTE, second["attempt"], Cookie=new_cookie + "; unrelated=1"), b"")
        self.wall[0] += _RECOVERY_SECONDS + 1
        grant = self.select()
        both_orders = (old_cookie + "; " + new_cookie, new_cookie + "; " + old_cookie)
        for header in both_orders:
            self.assert_confirmed(self.wire(CONFIRM_ROUTE, second["attempt"], Cookie=header), second["attempt"])
            self.status(header, grant)
        self.assertEqual(self.boot(old_cookie), b"")
        self.conversation, self.cookie, self.editor_grant = grant, jar_cookie, None
        self.synthetic = text._Synthetic()
        self.addCleanup(self.synthetic.close)
        provider = LoopbackMobileTextProvider("fixed-fixture", self.synthetic.server_port, enabled=True, timeout_seconds=4)
        self.channel = open_enrolled_text_channel(enabled=True, confirmed=True, owner=self.owner, local_model=provider)
        self.assertIsNotNone(self.channel)
        self.addCleanup(self.channel.close)
        op, prompt = str(uuid4()), "Synthetic recovery: only this current turn reaches the selected thread."
        self.assertEqual(self.text_wire(REPLY_ROUTE, {}), b"")  # not inherited
        self.activate()
        self.assertEqual(self.text_wire(REPLY_ROUTE, {}, Cookie=old_cookie), b"")
        sent = self.state(self.text_wire(SEND_ROUTE, {"operation_id": op, "text": prompt}, Cookie=both_orders[0]))
        self.assertEqual(sent, {"state": "pending", "operation_id": op})
        self.assertTrue(self.synthetic.begin.wait(2))
        self.synthetic.finish.set()
        self.cookie = both_orders[1]
        self.assertEqual(self.wait_result(op), {"state":"complete", "operation_id":op, "text":text._ANSWER})
        self.assertEqual(self.tasks(), [(op, self.selected["id"], "complete", 1, prompt)])
        self.assertEqual(len(self.synthetic.requests), 1)
        messages = self.synthetic.requests[0][1]["messages"]
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        self.assertEqual(messages[-1], {"role": "user", "content": prompt})

    def test_native_same_cookie_gate_before_after_ttl_and_positive_without_old_cookie(self):
        first, old = self.fresh()
        candidate = self.pairer._candidate
        self.wall[0] = candidate.pending_until + 1
        not_abandoned_yet = self.wire(CONFIRM_ROUTE, first["attempt"], Cookie=old)
        self.assertEqual(not_abandoned_yet, b"")
        self.assertIsNone(self.pairer.new_invitation(confirmed=True))
        self.assertTrue(self.pairer.abandon_provisional(candidate, confirmed=True))
        self.wall[0] += _RECOVERY_SECONDS + 1
        invite = self.pairer.new_invitation(confirmed=True)
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, Cookie=old), b"")
        self.assertIsNone(self.pairer.pending_comparison())
        second = self.compare(invite.secret)
        new = self.receive(self.wire(REDEEM_ROUTE, second["claim"]), second["attempt"])
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, second["attempt"], Cookie=old + "; " + new), second["attempt"])

    def test_wrong_cert_or_origin_or_cookie_does_not_burn_fresh_invitation(self):
        first, old = self.fresh()
        self.assertTrue(self.pairer.abandon_provisional(self.pairer._candidate, confirmed=True))
        stale_invite = self.pairer.new_invitation(confirmed=True)
        invite = self.pairer.new_invitation(confirmed=True)
        self.assertEqual(self.wire(CLAIM_ROUTE, stale_invite.secret, Cookie=old), b"")
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, Cookie=old, client=self.probe), b"")
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, Cookie=old, Origin="https://other.invalid"), b"")
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, Cookie=old, **{"Sec-Fetch-Site":"cross-site"}), b"")
        wrong = ENROLLED_COOKIE + "-a-" + "e" * 32 + "=" + "v" * 43
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, Cookie=wrong), b"")
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, Cookie=old+"; "+old), b"")
        self.assertIsNone(self.pairer.pending_comparison())
        second = self.compare(invite.secret, headers={"Cookie":old})
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, Cookie=old), b"")
        self.assertEqual(self.wire(REDEEM_ROUTE, second["claim"], Cookie=wrong), b"")
        self.assertEqual(self.wire(REDEEM_ROUTE, second["claim"], Cookie=old, client=self.probe), b"")
        new = self.receive(self.wire(REDEEM_ROUTE, second["claim"], Cookie=old), second["attempt"])
        self.assertEqual(self.wire(REDEEM_ROUTE, second["claim"], Cookie=old), b"")
        self.assertEqual(self.wire(CONFIRM_ROUTE, first["attempt"], Cookie=new), b"")
        self.assertEqual(self.wire(CONFIRM_ROUTE, second["attempt"], Cookie=old), b"")
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, second["attempt"], Cookie=new+"; "+old), second["attempt"])

    def test_commit_busy_cannot_offer_any_cookie_or_create_abandonment(self):
        challenge = self.approved()
        attempts, errors = [], []
        actual_write, actual_tx = _PairingRelease.write_once, self.pairer._tx

        def record(release, response, witness, **kwargs):
            attempts.append(release.target)
            return actual_write(release, response, witness, **kwargs)

        @contextmanager
        def record_error(*args, **kwargs):
            try:
                with actual_tx(*args, **kwargs) as value:
                    yield value
            except sqlite3.OperationalError as error:
                errors.append(error.sqlite_errorcode)
                raise

        with closing(sqlite3.connect(self.sessions._path.as_uri() + "?mode=ro", uri=True,
                                      timeout=0, isolation_level=None)) as reader:
            self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone(), ("delete",))
            reader.execute("BEGIN")
            reader.execute("SELECT pending_until FROM mobile_enrolled_binding").fetchone()
            with patch.object(_PairingRelease, "write_once", record), patch.object(self.pairer, "_tx", record_error):
                self.assertEqual(self.wire(REDEEM_ROUTE, challenge), b"")
            reader.rollback()
        self.assertEqual(errors, [sqlite3.SQLITE_BUSY])
        self.assertEqual(attempts, [])
        self.assertEqual(self.candidate(), ((None, None, None), 0))
        self.assertEqual(self.abandoned(), [])
        self.assertIsNone(self.pairer._candidate)
        self.assertFalse(self.listener_handle.latest().candidate_committed)
        self.fresh()

    def test_lost_first_header_preserves_only_abandonable_candidate(self):
        challenge = self.approved()
        offers = []
        original = _PairingRelease.write_once

        def first_header_missing(release, reply, witness, **kwargs):
            if release.target == REDEEM_ROUTE:
                offers.append(self.candidate())
                release.connection.shutdown(socket.SHUT_RDWR)
            return original(release, reply, witness, **kwargs)

        # The forced SHUT_RDWR lets the client see EOF before the
        # server's _serve records its native handoff. Hold that exact
        # interval to prove a stale earlier observation is not an active
        # pairing, then sample the actual REDEEM disposition only after
        # the request worker has finished. No extra network request.
        reply_returned, publish, served = Event(), Event(), Event()
        released = []
        actual_reply, actual_serve = self.pairer._reply, self.listener_handle._serve

        def held_reply(**kwargs):
            result = actual_reply(**kwargs)
            if kwargs["raw_target"] == REDEEM_ROUTE:
                reply_returned.set()
                released.append(publish.wait(3))
            return result

        def observed_serve(raw):
            try:
                return actual_serve(raw)
            finally:
                served.set()

        with patch.object(self.pairer, "_reply", held_reply), patch.object(
                self.listener_handle, "_serve", observed_serve), patch.object(
                _PairingRelease, "write_once", first_header_missing):
            try:
                self.assertEqual(self.wire(REDEEM_ROUTE, challenge), b"")
                self.assertTrue(reply_returned.wait(3), "native reply never completed")
                self.assertEqual(len(offers), 1)
                self.assertEqual(offers[0][1], 0)
                self.assertIsNotNone(offers[0][0][2])
                self.assertEqual(self.candidate(), offers[0])
                self.assertEqual(self.active_rows(), [])
                old = self.listener_handle.latest()
                self.assertEqual(old.target, CLAIM_ROUTE)
                self.assertFalse(old.candidate_committed)
                self.assertFalse(old.pairing_committed)
                self.assertTrue(self.listener_handle._runner.is_alive())
                self.assertFalse(served.is_set())
            finally:
                publish.set()
            self.assertTrue(served.wait(3), "native request worker did not finish")
        self.assertEqual(released, [True])
        self.assertTrue(self.listener_handle._runner.is_alive())
        self.assertEqual(self.listener_handle.latest().target, REDEEM_ROUTE)
        self.assertTrue(self.listener_handle.latest().candidate_committed)
        self.assertFalse(self.listener_handle.latest().pairing_committed)
        self.assertNotEqual(self.listener_handle.latest().handoff, "complete")
        self.assertEqual(self.candidate(), offers[0])
        self.assertEqual(self.active_rows(), [])
        print("ACTUAL_EOF_BEFORE_LATEST no_cookie=1 durable_candidate=1 active_devices=0 prior_claim=1 exact_redeem_after_worker=1", flush=True)
        self.assertEqual(self.wire(REDEEM_ROUTE, challenge), b"")
        self.assertTrue(self.pairer.abandon_provisional(self.pairer._candidate, confirmed=True))
        good, cookie = self.fresh()
        self.assert_confirmed(self.wire(CONFIRM_ROUTE, good["attempt"], Cookie=cookie), good["attempt"])

    @unittest.skipUnless(os.environ.get("DISPLAY"), "actual X11 Tk button")
    def test_native_click_abandon_one_same_browser_and_neutral_budget(self):
        was_collecting = gc.isenabled()
        gc.disable()
        if was_collecting:
            self.addCleanup(gc.enable)
        self.addCleanup(gc.collect)
        root = tk.Tk()
        root.geometry("500x360+32+30")
        root.update()
        self.addCleanup(root.destroy)
        panel = open_native_enrolled_pairing_dialog(enabled=True, parent=root, owner=self.owner,
                                                   listener=self.listener_handle)
        self.addCleanup(panel.destroy)
        _pump(root, panel.winfo_viewable)
        cookies = []
        for index in range(_RECOVERY_BUDGET):
            _click_widget(root, panel._make_invite)
            old_header = {"Cookie": "; ".join(cookies)} if cookies else {}
            claim = self.compare(panel._invite.get(), headers=old_header, approve=False)
            _pump(root, lambda: panel._desktop_code.get().endswith(claim["code"]))
            panel._phone_code.set(claim["code"])
            _click_widget(root, panel._approve)
            offered = self.wire(REDEEM_ROUTE, claim["claim"], **old_header)
            cookies.append(self.receive(offered, claim["attempt"]))
            if index == 0:
                self.wall[0] = self.candidate()[0][2] + 1
                _pump(root, lambda: "本次配对已失效" in panel._state.get())
            _pump(root, panel._abandon.winfo_viewable)
            _click_widget(root, panel._abandon)
            self.assertIn("已放弃这次未完成配对", panel._notice.get())
            self.assertEqual(panel._invite.get(), "")
            self.assertEqual(self.candidate(), ((None, None, None), 0))
            self.assertEqual(len(self.abandoned()), index + 1)
        self.assertIn("达到尝试上限", panel._state.get())
        self.assertTrue(panel._make_invite.instate(["disabled"]))
        self.assertNotIn("生成新的邀请码", panel._notice.get())
        self.assertIsNone(self.pairer.new_invitation(confirmed=True))
        self.assertEqual(self.active_rows(), [])


    def _epoch_withdraws_after_committed_candidate(self, side):
        challenge = self.approved()
        revoke, sends = [], []
        actual_take, actual_write = self.pairer._take, _PairingRelease.write_once

        @contextmanager
        def pause_before_final(connection, proof, phase):
            if phase is Phase.FINALIZATION:
                binding, sessions = self.candidate()
                self.assertIsNotNone(binding[2])
                self.assertEqual(sessions, 0)
                revoke.append(self.native_revoke(side))
            with actual_take(connection, proof, phase) as value:
                yield value

        def attempted(release, reply, witness, **kwargs):
            sends.append(release.target)
            return actual_write(release, reply, witness, **kwargs)

        with patch.object(self.pairer, "_take", pause_before_final), patch.object(_PairingRelease, "write_once", attempted):
            self.assertEqual(self.wire(REDEEM_ROUTE, challenge), b"")
        self.assertEqual(revoke, [True])
        self.assertEqual(sends, [])
        self.assertTrue(self.listener_handle.latest().candidate_committed)
        self.assertIsNone(self.pairer.new_invitation(confirmed=True))
        self.assertFalse(self.pairer.abandon_provisional(self.pairer._candidate, confirmed=True))
        self.assertEqual(self.active_rows(), [])
        self.assertTrue(self.listener_handle.close())  # native cleanup may retire an inactive revoked candidate
        self.assertEqual(self.candidate(), ((None, None, None), 0))

    def test_phone_epoch_revocation_before_final_never_writes_cookie(self):
        self._epoch_withdraws_after_committed_candidate("phone")

    def test_desktop_epoch_revocation_before_final_never_writes_cookie(self):
        self._epoch_withdraws_after_committed_candidate("desktop")

    def test_unclean_close_cannot_rebind_abandoned_digest_in_fresh_process(self):
        self.fresh()
        self.assertTrue(self.pairer.abandon_provisional(self.pairer._candidate, confirmed=True))
        self.assertTrue(self.owner.close())
        self.assertEqual(len(self.abandoned()), 1)
        with closing(sqlite3.connect(self.sessions._path.as_uri() + "?mode=ro", uri=True,
                                      timeout=0, isolation_level=None)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT session_digest FROM mobile_enrolled_abandoned").fetchone()
            self.assertFalse(self.listener_handle.close())
            reader.rollback()
        self.assertFalse(self.pairer.close())  # no later false success from an already-closed object
        self.assertEqual(len(self.abandoned()), 1)
        cfg = dict(assets=str(self.assets), phone_dir=str(self.phone_dir), desktop_dir=str(self.desktop_dir),
                   phone_pin=asdict(self.phone_pin), desktop_pin=asdict(self.desktop_pin), db=str(self.sessions._path))
        report = json.loads(check_output([sys.executable, "-BS", "-m", __name__, "--reopen-probe", json.dumps(cfg)],
                                         timeout=8))
        self.assertNotEqual(report["pid"], os.getpid())
        self.assertEqual(report, {"pid":report["pid"], "old_refused":True, "clean_private_has_no_authority":True})
        self.assertEqual(len(self.abandoned()), 1)


class RecoveryDisabled(roots.EnrolledConversationKernel):
    def test_ordinary_default_has_only_legacy_cookie_and_never_records_tombstone(self):
        cookie, _ = self.provisional()
        self.assertEqual(cookie.split("=", 1)[0], ENROLLED_COOKIE)
        self.assertTrue(self.pairer.abandon_provisional(self.pairer._candidate, confirmed=True))
        with closing(sqlite3.connect(self.sessions._path)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='mobile_enrolled_abandoned'").fetchone())
        invite = self.pairer.new_invitation(confirmed=True)
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, Cookie=cookie), b"")
        _, data, fields = decode_complete(self.wire(CLAIM_ROUTE, invite.secret))
        self.assertEqual(set(data), {"claim", "code", "attempt"})
        self.assertNotIn(b"set-cookie", fields)


def _reopen_probe(cfg):
    """Actual separate child recreates trusted fixture profiles, never gets a cookie."""
    from mobile_coordinator_device_proof import DesktopCertificatePin, open_desktop_verifier
    from mobile_enrolled_phone_identity import (EnrolledPhonePin, bind_enrolled_phone_sni,
        open_enrolled_phone_verifier, approve_enrolled_phone_listener)
    from mobile_readonly_protocol import TrustedMobileEndpoint
    from mobile_sessions import MobileSessionStore
    from test_mobile_enrolled_phone_loopback import FixedEnrolledSite

    state = SimpleNamespace(assets=Path(cfg["assets"]))
    phone, desk = EnrolledPhonePin(**cfg["phone_pin"]), DesktopCertificatePin(**cfg["desktop_pin"])
    phone_ctx = FixedEnrolledSite.server(state, "primary", "client")
    assert bind_enrolled_phone_sni(enabled=True, confirmed=True, expected=phone, tls_context=phone_ctx)
    profile = approve_enrolled_phone_listener(enabled=True, confirmed=True, expected=phone,
              tls_context=phone_ctx, desktop_issuer_sha256=FixedEnrolledSite.digest(state, "desk-root"))
    phone_verifier = open_enrolled_phone_verifier(enabled=True, directory=cfg["phone_dir"], listener=profile)
    desk_verifier = open_desktop_verifier(enabled=True, directory=cfg["desktop_dir"], expected=desk,
                                        tls_context=FixedEnrolledSite.server(state, "primary", "desk-root"))
    assert phone_verifier is not None and desk_verifier is not None
    options = dict(enabled=True, confirmed=True, endpoint=TrustedMobileEndpoint(phone.origin), phone_verifier=phone_verifier,
                   phone_listener=profile, desktop_verifier=desk_verifier, recover_abandoned=True)
    path = Path(cfg["db"])
    refused = open_enrolled_pairing(**options, sessions=MobileSessionStore(path, desk.workspace)) is None
    clean = open_enrolled_pairing(**options, sessions=MobileSessionStore(path.with_name("fresh-private.sqlite"), desk.workspace))
    assert clean is not None
    with clean, clean._tx(read_fence=True) as (db, _):
        clean_has_no_authority = (clean._candidate is None and clean._activation is None
            and db.execute("SELECT count(*) FROM mobile_enrolled_abandoned").fetchone() == (0,)
            and db.execute("SELECT count(*) FROM mobile_device").fetchone() == (0,)
            and clean._invite is None)
    print(json.dumps({"pid":os.getpid(), "old_refused":refused, "clean_private_has_no_authority":clean_has_no_authority}))


def load_tests(loader, suite, pattern):
    combined = unittest.TestSuite(Recovery(name) for name in (
        "test_late_actual_cookie_headers_keep_true_b_in_both_orders_and_after_old_ttl",
        "test_native_same_cookie_gate_before_after_ttl_and_positive_without_old_cookie",
        "test_wrong_cert_or_origin_or_cookie_does_not_burn_fresh_invitation",
        "test_commit_busy_cannot_offer_any_cookie_or_create_abandonment",
        "test_lost_first_header_preserves_only_abandonable_candidate",
        "test_native_click_abandon_one_same_browser_and_neutral_budget",
        "test_phone_epoch_revocation_before_final_never_writes_cookie",
        "test_desktop_epoch_revocation_before_final_never_writes_cookie",
        "test_unclean_close_cannot_rebind_abandoned_digest_in_fresh_process",
    ))
    combined.addTest(RecoveryDisabled("test_ordinary_default_has_only_legacy_cookie_and_never_records_tombstone"))
    return combined


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--reopen-probe":
        _reopen_probe(json.loads(sys.argv[2]))
    else:
        unittest.main()
