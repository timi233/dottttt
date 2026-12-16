"""Independent opt-in enrolled CONFIRM acceptance. Synthetic, private Linux only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3
import ssl
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic
from unittest.mock import patch

from evidence.mobile.outbound_tls_preflight import _negotiate
from evidence.mobile.run_enrolled_pairing_provisional_wire import (
    PairFixture, check, decode_complete, fixture_certs, tls_server,
)
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from mobile_enrolled_pairing import ENROLLED_COOKIE
from mobile_enrolled_phone_identity import revoke_phone_certificate
from mobile_enrolled_phone_request import PhoneRequestAction as Action, PhoneRequestPhase as Phase
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import _digest


def _confirm(fixture, cookie, attempt, **options):
    return fixture.post(Action.PAIR_CONFIRM.value, {"attempt": attempt},
                        cookie=f"{ENROLLED_COOKIE}={cookie}", **options)


def _prepare(fixture):
    invite = fixture.pairing.new_invitation(confirmed=True)
    claim = decode_complete(fixture.post(CLAIM_ROUTE, {"invite": invite.secret}))
    check(claim is not None and claim[0] == 200 and set(claim[1]) == {"claim", "code", "attempt"},
          "wire CLAIM did not provide the scoped confirmation identity")
    attempt = claim[1]["attempt"]
    check(type(attempt) is str and re.fullmatch(r"[0-9a-f]{32}", attempt), "invalid synthetic attempt identity")
    display = fixture.pairing.pending_comparison()
    check(display is not None and display.code == claim[1]["code"]
          and fixture.pairing.approve(display, display.code, confirmed=True), "native exact comparison denied")
    result = decode_complete(fixture.post(REDEEM_ROUTE, {"claim": claim[1]["claim"]}))
    check(result is not None and result[:2] == (200, {"state": "provisional", "attempt": attempt}),
          "exact enrolled REDEEM should return only a provisional receipt")
    pair = result[2][b"set-cookie"].decode("ascii").split(";", 1)[0]
    name, sep, cookie = pair.partition("=")
    check(name == ENROLLED_COOKIE and sep and len(cookie) == 43, "isolated provisional cookie missing")
    row = fixture.counts()
    check(row[0] == 0 and row[1] is not None and row[2] == _digest("session", cookie)
          and row[3] is not None and fixture.pairing.selected_phone() is None
          and fixture.pairing.open_joined(confirmed=True) is None, "provisional candidate already active")
    return cookie, attempt, row


def _activated(fixture, cookie, original):
    count, device, digest, pending = fixture.counts()
    check((count, device, digest, pending) == (1, original[1], original[2], None),
          "CONFIRM did not create exactly the original single committed binding")
    receipt = fixture.handle.latest()
    check(receipt is not None and receipt.target == Action.PAIR_CONFIRM.value and receipt.handoff == "complete"
          and receipt.pairing_committed and not receipt.candidate_committed,
          "native receipt did not distinguish completed confirmed handoff from provisional commit")
    check(fixture.pairing.selected_phone() is None and fixture.pairing.open_joined(confirmed=True) is None,
          "standalone pairing listener expanded this milestone into a native CHAT grant")


def _fresh_route_and_identity(fixture):
    cookie, attempt, original = _prepare(fixture)
    reference = fixture.pairing
    gate = reference._gate
    host = reference.endpoint.authority.partition(":")[0]
    alternate_listener = tls_server(fixture.assets, "phone-server", "phone-root")
    _, wrong_context = _negotiate(fixture.right, alternate_listener, host)
    check(wrong_context.version() == "TLSv1.3" and wrong_context.getpeercert(binary_form=True)
          and wrong_context.context is not fixture.tls,
          "independent listener must perform an actual TLS handshake with selected handset")
    check(gate.capture_request(wrong_context, action=Action.PAIR_CONFIRM, deadline=monotonic() + 2) is None,
          "selected phone TLS handshake on another context admitted CONFIRM")
    _, same_context = _negotiate(fixture.right, fixture.tls, host)
    proof = gate.capture_request(same_context, action=Action.PAIR_REDEEM, deadline=monotonic() + 2)
    check(proof is not None and gate.capture_request(same_context, action=Action.PAIR_CONFIRM,
                                                    deadline=monotonic() + 2) is None,
          "a connection already used for the old action minted a fresh CONFIRM proof")

    # Independently valid alt leaf under the same dedicated CA, valid cookie.
    check(_confirm(fixture, cookie, attempt, cert=fixture.wrong) == b"", "another valid handset got a response")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_verify_locations(cafile=fixture.assets / "server.pem")
    try:
        no_cert = _confirm(fixture, cookie, attempt, cert=context)
    except (ssl.SSLError, ConnectionResetError, BrokenPipeError):
        no_cert = b""  # TLS stack may alert in handshake or while reading.
    check(no_cert == b"", "cookie without handset credential was accepted")
    check(fixture.post(Action.PAIR_CONFIRM.value, {"attempt": attempt}) == b"",
          "selected leaf alone bypassed the provisional cookie")
    bad_attempt = "0" * 32 if attempt != "0" * 32 else "1" * 32
    check(_confirm(fixture, cookie, bad_attempt) == b"", "confirmation did not pin the exact original attempt")
    bad_cookie = ("a" if cookie[0] != "a" else "b") + cookie[1:]
    check(_confirm(fixture, bad_cookie, attempt) == b"", "confirmation did not pin the exact original cookie")
    check(fixture.post(CLAIM_ROUTE, {}, cookie=f"{ENROLLED_COOKIE}={cookie}") == b"",
          "CONFIRM credential affected an unrelated pairing label")
    check(fixture.post(Action.PAIR_CONFIRM.value + "?retry=1", {"attempt": attempt}, cookie=f"{ENROLLED_COOKIE}={cookie}") == b"",
          "strict request target was normalized into CONFIRM")
    check(fixture.counts() == original, "negative checks modified the provisional binding")
    result = decode_complete(_confirm(fixture, cookie, attempt))
    check(result is not None and result[:2] == (200, {"state": "paired", "attempt": attempt})
          and b"set-cookie" not in result[2],
          "selected phone's fresh CONFIRM must not silently issue a second credential")
    _activated(fixture, cookie, original)
    check(fixture.post("/api/mobile/chat/bootstrap", {}, cookie=f"{ENROLLED_COOKIE}={cookie}") == b"",
          "pairing-only listener unexpectedly routed a CHAT request")


def _revoked_after_activation_before_egress(fixture):
    cookie, attempt, original = _prepare(fixture)
    pair = fixture.pairing
    real = pair._take
    observed = []

    @contextmanager
    def withdraw_at_final(connection, proof, phase):
        if proof.action is Action.PAIR_CONFIRM and phase is Phase.FINALIZATION:
            check(revoke_phone_certificate(directory=pair._phone._directory, expected=pair._phone._pin,
                                           confirmed=True), "independent durable enrolled phone revoke failed")
            observed.append(True)
        with real(connection, proof, phase) as pending:
            yield pending

    with patch.object(pair, "_take", withdraw_at_final):
        check(_confirm(fixture, cookie, attempt) == b"", "stale enrollment after proof still received CONFIRM")
    receipt = fixture.handle.latest()
    check(observed == [True] and fixture.counts() == (1, original[1], original[2], None)
          and receipt is not None and receipt.target == Action.PAIR_CONFIRM.value
          and receipt.pairing_committed and receipt.handoff == "not_attempted"
          and pair.selected_phone() is None and pair.open_joined(confirmed=True) is None,
          "historical activation was incorrectly reported as a TLS handoff or native grant")
    check(_confirm(fixture, cookie, attempt) == b"", "revoked handset obtained later positive receipt")


def _parallel_confirms(fixture):
    cookie, attempt, original = _prepare(fixture)
    start = Barrier(2)

    def one():
        start.wait(timeout=2)
        return decode_complete(_confirm(fixture, cookie, attempt))

    with ThreadPoolExecutor(max_workers=2) as group:
        submissions = [group.submit(one) for _ in range(2)]
        results = [task.result(timeout=5) for task in submissions]
    check(all(item is not None and item[:2] == (200, {"state": "paired", "attempt": attempt}) for item in results),
          "fresh concurrent exact confirmations did not return the same idempotent receipt")
    check(all(b"set-cookie" not in item[2] for item in results),
          "concurrent confirmation issued a second token")
    _activated(fixture, cookie, original)


def _confirm_sqlite_busy(fixture):
    cookie, attempt, original = _prepare(fixture)
    pair = fixture.pairing
    take, active, transaction = pair._take, pair._active, pair._tx
    observed, refused = [], []
    with closing(sqlite3.connect(fixture.path.as_uri() + "?mode=ro", uri=True, timeout=0,
                                  isolation_level=None, check_same_thread=False)) as reader:
        check(reader.execute("PRAGMA journal_mode").fetchone() == ("delete",), "rollback journal required")

        @contextmanager
        def hold_read(connection, proof, phase):
            if proof.action is Action.PAIR_CONFIRM and phase is Phase.MUTATION:
                reader.execute("BEGIN")
                check(reader.execute("SELECT count(*) FROM mobile_device").fetchone() == (0,), "reader activated")
            with take(connection, proof, phase) as current:
                yield current

        def observe_staged(db):
            if reader.in_transaction and db.execute("SELECT count(*) FROM main.mobile_device").fetchone() == (1,):
                observed.append((db.execute("SELECT pending_until FROM main.mobile_enrolled_binding").fetchone(),
                                 reader.execute("SELECT count(*) FROM mobile_device").fetchone()))
            return active(db)

        @contextmanager
        def watch_real_commit(*args, **kwargs):
            try:
                with transaction(*args, **kwargs) as context:
                    yield context
            except sqlite3.Error as exc:
                if reader.in_transaction:
                    refused.append(exc.sqlite_errorcode)
                raise

        with patch.object(pair, "_take", hold_read), patch.object(pair, "_active", observe_staged),              patch.object(pair, "_tx", watch_real_commit):
            check(_confirm(fixture, cookie, attempt) == b"", "actual SQLite refusal exposed a paired response")
        check(reader.in_transaction and observed == [((None,), (0,))] and refused == [sqlite3.SQLITE_BUSY],
              "actual SQLite reader did not witness unpublished staged final activation")
        reader.rollback()
    check(fixture.counts() == original and pair.selected_phone() is None and pair.open_joined(confirmed=True) is None,
          "failed confirmation committed or mutated the original provisional credential")
    receipt = fixture.handle.latest()
    check(receipt is not None and receipt.target == Action.PAIR_CONFIRM.value
          and not receipt.pairing_committed and receipt.handoff == "not_attempted",
          "native receipt counted failed mutation as durable")
    retried = decode_complete(_confirm(fixture, cookie, attempt))
    check(retried is not None and retried[:2] == (200, {"state": "paired", "attempt": attempt}),
          "exact fresh retry after proven rollback did not commit original candidate")
    _activated(fixture, cookie, original)


def verify():
    check(_isolated(), "independent CONFIRM only in private synthetic loopback namespace")
    with TemporaryDirectory(prefix="dot-enrolled-confirm-independent-") as directory:
        root = Path(directory)
        assets = root / "certs"
        assets.mkdir(mode=0o700)
        fixture_certs(assets)
        for case in (_fresh_route_and_identity, _revoked_after_activation_before_egress, _parallel_confirms, _confirm_sqlite_busy):
            current = root / case.__name__
            current.mkdir(mode=0o700)
            with ExitStack() as stack:
                fixture = PairFixture(stack, assets, current, "success")
                case(fixture)
                check(fixture.handle.close(), "native fixture listener failed exact retirement")
                check(fixture.counts() == (0, None, None, None), "fixture left credentials after retirement")
            print(json.dumps({"case": case.__name__, "passed": True}), flush=True)
    print(json.dumps({"physical_phone_verified": False, "registered_devices_used": False,
                      "production_deployed": False}), flush=True)


if __name__ == "__main__":
    verify()
