"""Dormant create-only storage for a fresh ordinary Windows workspace.

No installed entry point, route, argument, model or grant calls this scope.
Prepublication never creates the conventional data directory. The storage
witness is local and does not span the directory move.
"""
from contextlib import ExitStack, contextmanager
import os
from threading import current_thread
from uuid import uuid4

from mobile_windows_app_preflight import _clean_header, _reviewed_path
from mobile_windows_private_workspace import (
    _APP, _LEASE, _NativeCreation, _checked_close, _held_creation_parent, _held_vendor,
    _local_vendor, _native_slot_entries,
)
from mobile_windows_private_acl import _local_shape


def _absent(path):
    try:
        path.lstat()  # Presence only, no existing database or directory opened.
    except FileNotFoundError:
        return True
    return False


@contextmanager
def _ordinary_vendor(api, vendor):
    # Fixed KnownFolder verified by the caller. Keep its handles even if
    # the vendor has to be created. Never adopt after a lost CREATE race.
    with _held_creation_parent(api, vendor.parent, checked_close=True, create_right=0x4) as anchor:
        sid, volume, review_parent = anchor
        if _absent(vendor):
            review_parent()
            api.create_directory(str(vendor), sid)
        with _held_vendor(api, vendor, checked_close=True, create_right=0x4) as held:
            if held[:2] != (sid, volume):
                raise ValueError("ordinary vendor changed principal or volume")
            _, _, review_vendor = held

            def review():
                review_parent()
                review_vendor()

            review()
            yield sid, volume, review


@contextmanager
def _held_pair(api, slot, owner, *, expected=None):
    sid, volume, review_vendor = owner
    binding = os.getpid(), current_thread()
    main, lease = slot / _APP, slot / _LEASE
    _local_shape(str(lease))
    review_vendor()
    if expected is None:
        api.create_directory(str(slot), sid)
    with ExitStack() as held:
        directory = api.open_directory(str(slot), read_acl=True)
        held.callback(_checked_close, api, directory)
        opened = [(slot, directory, api.identity(directory))]
        active = True

        def review(*, clean=False):
            if not active or binding != (os.getpid(), current_thread()):
                raise ValueError("ordinary fresh workspace scope ended")
            _native_slot_entries(api, slot, opened, sid, volume, review_vendor, clean=clean)

        try:
            review()
            if expected is None:
                if any(slot.iterdir()):
                    raise ValueError("fresh workspace already has entries")
            elif opened[0][2] != expected[0]:
                raise ValueError("published workspace directory changed")
            for index, path in enumerate((lease, main), start=1):
                handle = api.create_file(str(path), sid) if expected is None else api.open_app(str(path))
                held.callback(_checked_close, api, handle)
                identity = api.identity(handle)
                if expected is not None and identity != expected[index]:
                    raise ValueError("published workspace file changed")
                opened.append((path, handle, identity))
                review()
            review(clean=True)
            if expected is None and (main.stat().st_size or lease.stat().st_size):
                raise ValueError("fresh workspace files are not empty")
            try:
                yield main, review, tuple(item[2] for item in opened)
            finally:
                review()
        finally:
            active = False


def _complete_primary(api, path, expected):
    # Read only the exact new main file's fixed-size header. The separate
    # service-lock can legitimately remain zero bytes after clean close.
    with ExitStack() as held:
        handle = api.open_app(str(path))
        held.callback(_checked_close, api, handle)
        _reviewed_path(api, handle, str(path), directory=False)
        if api.identity(handle) != expected or not _clean_header(api.header(handle)):
            raise ValueError("fresh workspace primary was not initialized")


@contextmanager
def _ordinary_stores(db, review):
    from server import AssistantStore, MarkdownActions, Workbench

    with ExitStack() as stores:
        review()
        workbench = Workbench(db, _defer_worker=True)
        stores.callback(workbench.close)  # Includes the service lease, last.
        review()
        assistant = AssistantStore(str(db))
        stores.callback(assistant.close)
        review()
        actions = MarkdownActions(db)
        stores.callback(actions.close)
        review()
        yield workbench, assistant, actions


@contextmanager
def _open_new_ordinary_storage(*, confirmed=False):
    """Build clean ordinary storage off-path, publish without replacement, then reopen."""
    if confirmed is not True or os.name != "nt":
        raise ValueError("explicit Windows fresh workspace creation required")
    vendor = _local_vendor()
    data = vendor / "data"
    _local_shape(str(data / _LEASE))
    api = _NativeCreation()
    with _ordinary_vendor(api, vendor) as owner:
        if not _absent(data):
            raise FileExistsError("ordinary data path already exists")
        stage = vendor / (".ordinary-unpublished-" + uuid4().hex)
        with _held_pair(api, stage, owner) as (db, review, identities):
            # Stage no personal rows, worker, external I/O, or app request.
            with _ordinary_stores(db, review):
                pass
            review(clean=True)
            _complete_primary(api, db, identities[2])
        owner[2]()
        # The no-delete child handles must close for MoveFileEx. A vendor
        # guard still holds, but this is not continuous child custody.
        api.publish(str(stage), str(data))
        with _held_pair(api, data, owner, expected=identities) as (db, review, _):
            _complete_primary(api, db, identities[2])
            with _ordinary_stores(db, review) as stores:
                yield stores
