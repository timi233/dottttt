"""Explicit Windows view for an already-running, trusted outbound Backend.

This module owns one native view and the lifetime of its selected continuation,
not the borrowed Backend, listener, Workbench or its stores. It creates no
transport, enrollment, authority, model configuration or new listening port.
Do not call from the ordinary install, CLI, a browser route or a setup preview.
Windows still has no independent installed coordinator enrollment path.
"""
import sys
from threading import current_thread, main_thread
from weakref import WeakSet


_displayed = WeakSet()


def _windows_host():
    return sys.platform == "win32"


def run_existing_windows_outbound_view(*, enabled=False, confirmed=False,
                                       backend=None, confirmed_thread_id=None):
    """Present the existing opt-in native view; return closed, or None on refusal.

    A trusted Windows caller supplies its already-running, parked outbound
    Backend and the exact thread ID it selected. Nothing is approved here.
    Existing native controls still explicitly confirm or revoke that scope;
    the transport and coordinator still independently authorize each operation.
    The window uses the same local backend, never a new listener or connection
    to another endpoint. Closing it retires the borrowed runtime, NOT the app
    service. The result is not an indication that a phone connected or replied.
    """
    if (enabled is not True or confirmed is not True or not _windows_host()
            or current_thread() is not main_thread() or type(confirmed_thread_id) is not str):
        return None
    from mobile_outbound_https import LoopbackDesktopHTTPS
    from mobile_outbound_runtime import DesktopOutboundLaunch
    from mobile_outbound_workspace import _LocalOutboundWorkspace
    from windows_launcher import (AssistantAPI, Backend, InstalledWindow,
                                  _clear_owned_timers, _parked_outbound_owner)

    if type(backend) is not Backend:
        return None
    launch = backend._desktop_outbound
    if (type(launch) is not DesktopOutboundLaunch or type(launch.transport) is not LoopbackDesktopHTTPS
            or launch.on_owner_ready is not None or type(launch.workspace_target) is not _LocalOutboundWorkspace
            or confirmed_thread_id != launch.workspace_target.thread_id
            or launch.transport._route is not None or launch.transport._pending is not None):
        return None

    port = getattr(backend._server, "server_port", None)
    runtime = _parked_outbound_owner(backend, launch, port)
    if runtime is None or runtime in _displayed:
        return None
    import tkinter as tk

    # Native main thread only; prohibit reentry while Tk is pumping callbacks.
    _displayed.add(runtime)
    root = app = None
    try:
        root = tk.Tk()
        if _parked_outbound_owner(backend, launch, port) is not runtime:
            return None
        # Reuse the native view and consent controls, not run_gui's service
        # ownership window: this window must never offer to exit that service.
        app = InstalledWindow(root, AssistantAPI(port), desktop_outbound_owner=runtime)
        root.protocol("WM_DELETE_WINDOW", root.quit)
        root.mainloop()
        return "closed"
    finally:
        try:
            try:
                if app is not None:
                    app.close_outbound_controls()
            finally:
                runtime.close()  # Local grant/transport only. Never Backend.close().
        finally:
            try:
                if root is not None:
                    try:
                        if root.winfo_exists():
                            try:
                                _clear_owned_timers(root)
                            finally:
                                root.destroy()
                    except tk.TclError:
                        pass
            finally:
                try:
                    if app is not None:
                        app._release_native_view()
                finally:
                    _displayed.discard(runtime)
