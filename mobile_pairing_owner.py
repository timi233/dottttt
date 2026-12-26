"""Desktop-owner pairing view model. Do not mount it on the browser API.

Only an explicitly configured native owner UI may hold this controller. Its
readiness callback must come from the trusted private transport lifecycle, not
a UI checkbox, request, or environment text. The transport still owns startup
and shutdown revocation, and delivers secrets independently of this panel.
This module opens no listener, grants no resources and cannot test liveness.
"""
from contextlib import nullcontext
from dataclasses import dataclass, field

from mobile_sessions import AwaitingPhoneExchange, INVITE_TTL_S, MAX_DEVICES, MobileSessionStore


def _not_available():
    return False


def _standalone_scope():
    return nullcontext(True)


@dataclass(frozen=True, repr=False)
class OwnerInvitation:
    secret: str
    valid_for_seconds: int = INVITE_TTL_S


@dataclass(frozen=True)
class OwnerComparison:
    pair_id: str
    code: str = field(repr=False)
    expires_at: int


@dataclass(frozen=True)
class PairedPhone:
    device_id: str

    @property
    def label(self):
        return f"配对设备 · {self.device_id[-8:]}"


@dataclass(frozen=True)
class OwnerPairingView:
    state: str
    phones: tuple[PairedPhone, ...] = ()
    comparison: OwnerComparison | None = field(default=None, repr=False)
    awaiting_exchange: AwaitingPhoneExchange | None = field(default=None, repr=False)

    @property
    def status_text(self):
        return {
            "unavailable": "手机未连接 · 私有连接未启用",
            "comparison": "等待核对手机上的配对码",
            "awaiting_exchange": "本次配对已在电脑确认 · 等待手机完成",
            "unpaired": "可以发起配对 · 暂无已配对设备",
            "paired": "设备已配对 · 不代表当前在线",
        }[self.state]


class OwnerMobilePairing:
    """For native actions only; no network calls or stored copy of an invite."""

    def __init__(self, sessions=None, *, private_transport_ready=_not_available, _owner_scope=_standalone_scope):
        if sessions is not None and type(sessions) is not MobileSessionStore:
            raise TypeError("expected the fixed local MobileSessionStore")
        if not callable(private_transport_ready) or not callable(_owner_scope):
            raise TypeError("expected trusted native readiness and lifetime callbacks")
        self._sessions = sessions
        self._private_transport_ready = private_transport_ready
        self._owner_scope = _owner_scope

    def _ready(self):
        return self._sessions is not None and self._private_transport_ready() is True

    def _still_live(self):
        # The composed owner rechecks readiness while still holding its
        # lifecycle lock. Standalone owner fixtures retain their existing
        # offline revocation/inspection behavior.
        return self._owner_scope is _standalone_scope or self._ready()

    def snapshot(self):
        with self._owner_scope() as current:
            if current is not True or self._sessions is None:
                return OwnerPairingView("unavailable")
            phones = tuple(PairedPhone(i) for i in self._sessions.devices())
            if not self._ready():
                # A standalone owner can still revoke offline. A composed
                # owner instead retires and revokes on transport loss.
                return OwnerPairingView("unavailable", phones if self._owner_scope is _standalone_scope else ())
            pending = self._sessions.pair_for_owner()
            if not self._still_live():
                return OwnerPairingView("unavailable")
            if type(pending) is AwaitingPhoneExchange:
                return OwnerPairingView("awaiting_exchange", phones, awaiting_exchange=pending)
            if pending is not None:
                return OwnerPairingView("comparison", phones, OwnerComparison(
                    pending.pair_id, pending.comparison_code, pending.expires_at))
            return OwnerPairingView("paired" if phones else "unpaired", phones)

    def new_invitation(self, *, confirmed=False):
        """The local confirmation must explain that a new invite replaces the last.

        Return only to the local, temporary handoff control; never serialize,
        log, put a secret in a URL, or include it in periodic status.
        """
        with self._owner_scope() as current:
            if (confirmed is not True or current is not True or not self._ready()
                    or len(self._sessions.devices()) >= MAX_DEVICES):
                return None
            secret = self._sessions.new_invite()
            return OwnerInvitation(secret) if secret is not None and self._still_live() else None

    def approve(self, shown, phone_code):
        """Submit the exact comparison the owner saw and the code on their phone.

        The same pair id is sent to the store even if a new claim arrived while
        the owner looked at the phone. The store verifies time, id, and code.
        """
        with self._owner_scope() as current:
            if current is not True or type(shown) is not OwnerComparison or not self._ready():
                return False
            approved = self._sessions.approve_pair(shown.pair_id, phone_code)
            return approved and self._still_live()

    def reject(self, shown):
        """Cancel only that displayed, not-yet-exchanged pairing request."""
        with self._owner_scope() as current:
            return (current is True and self._sessions is not None and type(shown) is OwnerComparison
                    and self._sessions.reject_pair(shown.pair_id))

    def withdraw_approval(self, selected, *, confirmed=False):
        with self._owner_scope() as current:
            return (confirmed is True and current is True and self._ready()
                    and self._sessions.withdraw_awaiting_exchange(selected))

    def revoke(self, selected, *, confirmed=False):
        """Unpair the exact confirmed device. Existing store clears its grants."""
        with self._owner_scope() as current:
            return (current is True and confirmed is True and self._sessions is not None
                    and type(selected) is PairedPhone and self._sessions.revoke(selected.device_id))

    def revoke_all(self, *, confirmed=False):
        """Invalidate every pairing and session of this live owner."""
        with self._owner_scope() as current:
            if current is not True or confirmed is not True or self._sessions is None:
                return None
            return self._sessions.revoke_all()
