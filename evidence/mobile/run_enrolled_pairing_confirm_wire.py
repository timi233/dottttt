"""Independent Linux kernel-wire acceptance for explicit enrolled pairing confirmation.

Reuses the prior synthetic TLS and durable pairing fixture, then runs fresh
actual loopback TLS request(s) for production CONFIRM. Tests provide only
scheduling and socket-fault injection; no authorization or database patch.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import json
from pathlib import Path
import re
from secrets import token_urlsafe
import socket
import sqlite3
import ssl
from tempfile import TemporaryDirectory
from threading import Barrier, Event, current_thread
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

from evidence.mobile.run_enrolled_pairing_provisional_wire import (
    PairFixture, check, decode_complete, fixture_certs,
)
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from mobile_coordinator_device_proof import revoke_desktop_certificate
from mobile_enrolled_pairing import ENROLLED_COOKIE
from mobile_enrolled_phone_identity import revoke_phone_certificate
from mobile_enrolled_phone_request import PhoneRequestAction, PhoneRequestPhase as Phase
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import _digest

CONFIRM = "/api/mobile/pair/confirm"
_ATTEMPT = re.compile(r"[a-f0-9]{32}")


class ConfirmFixture(PairFixture):
    def __init__(self, stack, assets, tmp, mode):
        super().__init__(stack, assets, tmp, mode)
        self.tmp = tmp
        self.insert_calls = 0

    def prepare_confirm(self):
        invite = self.pairing.new_invitation(confirmed=True)
        check(invite is not None, "owner invitation missing")
        posted = decode_complete(self.post(CLAIM_ROUTE, {"invite": invite.secret}))
        check(posted is not None and posted[0] == 200, "genuine local enrolled claim missing")
        attempt = posted[1].get("attempt")
        check(type(attempt) is str and _ATTEMPT.fullmatch(attempt), "missing opaque enrolled attempt")
        shown = self.pairing.pending_comparison()
        check(shown is not None and shown.code == posted[1]["code"]
              and self.pairing.approve(shown, shown.code, confirmed=True), "native exact comparison not approved")
        offered = decode_complete(self.post(REDEEM_ROUTE, {"claim": posted[1]["claim"]}))
        check(offered is not None and offered[:2] == (200, {"state": "provisional", "attempt": attempt}),
              "redeem did not return exact provisional attempt")
        raw_cookie = offered[2].get(b"set-cookie", b"")
        match = re.fullmatch(ENROLLED_COOKIE.encode()
            + rb"=([A-Za-z0-9_-]{43}); Path=/; Secure; HttpOnly; SameSite=Strict", raw_cookie)
        check(match is not None, "provisional cookie missing exact attributes")
        self.attempt, self.secret = attempt, match[1].decode("ascii")
        self.candidate = self.counts()
        check(self.candidate[0] == 0 and type(self.candidate[1]) is str
              and self.candidate[2] == _digest("session", self.secret)
              and type(self.candidate[3]) is int and not self.active_rows()
              and self.pairing.selected_phone() is None and self.pairing.open_joined(confirmed=True) is None,
              "provisional candidate was active without explicit confirm")

    def active_rows(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            return db.execute("SELECT * FROM mobile_device ORDER BY device_id").fetchall()

    def active_exact(self):
        rows = self.active_rows()
        check(len(rows) == 1 and rows[0][:2] == self.candidate[1:3],
              "activation row not committed for the exact provisional digest")
        check(self.counts() == (1, self.candidate[1], self.candidate[2], None),
              "activation did not atomically replace the exact provisional marker")
        return rows

    def confirm(self, *, attempt=None, secret=None, cert=None):
        return self.post(CONFIRM, {"attempt": attempt if attempt is not None else self.attempt},
                         cert=cert, cookie=f"{ENROLLED_COOKIE}={secret if secret is not None else self.secret}")

    def paired(self, response):
        parsed = decode_complete(response)
        check(parsed is not None and parsed[:2] == (200, {"state": "paired", "attempt": self.attempt})
              and b"set-cookie" not in parsed[2], "confirmed response did not use exact committed attempt")

    def latest(self, *, handoff, committed):
        deadline = monotonic() + 1.0
        while monotonic() < deadline:
            receipt = self.handle.latest()
            if (receipt is not None and receipt.target == CONFIRM and receipt.handoff == handoff
                    and receipt.pairing_committed is committed):
                check(receipt.candidate_committed is False, "confirm misreported a separate candidate commit")
                return
            sleep(.005)
        check(False, "native receipt did not separate TLS handoff and committed pairing")

    def observe_active_inserts(self, stack):
        actual_tx = self.pairing._tx

        @contextmanager
        def observed_tx(*args, **kwargs):
            with actual_tx(*args, **kwargs) as value:
                db, _ = value
                def authorizer(action, arg, _column, schema, _source):
                    if action == sqlite3.SQLITE_INSERT and arg == "mobile_device" and schema == "main":
                        self.insert_calls += 1
                    return sqlite3.SQLITE_OK
                db.set_authorizer(authorizer)
                yield value

        # Observe compilation of actual INSERT operations. Never changes the DB
        # or authorizes denied application requests; commit proved independently.
        stack.enter_context(patch.object(self.pairing, "_tx", observed_tx))

    def retire_registry(self, name):
        if name == "handset":
            return revoke_phone_certificate(directory=self.tmp / "handset",
                       expected=self.pairing._phone_pin, confirmed=True)
        return revoke_desktop_certificate(directory=self.tmp / "desktop",
                   expected=self.pairing._desktop_pin, confirmed=True)


def receipt_lost(fixture):
    original = ssl.SSLSocket.send
    messages = []
    errors = []

    def cut(sock, data, *args, **kwargs):
        if not sock.server_side or sock.context is not fixture.tls or b'"state":"paired"' not in bytes(data):
            return original(sock, data, *args, **kwargs)
        try:
            check(not messages and sock.gettimeout() == 0.0, "confirm output waited or retried")
            # A fresh file connection establishes that activation COMMIT is
            # durable before the first potential output byte. Actual TLS write
            # is then cut; there is no fixture-provided success or receipt.
            messages.extend(fixture.active_exact())
            sock.shutdown(socket.SHUT_RDWR)
        except BaseException as problem:
            errors.append(type(problem).__name__)
            raise
        return original(sock, data, *args, **kwargs)

    with patch.object(ssl.SSLSocket, "send", cut):
        check(fixture.confirm() == b"", "actual CONFIRM loss unexpectedly delivered success")
        fixture.latest(handoff="unconfirmed", committed=True)
    check(not errors and len(messages) == 1 and fixture.active_exact() == messages
          and fixture.insert_calls == 1, "post-COMMIT socket fault boundary absent")
    check(fixture.confirm(attempt=uuid4().hex) == b""
          and fixture.confirm(cert=fixture.wrong) == b"", "wrong attempt or leaf recovered lost receipt")
    fixture.paired(fixture.confirm())
    fixture.latest(handoff="complete", committed=True)
    check(fixture.active_exact() == messages and fixture.insert_calls == 1,
          "receipt recovery created or extended a grant")


def duplicate(fixture):
    # Both literal local TCP connections are actually established before
    # allowing either TLS handshake to start (the worker itself is serial).
    rendezvous = Barrier(2)
    held = []
    initial = socket.create_connection

    def connect(address, *args, **kwargs):
        conn = initial(address, *args, **kwargs)
        if address == ("127.0.0.1", fixture.port) and current_thread().name.startswith("dot-confirm-qa"):
            try:
                held.append(1)
                rendezvous.wait(timeout=1.5)
            except BaseException:
                conn.close()
                raise
        return conn

    check(fixture.confirm(attempt=uuid4().hex) == b"" and fixture.confirm(secret=token_urlsafe(32)) == b""
          and fixture.confirm(cert=fixture.wrong) == b"" and fixture.counts() == fixture.candidate
          and fixture.insert_calls == 0, "incorrect pending identity, cookie or attempt consumed candidate")
    with patch.object(socket, "create_connection", connect), \
         ThreadPoolExecutor(2, thread_name_prefix="dot-confirm-qa") as pool:
        calls = [pool.submit(fixture.confirm) for _ in range(2)]
        for call in calls:
            fixture.paired(call.result(timeout=4))
    fixture.latest(handoff="complete", committed=True)
    once = fixture.active_exact()
    check(len(held) == 2 and fixture.insert_calls == 1,
          "overlapping exact requests did not produce one durable INSERT")
    check(fixture.confirm(secret=token_urlsafe(32)) == b"" and fixture.active_rows() == once,
          "bad cookie affected exact active grant")
    fixture.paired(fixture.confirm())
    check(fixture.active_rows() == once and fixture.insert_calls == 1,
          "exact duplicate disappeared, changed grant TTL or activated again")


def revoke_at(fixture, stage, registry):
    entered, proceed = Event(), Event()
    hits = 0
    actual_take = fixture.pairing._take

    @contextmanager
    def pause(connection, proof, phase):
        nonlocal hits
        if proof.action.value == CONFIRM and phase is stage:
            hits += 1
            entered.set()
            check(proceed.wait(timeout=1.75), "reviewed external revoke schedule exceeded time budget")
        with actual_take(connection, proof, phase) as take:
            yield take

    with patch.object(fixture.pairing, "_take", pause), ThreadPoolExecutor(1) as pool:
        future = pool.submit(fixture.confirm)
        had_commit = stage is Phase.FINALIZATION
        try:
            check(entered.wait(timeout=1.75), "fresh real TLS request never reached intended authorization phase")
            if had_commit:
                fixture.active_exact()
            else:
                check(fixture.counts() == fixture.candidate and not fixture.active_rows(),
                      "activation occurred before the mutation phase")
            check(fixture.retire_registry(registry) is True, "independent registry revoke did not truly commit")
        finally:
            proceed.set()
        check(future.result(timeout=3) == b"", "revoked enrollment received a stale CONFIRM success")
    fixture.latest(handoff="not_attempted", committed=had_commit)
    check(hits == 1 and fixture.insert_calls == int(had_commit)
          and fixture.confirm() == b"" and fixture.pairing.selected_phone() is None
          and fixture.pairing.open_joined(confirmed=True) is None,
          "retired certificate epoch replayed or retained native authority")


def verify():
    check(_isolated(), "sealed Linux private namespace required before synthetic keys or sockets")
    check(PhoneRequestAction.PAIR_CONFIRM.value == CONFIRM, "product explicit pairing action not available")
    modes = {
        "confirm_lost_response_after_commit": receipt_lost,
        "two_overlapping_exact_tls_confirmations": duplicate,
        "handset_revoked_before_mutation": lambda f: revoke_at(f, Phase.MUTATION, "handset"),
        "desktop_revoked_before_final_handoff": lambda f: revoke_at(f, Phase.FINALIZATION, "desktop"),
    }
    with TemporaryDirectory(prefix="dot-enrolled-confirm-wire-") as directory:
        root = Path(directory)
        assets = root / "certs"
        assets.mkdir(mode=0o700)
        fixture_certs(assets)
        for mode, validate in modes.items():
            tmp = root / mode
            tmp.mkdir(mode=0o700)
            with ExitStack() as stack:
                fixture = ConfirmFixture(stack, assets, tmp, mode)
                fixture.prepare_confirm()
                fixture.observe_active_inserts(stack)
                validate(fixture)
                check(fixture.post("/api/mobile/chat/bootstrap", {},
                                   cookie=f"{ENROLLED_COOKIE}={fixture.secret}") == b"",
                      "isolated pairing-only listener exposed chat")
                check(fixture.handle.close() is True and fixture.counts() == (0, None, None, None),
                      "close did not clear exact binding and device")
            print(json.dumps({"case": mode, "passed": True}, sort_keys=True), flush=True)
    print(json.dumps(dict(
        durable_confirm_recovered_after_actual_pre_tls_handoff_loss=True,
        simultaneous_socket_requests_one_activation=True,
        committed_revocation_wins_before_new_mutation_or_response=True,
        wrong_attempt_cookie_and_leaf_denied=True, chat_listener_verified=False,
        physical_phone_verified=False, release_approved=False,
    ), sort_keys=True), flush=True)


if __name__ == "__main__":
    verify()
