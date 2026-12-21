"""Test-only Tk dialog substitute that releases recorded native parents."""

from contextlib import contextmanager
from unittest.mock import patch


@contextmanager
def recorded_native_dialog(target, **options):
    """Inspect dialog calls within the owning Tk scope, not after teardown.

    Picker/confirmation kwargs include the actual Tk parent. A mock may
    otherwise keep that parent in cyclic call history after root.destroy(),
    letting an unrelated HTTP worker run the Tcl interpreter's finalizer.
    """
    with patch(target, **options) as dialog:
        try:
            yield dialog
        finally:
            dialog.reset_mock()
