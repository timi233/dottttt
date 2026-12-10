"""Native owner controls for one paired device and an existing conversation.

No provider/HTTP work, secrets in the view, implicit consent, or app startup
integration. The trusted native shell owns the exact device/thread selection
and must ask the owner to confirm enabling model use after ordinary pairing
and explicit sharing of that conversation's read-only status.
"""
from dataclasses import dataclass
import sqlite3

from mobile_grants import _ID, _match
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_owner_workspace import _Workspace
from mobile_pairing_owner import PairedPhone


@dataclass(frozen=True)
class OwnerModelGrantView:
    """Display state only; contains no device, thread or consent identifier."""
    state: str
    expires_at: int | None = None  # UTC epoch bound by consent and current session

    @property
    def status_text(self):
        return {
            "unavailable": "当前无法为这台设备开启续聊。",
            "not_shared": "还没有为这台设备共享这段对话的状态。",
            "available": "对话状态已共享。续聊仍需你单独允许。",
            "allowed": "已允许这台设备在当前对话续聊。",
        }[self.state]


_UNAVAILABLE = OwnerModelGrantView("unavailable")
_NOT_SHARED = OwnerModelGrantView("not_shared")
_AVAILABLE = OwnerModelGrantView("available")


def _exact_selection(device, thread_id):
    return (type(device) is PairedPhone and _match(_ID, device.device_id)
            and _match(_ID, thread_id))


class OwnerMobileModelControl:
    """Only hold this in a trusted native owner shell, not a wire/API adapter."""

    def __init__(self, workspace, consent):
        if (type(workspace) is not _Workspace or type(consent) is not MobileModelLiveConsent
                or not consent._enabled or consent._grants is not workspace._grants):
            raise ValueError("live consent must be enabled for the exact existing owner workspace")
        self._workspace = workspace
        self._consent = consent

    def _check_locked(self, device_id, thread_id):
        """Use the model guard's transaction; query the app's exact ID only."""
        owner = self._workspace
        consent = self._consent

        def check(db):
            now = consent._now(db)
            if now is None:
                return _UNAVAILABLE
            paired = db.execute("""SELECT absolute_expires_at,idle_expires_at
                FROM mobile_device WHERE device_id=? AND absolute_expires_at>?
                AND idle_expires_at>?""", (device_id, now, now)).fetchone()
            if paired is None:
                return _UNAVAILABLE
            # Reuse the already-bound local status reader. It selects only id,
            # never the owner-visible title, conversation content or attachments.
            projection = owner._backend.dashboard(owner._grants._workspace,
                                                  frozenset({thread_id}), frozenset())
            if projection != {"threads": [{"id": thread_id}], "alerts": []}:
                return _UNAVAILABLE
            status_granted = db.execute("""SELECT 1 FROM mobile_object_grant
                WHERE device_id=? AND kind='thread' AND object_id=?""",
                                        (device_id, thread_id)).fetchone()
            if status_granted is None:
                return _NOT_SHARED
            current = consent._consent(db, device_id, thread_id, now)
            if current is None:
                return _AVAILABLE
            return OwnerModelGrantView("allowed", min(current["expires_at"],
                                                       paired["absolute_expires_at"],
                                                       paired["idle_expires_at"]))

        # The ordering is workspace gate -> mobile DB -> app read. All sections
        # are local/short, and no callback into the UI is held under the locks.
        with consent._checked_section(check) as state:
            return state if type(state) is OwnerModelGrantView else _UNAVAILABLE

    def snapshot(self, device, thread_id):
        if not _exact_selection(device, thread_id):
            return _UNAVAILABLE
        owner = self._workspace
        with owner._lock:
            if not owner._ready():
                return _UNAVAILABLE
            try:
                result = self._check_locked(device.device_id, thread_id)
            except sqlite3.Error:
                return _UNAVAILABLE
            return result if owner._ready() else _UNAVAILABLE

    def allow(self, device, thread_id, *, confirmed=False):
        """Return display status, never the consent reference or raw credentials."""
        if confirmed is not True or not _exact_selection(device, thread_id):
            return _UNAVAILABLE
        owner = self._workspace
        with owner._lock:
            if not owner._ready():
                return _UNAVAILABLE
            try:
                before = self._check_locked(device.device_id, thread_id)
                if not owner._ready():
                    return _UNAVAILABLE
                if before.state != "available":
                    # A duplicated click does not renew time or supersede an
                    # active generation. Revoke explicitly to change consent.
                    return before
                if self._consent.grant_send(device.device_id, thread_id, confirmed=True) is None:
                    return _UNAVAILABLE
                if not owner._ready():
                    return _UNAVAILABLE
                result = self._check_locked(device.device_id, thread_id)
                return result if owner._ready() else _UNAVAILABLE
            except sqlite3.Error:
                return _UNAVAILABLE

    def revoke(self, device, thread_id, *, confirmed=False):
        """Remove this model grant without unpairing or changing status scope."""
        if confirmed is not True or not _exact_selection(device, thread_id):
            return False
        owner = self._workspace
        with owner._lock:
            if not owner._ready():
                return False
            return self._consent.revoke_send(device.device_id, thread_id) and owner._ready()

    def stop(self):
        """Trusted workspace shutdown. Latch closed and invalidate all devices."""
        return self._workspace.stop()


def open_mobile_model_owner_control(*, enabled=False, workspace=None, consent=None):
    """Opt in from the native owner assembly only, otherwise do no work."""
    if enabled is not True:
        return None
    controls = OwnerMobileModelControl(workspace, consent)
    with workspace._lock:
        return controls if workspace._ready() else None
