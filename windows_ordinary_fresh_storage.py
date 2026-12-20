"""Unactivated creation and storage lifetime for a fresh ordinary Windows store.

Only a trusted in-process caller can enter this scope. No installed entry,
argument, network route, enablement, model, or setting calls it. Existing
workspaces are never opened, repaired, or assigned new permissions here.
"""
from contextlib import ExitStack, contextmanager
import os
from threading import current_thread

from mobile_windows_private_workspace import (
    _APP, _LEASE, _NativeCreation, _checked_close, _held_vendor, _local_vendor,
    _native_slot_entries,
)
from mobile_windows_private_acl import _local_shape


@contextmanager
def _hold_new_ordinary_pair(*, confirmed=False):
    if confirmed is not True or os.name != "nt":
        raise ValueError("explicit Windows fresh workspace creation required")
    binding = os.getpid(), current_thread()
    vendor = _local_vendor()  # Bound KnownFolder + launcher profile; no caller-selectable path.
    data = vendor / "data"
    main, lease = data / _APP, data / _LEASE
    _local_shape(str(lease))
    api = _NativeCreation()
    with ExitStack() as held:
        sid, volume, review_vendor = held.enter_context(
            _held_vendor(api, vendor, checked_close=True, create_right=0x4))
        review_vendor()
        # Requires an existing, reviewed vendor. CreateDirectoryW refuses an
        # existing "data" directory; never fall back to opening it on failure.
        api.create_directory(str(data), sid)
        directory = api.open_directory(str(data), read_acl=True)
        held.callback(_checked_close, api, directory)
        opened = [(data, directory, api.identity(directory))]
        active = True

        def review(*, clean=False):
            if not active or binding != (os.getpid(), current_thread()):
                raise ValueError("ordinary fresh workspace scope ended")
            _native_slot_entries(api, data, opened, sid, volume, review_vendor, clean=clean)

        try:
            review()
            if any(data.iterdir()):
                raise ValueError("fresh workspace already has entries")
            # Leave the standard companion as early as possible; an abandoned
            # zero-byte main or detached lease remains refused by startup.
            for path in (lease, main):
                handle = api.create_file(str(path), sid)  # CREATE_NEW + explicit protected DACL.
                held.callback(_checked_close, api, handle)
                opened.append((path, handle, api.identity(handle)))
                review()
            review(clean=True)
            if main.stat().st_size or lease.stat().st_size:
                raise ValueError("fresh workspace files are not empty")
            try:
                yield main, review
            finally:
                review()
        finally:
            active = False


@contextmanager
def _open_new_ordinary_storage(*, confirmed=False):
    """Open all ordinary stores under one native hold; start no worker.

    Only the same native owner thread may use the result within this context.
    There is no grant encoded in the stores, paths or credentials; no SQLite
    connection leaves this scope alive under normal close or an open failure.
    """
    # Keep Windows-specific imports out of existing server/launcher startup.
    from server import AssistantStore, MarkdownActions, Workbench

    with _hold_new_ordinary_pair(confirmed=confirmed) as (db, review), ExitStack() as stores:
        review()
        workbench = Workbench(db, _defer_worker=True)
        stores.callback(workbench.close)  # Workbench closes its service lease last.
        review()
        assistant = AssistantStore(str(db))
        stores.callback(assistant.close)
        review()
        actions = MarkdownActions(db)
        stores.callback(actions.close)
        review()
        yield workbench, assistant, actions
