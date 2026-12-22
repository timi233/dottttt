"""Dormant create-only storage for a fresh ordinary Windows workspace.

No installed entry point, route, argument, model or grant calls this scope.
Prepublication never creates the conventional data directory. The storage
witness is local and does not span the directory move.
"""
from contextlib import ExitStack, contextmanager
import os
import sqlite3
from threading import Event, Lock, current_thread
from uuid import uuid4
from weakref import WeakKeyDictionary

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
def _ordinary_vendor(api, vendor, *, create_missing=True):
    # Fixed KnownFolder verified by the caller. Keep its handles even if
    # the vendor has to be created. Never adopt after a lost CREATE race.
    with _held_creation_parent(api, vendor.parent, checked_close=True, create_right=0x4) as anchor:
        sid, volume, review_parent = anchor
        if _absent(vendor):
            if not create_missing:
                raise FileNotFoundError("previous ordinary vendor unavailable")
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


class _ClosedOrdinaryObservation:
    """An opaque handle to process-local observation, not usable as authority."""

    __slots__ = ("__weakref__",)


_closed_observations = WeakKeyDictionary()
_closed_guard = Lock()


def _closed_shape(api, db, review, identities):
    # Keep the exact two-file layout for this narrow dormant check. No content
    # read apart from the main SQLite header; file stamps are not signatures.
    review(clean=True)
    _complete_primary(api, db, identities[2])
    stamps = []
    for path in (db.with_name(_LEASE), db):
        info = path.lstat()
        stamps.append((info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    review(clean=True)
    return tuple(stamps)


def _capture_closed_stores(api, vendor, db, review, identities, stores):
    workbench, assistant, actions = stores
    if workbench.worker.ident is not None:
        # This stage cannot certify the installed scheduler, listener or
        # worker drain. The missing evidence must not become a receipt.
        raise ValueError("background drain is not certified")
    for connection in (workbench.owner, workbench.core._db, workbench.db, assistant._db, actions.db):
        try:
            _ = connection.in_transaction
        except sqlite3.ProgrammingError:
            continue
        raise ValueError("ordinary store did not close")
    return os.getpid(), str(vendor), identities, _closed_shape(api, db, review, identities)


def _observe_closed_ordinary_workspace(observation, *, confirmed=False):
    """Reacquire exact prior native identities for one read-only observation.

    No SQL connections, existing ACL changes, claims, path or native handle
    handout. A real process restart has no provenance in this local registry.
    """
    if confirmed is not True or os.name != "nt" or type(observation) is not _ClosedOrdinaryObservation:
        raise ValueError("trusted closed ordinary observation required")
    with _closed_guard:
        recorded = _closed_observations.pop(observation, None)
    if recorded is None or recorded[0] != os.getpid():
        raise ValueError("trusted closed ordinary observation unavailable")
    _, prior_vendor, identities, stamps = recorded
    vendor = _local_vendor()
    if str(vendor) != prior_vendor:
        raise ValueError("ordinary profile changed")
    api = _NativeCreation()
    with _ordinary_vendor(api, vendor, create_missing=False) as owner:
        with _held_pair(api, vendor / "data", owner, expected=identities) as (db, review, _):
            if _closed_shape(api, db, review, identities) != stamps:
                raise ValueError("ordinary files changed after clean close")
    return "prior_closed_files_reacquired"


@contextmanager
def _open_new_ordinary_storage(*, confirmed=False, observe_close=None, _backup_after_drain=None,
                               _owner_retired=None):
    """Build clean ordinary storage off-path, publish without replacement, then reopen."""
    if confirmed is not True or os.name != "nt":
        raise ValueError("explicit Windows fresh workspace creation required")
    if observe_close is not None and not callable(observe_close):
        raise TypeError("ordinary close observer must be callable")
    if _backup_after_drain is not None and not callable(_backup_after_drain):
        raise TypeError("ordinary backup callback must be callable")
    if _owner_retired is not None and type(_owner_retired) is not Event:
        raise TypeError("ordinary startup retirement requires its owner's event")

    def require_starting_owner():
        if _owner_retired is not None and _owner_retired.is_set():
            raise RuntimeError("fresh ordinary startup retired")

    require_starting_owner()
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
        # Phase admissions only: never block a caller's exit on native I/O.
        # If the move already won the race, leave the complete pair in place.
        require_starting_owner()
        api.publish(str(stage), str(data))
        require_starting_owner()
        with _held_pair(api, data, owner, expected=identities) as (db, review, _):
            _complete_primary(api, db, identities[2])
            require_starting_owner()
            with _ordinary_stores(db, review) as stores:
                if _backup_after_drain is not None:
                    from windows_ordinary_backup import _schema, _snapshot_main

                    initial = _schema(stores[0].db)
                yield stores
                if _backup_after_drain is not None:
                    binding = os.getpid(), current_thread()
                    used, active = False, True

                    def capture(leaf):
                        nonlocal used
                        if not active or used or binding != (os.getpid(), current_thread()):
                            raise RuntimeError("ordinary backup requires its one live owner")
                        used = True
                        work, assistant, actions = stores
                        active_connections = work.db, work.core._db, assistant._db, actions.db
                        if (not work.owner.in_transaction or not work.stop.is_set()
                                or work.worker.is_alive()
                                or any(connection.in_transaction for connection in active_connections)):
                            raise RuntimeError("ordinary backup requires quiescent stores")
                        _complete_primary(api, db, identities[2])
                        _snapshot_main(api, vendor, owner, db, review, initial, leaf)

                    try:
                        _backup_after_drain(capture)
                    finally:
                        active = False
            if observe_close is not None:
                closed = _capture_closed_stores(api, vendor, db, review, identities, stores)
    if observe_close is not None:
        observation = _ClosedOrdinaryObservation()
        with _closed_guard:
            _closed_observations[observation] = closed
        try:
            observe_close(observation)  # After clean release of the native scopes as well.
        except BaseException:
            with _closed_guard:
                _closed_observations.pop(observation, None)
            raise
