"""Explicit Linux loopback endpoint for a provisional enrolled-phone pairing.

Own an already listening, independently reviewed kernel loopback socket and
dedicated TLS contexts. No DNS lookup, bind, credentials, default wiring, or
trust fallback. Fixed pairing assets need separate confirmed opt-in and
the same enrolled handset; absent by default. HTTP responses
are local handoffs, not remote receipts. REDEEM prepares only; a separate
CONFIRM can commit an exact session. Optional native scope review permits
metadata-only enrolled bootstrap. A separate native permission can enable
one original text turn. Separate native opt-in and reviewed read grant can
enable direct bounded history; no intermediary, attachments, tools or stock
authority. Use an isolated profile, exclusively
controlled context/socket and private rollback-protected native stores.
"""
from dataclasses import dataclass
import os
from select import select
from socket import SHUT_RDWR
import ssl
import sys
from threading import Event, Lock, Thread, current_thread
from time import monotonic
from types import MappingProxyType

from mobile_coordinator_service import _wire
from mobile_enrolled_pairing import (
    CONFIRM_ROUTE, ENROLLED_BOOTSTRAP_ROUTE, ENROLLED_HISTORY_BOOTSTRAP_ROUTE, ENROLLED_HISTORY_READ_ROUTE,
    _EnrolledPairing,
)
from mobile_enrolled_pairing_assets import MAX_ASSET_WIRE, _allows_asset, _load_pairing_assets
from mobile_enrolled_phone_identity import _exact_phone_sni
from mobile_enrolled_phone_loopback import _socket_snapshot, verify_enrolled_loopback_endpoint
from mobile_enrolled_phone_joined import _REFUSED
from mobile_enrolled_phone_request import (
    ENROLLED_TEXT_REQUEST_LIMIT, PhoneRequestAction as Action, PhoneRequestEpoch, PhoneRequestPhase as Phase,
)
from mobile_first_party_host import _read_request
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE, MobileWireReply


_SEND, _REPLY = Action.ENROLLED_SEND.value, Action.ENROLLED_REPLY.value
_LIMITS = MappingProxyType({CLAIM_ROUTE: 128, REDEEM_ROUTE: 128, CONFIRM_ROUTE: 128,
                            ENROLLED_BOOTSTRAP_ROUTE: 2, _SEND: ENROLLED_TEXT_REQUEST_LIMIT, _REPLY: 128})
_HISTORY_ROUTES = frozenset((ENROLLED_HISTORY_BOOTSTRAP_ROUTE, ENROLLED_HISTORY_READ_ROUTE))
_HISTORY_LIMITS = MappingProxyType({**_LIMITS, **dict.fromkeys(_HISTORY_ROUTES, 2)})
# Strict UTF-8 JSON: <=6 rows of <=512 code points (<=2048 bytes each)
# plus metadata and HTTP headers. Single bounded nonblocking egress, not a
# widened cap for any old route or an automatic chunk/retry mechanism.
_MAX_HISTORY_WIRE = 16 * 1024
_NO_ASSETS = MappingProxyType({})
_READ_SECONDS = 3.0
_MAX_WIRE = 2048
_LOOPBACK = "127.0.0.1"


@dataclass(frozen=True, slots=True)
class EnrolledPairingHandoff:
    """Latest native observation; no secret, identity, or remote receipt."""
    target: str
    handoff: str  # not_attempted | unconfirmed | complete
    candidate_committed: bool
    pairing_committed: bool = False  # historical exact activation, not remote delivery or liveness


class _PairingRelease:
    def __init__(self, owner, connection, *, target, deadline):
        self.owner, self.connection, self.target, self.deadline = owner, connection, target, deadline
        self.attempted = self.complete = self.candidate_committed = self.pairing_committed = False

    def write_once(self, reply, witness, *, scope=None, text_permission=None, history_permission=None):
        if self.attempted or type(reply) is not MobileWireReply or reply.status != 200:
            return False
        asset = self.owner._assets.get(self.target)
        if asset is not None and (reply is not asset.reply or scope is not None or text_permission is not None
                                  or history_permission is not None):
            return False
        packet = _wire(reply)
        limit = (MAX_ASSET_WIRE if asset is not None else 9_000 if self.target in (_SEND, _REPLY)
                 else _MAX_HISTORY_WIRE if self.target == ENROLLED_HISTORY_READ_ROUTE else _MAX_WIRE)
        if not 1 <= len(packet) <= limit or not self.owner._lock.acquire(False):
            return False
        try:
            conn = self.connection
            if (not self.owner._current() or self.owner._peer is not conn or type(conn) is not ssl.SSLSocket
                    or conn.context is not self.owner._tls or conn.gettimeout() != 0.0
                    or conn.getsockname() != (_LOOPBACK, self.owner._port) or monotonic() >= self.deadline
                    or type(witness) is not PhoneRequestEpoch or not witness.live_for(self.owner._pairing._phone)
                    or witness._proof.action.value != self.target):
                return False
            if self.target in _HISTORY_ROUTES:
                native = self.owner._pairing._scope_owner
                if (not self.owner._history_enabled or native is None or text_permission is not None
                        or not native._release_history_current(history_permission)
                        or history_permission._scope is not scope):
                    return False
            elif history_permission is not None:
                return False
            elif self.target in (_SEND, _REPLY):
                native = self.owner._pairing._text_channel
                if (native is None or text_permission is None or text_permission.scope is not scope
                        or not native._release_current(text_permission)):
                    return False
            elif self.target == ENROLLED_BOOTSTRAP_ROUTE:
                native = self.owner._pairing._scope_owner
                if native is None or text_permission is not None or not native._release_current(scope):
                    return False
            elif scope is not None or text_permission is not None:
                return False
            self.attempted = True
            # Exactly one nonblocking call while the final enrollment and
            # pairing reservation is live. Do not retry partial/WANT/error.
            self.complete = conn.send(packet) == len(packet)
            return self.complete
        except (ValueError, OSError):
            return False
        finally:
            self.owner._lock.release()


class _EnrolledPairingListener:
    def __init__(self, listener, pairing, port, identity, assets=_NO_ASSETS, *, history_confirmed=False):
        self._listener, self._pairing, self._port, self._identity = listener, pairing, port, identity
        self._endpoint, self._tls = pairing.endpoint, pairing._phone._tls
        self._assets = assets
        self._history_enabled = history_confirmed is True
        self._limits = _HISTORY_LIMITS if self._history_enabled else _LIMITS
        self._sni = self._tls.sni_callback
        self._pid, self._lock, self._stop = os.getpid(), Lock(), Event()
        self._peer = self._latest = None
        self._runner = Thread(target=self._run, name="dot-enrolled-pairing-loopback", daemon=True)

    def _current(self):
        try:
            return (os.getpid() == self._pid and not self._stop.is_set() and self._tls.sni_callback is self._sni
                    and _exact_phone_sni(self._pairing._listener)
                    and _socket_snapshot(self._listener, self._port) == self._identity)
        except (OSError, TypeError, ValueError):
            return False

    def pairing_page(self):
        """Canonical path from this live preflight, never a user URL or invite."""
        action = Action.ENROLLED_PAIR_PAGE
        asset = self._assets.get(action.value)
        if (asset is None or asset.action is not action or not self._current()
                or self._endpoint is not self._pairing.endpoint
                or self._endpoint.origin != self._pairing._phone_pin.origin):
            return None
        return self._endpoint.origin + action.value

    def latest(self):
        """Read the latest native disposition. Never served on the network."""
        if os.getpid() != self._pid:
            return None
        with self._lock:
            return self._latest

    def _run(self):
        # One accepted request at a time; no queues or parallel peer auth.
        try:
            while self._current():
                ready, _, _ = select((self._listener,), (), (), .1)
                if not ready:
                    continue
                raw, peer = self._listener.accept()
                try:
                    if peer[0] == _LOOPBACK:
                        self._serve(raw)
                finally:
                    raw.close()
        except (OSError, ValueError):
            return

    def _serve(self, raw):
        conn = raw
        try:
            deadline = monotonic() + _READ_SECONDS
            with self._lock:
                if not self._current() or raw.getsockname() != (_LOOPBACK, self._port):
                    return
                conn = self._tls.wrap_socket(raw, server_side=True, do_handshake_on_connect=False)
                self._peer = conn
            conn.settimeout(max(.001, deadline - monotonic()))
            conn.do_handshake()
            parsed = _read_request(conn, self._endpoint, deadline, self._limits, get_targets=self._assets)
            if parsed is None:
                return
            method, target, headers, body = parsed
            if method == "GET":
                self._serve_asset(conn, target, headers, deadline)
                return
            if method != "POST" or target not in self._limits:
                return
            conn.setblocking(False)  # No socket wait is possible in the durable take.
            release = _PairingRelease(self, conn, target=target, deadline=deadline)
            try:
                channel = self._pairing._text_channel if target in (_SEND, _REPLY) else None
                native_reply = self._pairing._reply if channel is None or channel._relay is None else channel._wire_take
                result = native_reply(received_on=self._endpoint, connection=conn, deadline=deadline,
                                      method=method, raw_target=target, headers=headers, body=body, release=release)
            finally:
                if target == _SEND and self._pairing._text_channel is not None:
                    self._pairing._text_channel._dispatch_due()
            located = "complete" if release.complete else "unconfirmed" if release.attempted else "not_attempted"
            with self._lock:
                self._latest = EnrolledPairingHandoff(
                    target, located, bool(release.candidate_committed or
                                          (release.complete and target == REDEEM_ROUTE and result.status == 200)),
                    release.pairing_committed)
            # Never fall back to another response, including after failed SQL
            # commit following a full, already queued *provisional* packet.
        except (OSError, TypeError, ValueError, RuntimeError):
            pass
        finally:
            conn.close()  # No TLS unwrap/retry which could flush a pending application record.
            with self._lock:
                if self._peer is conn:
                    self._peer = None

    def _serve_asset(self, conn, target, headers, deadline):
        pairing = self._pairing
        asset = self._assets.get(target)
        if asset is None or not _allows_asset(asset, self._endpoint, headers):
            return
        conn.setblocking(False)
        try:
            proof = pairing._gate.capture_request(conn, action=asset.action,
                                                  same_principal=pairing._principal, deadline=deadline)
        except _REFUSED:
            return
        if proof is None or not pairing._lock.acquire(False):
            return
        try:
            if pairing._closed or pairing._transport is not self:
                return
            # Both phases reserve the same committed roles as the POST leg,
            # but read only. No cookie, invitation, app row or session needed.
            release = _PairingRelease(self, conn, target=target, deadline=deadline)
            for phase in (Phase.MUTATION, Phase.FINALIZATION):
                with pairing._take(conn, proof, phase) as (_, _, witness):
                    if phase is Phase.FINALIZATION:
                        release.write_once(asset.reply, witness)
        except _REFUSED:
            pass
        finally:
            pairing._lock.release()

    def close(self):
        """Refuse further handoffs; return True only after durable local cleanup."""
        if os.getpid() != self._pid or current_thread() is self._runner:
            return False
        with self._lock:
            self._stop.set()
            if self._peer is not None:
                try:
                    self._peer.shutdown(SHUT_RDWR)
                except OSError:
                    pass
            self._listener.close()
        self._runner.join(_READ_SECONDS + 1)
        return not self._runner.is_alive() and self._pairing.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def open_enrolled_pairing_listener(*, enabled=False, confirmed=False, listener=None, pairing=None, fixed_port=None,
                                  trusted_name_binding=None, probe_tls=None, expected_server_leaf_sha256=None,
                                  expected_server_issuer_sha256=None, presenter_confirmed=False,
                                  readiness_confirmed=False, history_confirmed=False):
    """Transfer exclusive control of preflighted listener and unused pairing.

    Before positive preflight, refusal leaves the supplied listener untouched.
    Once the native pairing attaches, start failure also closes the transferred
    assets. No native TLS assets or socket are created here. The fixed
    reviewed static assets require presenter_confirmed=True; a separate
    readiness_confirmed=True enables just the explicit metadata check, never
    SEND or automatic scope sharing. history_confirmed=True enables only the
    direct history protocol; native owner separately reviews exact text.
    Presenter assets are optional, and independent of the metadata check.
    """
    if (enabled is not True or confirmed is not True or type(presenter_confirmed) is not bool
            or type(readiness_confirmed) is not bool or type(history_confirmed) is not bool
            or (readiness_confirmed and not presenter_confirmed)
            or sys.platform != "linux"
            or type(pairing) is not _EnrolledPairing or pairing._pid != os.getpid()
            or not _exact_phone_sni(pairing._listener)):
        return None
    if not verify_enrolled_loopback_endpoint(
            enabled=True, confirmed=True, listener=listener, endpoint=pairing.endpoint, phone=pairing._listener,
            fixed_port=fixed_port, trusted_name_binding=trusted_name_binding, desktop_tls=pairing._desktop._tls,
            probe_tls=probe_tls, expected_server_leaf_sha256=expected_server_leaf_sha256,
            expected_server_issuer_sha256=expected_server_issuer_sha256):
        return None
    try:
        identity = _socket_snapshot(listener, fixed_port)
        if identity is None:
            return None
        if presenter_confirmed and history_confirmed:
            assets = _load_pairing_assets(pairing.endpoint, readiness_confirmed=readiness_confirmed,
                                          history_confirmed=True)
        else:
            assets = (_load_pairing_assets(pairing.endpoint, readiness_confirmed=True) if readiness_confirmed
                      else _load_pairing_assets(pairing.endpoint) if presenter_confirmed else _NO_ASSETS)
        if assets is None:
            return None
        host = _EnrolledPairingListener(listener, pairing, fixed_port, identity, assets,
                                        history_confirmed=history_confirmed)
        if not pairing._attach_transport(host):
            return None
        try:
            listener.setblocking(False)
            host._runner.start()
        except (OSError, RuntimeError):
            listener.close()
            pairing.close()
            return None
        return host
    except (OSError, TypeError, ValueError):
        return None
