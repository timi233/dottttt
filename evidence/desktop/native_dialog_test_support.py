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


def round_trip_thread_selection(root, app, other, owner):
    """Deliver genuine list-selection events in a native dialog's nested Tk loop."""
    from tkinter import BooleanVar
    from assistant_desktop import row_id

    settled = BooleanVar(master=root, value=False)

    def select(identifier):
        row = next(i for i, doc in enumerate(app.thread_rows) if row_id(doc) == identifier)
        app.threads.selection_clear(0, "end")
        app.threads.selection_set(row)
        app.threads.event_generate("<<ListboxSelect>>")

    def back():
        select(owner)
        settled.set(True)

    visited = []

    def away():
        select(other)
        visited.append(app.chat_id)
        root.after_idle(back)

    root.after_idle(away)
    root.wait_variable(settled)
    if visited != [other] or app.chat_id != owner:
        raise AssertionError("dialog did not span two genuine conversation changes")
