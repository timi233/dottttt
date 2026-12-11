"""Trusted desktop selection for one paired phone and the current conversation.

No listener, model, network client, grant creation, or implicit app/bootstrap.
"""
import sqlite3

from mobile_backend_local import bind_local_status_backend
from mobile_model_owner_control import OwnerMobileModelControl, _exact_selection
from mobile_model_consent_dialog import MobileModelDialogTarget


class NativeThreadAccess:
    """Only constructed by the native owner, holding its live model controller."""

    def __init__(self, controls, assistant):
        if type(controls) is not OwnerMobileModelControl:
            raise ValueError("an exact model owner is required")
        workspace = controls._workspace
        bind_local_status_backend(workspace_scope=workspace._grants._workspace,
                                  assistant=assistant, workbench=workspace._workbench())
        self._assistant = assistant
        self._controls = controls
        self.pairing = workspace.pairing

    def select(self, phone, thread_id):
        """Read a human label only for a current, status-shared local selection."""
        if not _exact_selection(phone, thread_id):
            return None
        owner = self._controls._workspace
        try:
            with owner._lock:
                if not owner._ready():
                    return None
                phones = self.pairing.snapshot().phones
                # Reuse the label on the clicked row. A collision is not a chooser.
                if phone not in phones or sum(p.label == phone.label for p in phones) != 1:
                    return None
                if self._controls.snapshot(phone, thread_id).state not in ("available", "allowed"):
                    return None
                with self._assistant._tx():
                    db = self._assistant._db
                    row = db.execute("SELECT title FROM assistant_threads WHERE id=?", (thread_id,)).fetchone()
                    if row is None:
                        return None
                    title = row[0]
                    if db.execute("""SELECT 1 FROM assistant_threads WHERE id<>?
                            AND title=? COLLATE NOCASE LIMIT 1""", (thread_id, title)).fetchone():
                        return None
                target = MobileModelDialogTarget(phone, thread_id, phone.label, title)
                if self._controls.snapshot(phone, thread_id).state not in ("available", "allowed"):
                    return None
                return self._controls, target
        except (sqlite3.Error, ValueError):
            return None


def open_native_thread_access(*, enabled=False, controls=None, assistant=None):
    """With no explicit opt-in do not even inspect supplied objects."""
    if enabled is not True:
        return None
    return NativeThreadAccess(controls, assistant)
