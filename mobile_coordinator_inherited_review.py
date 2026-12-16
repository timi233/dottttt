"""Trusted local operator glue for an independently staged desktop child.

No sockets, IPC codec, credential minting, listener, default boot, or private
workspace selection here. The owning supervisor already has separately
configured GEN and OP controls on inherited local descriptors. A browser
proposal is only a draft. Keep its native review, exact authority projection,
and child receipt inside trusted local code; the relay cannot make them.

Bind this helper before native stage activation. Until a matching real child
ACK remains live, no proposal can enter the coordinator mailbox. The existing
in-process LoopbackOperator does not use this entry and stays unchanged.
"""
import os
import re
from threading import Event, Lock

from mobile_coordinator_mailbox import _timestamp
from mobile_coordinator_proposals import _Quarantine
from mobile_native_operation_authority import _Operator
from mobile_operator_review_cli import review_operation


_ORIGIN = re.compile(r"https://[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63})+:([1-9][0-9]{0,4})")


class _InheritedOperationReview:
    def __init__(self, gate, authority, control, origin):
        self._gate, self._authority, self._control = gate, authority, control
        self._origin, self._pid = origin, os.getpid()
        self._stop = Event()
        self._one_review, self._retiring = Lock(), Lock()
        self._projection, self._drained = None, None
        self._key = gate._require_inherited(self._still_armed)

    def _still_armed(self):
        # Called under the mailbox/native gate. No locks waiting on the peer,
        # no socket calls, no network credentials. Check only exact ACK memory.
        projection = self._projection
        return (not self._stop.is_set() and projection is not None
                and self._control.allows(projection) is True)

    def review_next(self, *, _terminal=None):
        """Use the actual local human review. 'queued' is not a reply receipt."""
        if os.getpid() != self._pid or self._stop.is_set() or not self._one_review.acquire(False):
            return "unavailable"
        try:
            review = self._gate.take_review()
            if review is None:
                return "idle"
            try:
                grant = review_operation(self._authority, review, _terminal=_terminal)
            except Exception:
                grant = None
            if grant is None:
                return "declined" if self._gate.decline(review, confirmed=True) else "unavailable"
            queued = False
            try:
                deadline = self._gate._review_deadline(review)
                stage_deadline = self._control.deadline()
                if (not _timestamp(deadline) or not _timestamp(stage_deadline)
                        or self._stop.is_set()):
                    return "unavailable"
                projection = grant.export_exact_operation(
                    review, dict(review.scope), origin=self._origin, expires=min(deadline, stage_deadline))
                if projection is None or self._control.arm(grant, projection) is not True:
                    return "unavailable"
                if self._stop.is_set() or self._control.allows(projection) is not True:
                    return "unavailable"
                self._projection = projection
                queued = self._gate.admit(review, grant, _inherited_key=self._key) is True
                return "queued" if queued else "unavailable"
            except Exception:
                return "unavailable"
            finally:
                if not queued:
                    self.retire()  # Lost ACK is never a permit or a retry.
        finally:
            self._one_review.release()

    def tick(self):
        """Trusted supervisor idle check; retire on loss of an installed ACK."""
        if os.getpid() != self._pid:
            return False
        try:
            alive = self._projection is None or self._still_armed()
        except Exception:
            alive = False
        if not self._stop.is_set() and not alive:
            self.retire()
            return False
        return not self._stop.is_set()

    def retire(self):
        """Close local release first. True ONLY after matching child's DRAINED."""
        if os.getpid() != self._pid:
            return False
        self._stop.set()
        with self._retiring:
            if self._drained is not None:
                return self._drained
            self._projection = None
            local = drained = False
            try:
                self._gate.revoke()
                local = True
            except Exception:
                pass
            try:
                self._control.signal_retire()
                drained = self._control.retire() is True
            except Exception:
                # Close also signals EOF; it is not proof of a remote drain.
                pass
            finally:
                try:
                    self._control.close()
                except Exception:
                    drained = False
                self._drained = local and drained
            return self._drained

    close = retire

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.retire()


def open_inherited_operation_review(*, enabled=False, confirmed=False, quarantine=None,
                                     authority=None, control=None, origin=None):
    """Trusted native supervisor composition. Inert until both choices are true.

    Pass the already configured, pinned coordinator origin and the actual
    inherited-operation supervisor. The email/browser/mTLS relay has no API
    for this. No implicit fallback to the in-process operation-permit path.
    """
    if enabled is not True or confirmed is not True:
        return None
    if type(origin) is not str or len(origin) > 269 or (match := _ORIGIN.fullmatch(origin)) is None:
        return None
    if (int(match[1]) > 65535 or type(quarantine) is not _Quarantine or type(authority) is not _Operator
            or quarantine._operator is not authority):
        return None
    try:
        from mobile_local_operation_ipc import LocalOperationSupervisor
    except ImportError:
        return None
    if type(control) is not LocalOperationSupervisor:
        return None
    review = _InheritedOperationReview(quarantine, authority, control, origin)
    return review if review._key is not None else None
