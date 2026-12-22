"""Dormant per-account Windows storage. Never imported by normal startup.

Trusts the logged-in account and OS, not other users or a caller-provided path.
Does not resist a malicious same-SID process, administrator or coordinated rollback.
Scope: one new slot, outside the ordinary data tree; no recovery/adoption or grants.
"""
from contextlib import ExitStack, closing, contextmanager
import ctypes as C
from ctypes import wintypes as W
import os
import sqlite3
from struct import Struct
from uuid import uuid4

from mobile_windows_app_preflight import _clean_header, _reviewed_path
from mobile_windows_private_acl import _INVALID_HANDLE, _bind, _private_sddl
from mobile_windows_private_workspace import _NativeCreation, _NORMAL_NO_REPARSE, _READ_WRITE_CONTROL, _checked_close, _native_slot_entries
import windows_ordinary_fresh_storage as ordinary


_ROOT = "Dottttt.Owner.v1"   # Sibling of the product vendor; never inside its data.
_SLOT = "account-workspace-v1"  # Never claim or modify conventional data.
_PENDING, _ACTIVE = "pending.v1", "active.v1"
_BODY = Struct("<8sQ16s16s16s16s16s")  # magic, volume, root, record, slot, lease, main.
_MAGIC = b"DOTOWN01"


class _AccountNative(_NativeCreation):
    def __init__(self):
        super().__init__()
        kernel = C.WinDLL("kernel32", use_last_error=True)
        self._write = _bind(kernel, "WriteFile", W.BOOL, W.HANDLE, C.c_void_p, W.DWORD,
                            C.POINTER(W.DWORD), C.c_void_p)
        self._flush = _bind(kernel, "FlushFileBuffers", W.BOOL, W.HANDLE)

    def persist(self, handle, raw):
        written = W.DWORD()
        data = C.create_string_buffer(raw)
        if not self._write(handle, data, len(raw), C.byref(written), None):
            raise C.WinError(C.get_last_error())
        if written.value != len(raw):
            raise OSError("incomplete owner record")
        if not self._flush(handle):
            raise C.WinError(C.get_last_error())

    def new_lease_writer(self, path, sid):
        # CREATE_NEW; this sole writing handle does NOT share WRITE or DELETE.
        # It permits a second, verified read-only guard to overlap its close.
        with self.attributes(sid, directory=False) as attrs:
            handle = self._open(path, _READ_WRITE_CONTROL, 1, C.byref(attrs),
                                1, _NORMAL_NO_REPARSE, None)
            if handle in (None, _INVALID_HANDLE):
                raise C.WinError(C.get_last_error())
            return handle

    def open_record(self, path):
        # Existing fixed metadata only; deny future writers and deletions while read.
        handle = self._open(path, 0x80020000, 1, None, 3, 0x00200000, None)
        if handle in (None, _INVALID_HANDLE):
            raise C.WinError(C.get_last_error())
        return handle


def _entries(root, expected):
    # Never traverse or open any unrecognized entry. Bounded enumeration.
    with os.scandir(root) as names:
        for entry in names:
            if entry.name not in expected:
                raise ValueError("incomplete or ambiguous owner registration")
            expected = expected - {entry.name}
    if expected:
        raise ValueError("incomplete or ambiguous owner registration")


def _encode(volume, identities):
    if (type(volume) is not int or not 0 < volume < 2**64
            or type(identities) is not tuple or len(identities) != 5
            or any(type(pair) is not tuple or len(pair) != 2 or pair[0] != volume
                   or type(pair[1]) is not bytes or len(pair[1]) != 16 or not any(pair[1])
                   for pair in identities) or len(set(identities)) != 5):
        raise ValueError("ambiguous owner identities")
    return _BODY.pack(_MAGIC, volume, *(v for _, v in identities))


def _checked(api, handle, path, sid, volume, *, directory):
    _reviewed_path(api, handle, str(path), directory=directory)
    ident = api.identity(handle)
    if ident[0] != volume or not _private_sddl(api.sddl(handle), sid, directory=directory):
        raise ValueError("unproved owner record")
    return ident


@contextmanager
def _journal(api, base, create):
    root = base / _ROOT
    with ordinary._held_creation_parent(api, base, checked_close=True, create_right=4) as (sid, volume, review):
        review()
        if create:
            api.create_directory(str(root), sid)  # Never open/adopt an existing registration.
        with ExitStack() as held:
            handle = api.open_directory(str(root), read_acl=True)
            held.callback(_checked_close, api, handle)
            ident = _checked(api, handle, root, sid, volume, directory=True)

            def check():
                review()
                if _checked(api, handle, root, sid, volume, directory=True) != ident:
                    raise ValueError("owner registration changed")

            check()
            _entries(root, set() if create else {_ACTIVE})
            yield root, sid, volume, ident, check
            check()


def _pending(api, journal, ids):
    root, sid, volume, root_id, check = journal
    path = root / _PENDING
    check()
    with ExitStack() as held:
        h = api.create_file(str(path), sid)
        held.callback(_checked_close, api, h)
        ident = _checked(api, h, path, sid, volume, directory=False)
        raw = _encode(volume, (root_id, ident, *ids))
        api.persist(h, raw)
        check()
        _entries(root, {_PENDING})


@contextmanager
def _bound(api, journal, name):
    root, sid, volume, root_id, check = journal
    path = root / name
    check()
    _entries(root, {name})
    with ExitStack() as held:
        h = api.open_record(str(path))
        held.callback(_checked_close, api, h)
        ident = _checked(api, h, path, sid, volume, directory=False)
        raw = api.header(h)  # Reads up to 100; the record must be exactly 96.
        if len(raw) != _BODY.size:
            raise ValueError("invalid owner registration")
        tag, stored_volume, *leaf = _BODY.unpack(raw)
        ids = tuple((stored_volume, value) for value in leaf)
        if (tag != _MAGIC or stored_volume != volume or ids[:2] != (root_id, ident)
                or _encode(volume, ids) != raw):
            raise ValueError("owner registration identity mismatch")
        check()
        yield ids[2:]
        check()


def _fresh_lease_image():
    # SQLite writes only in memory here. Refuse builds without serialization;
    # never fall back to opening an unproved file, an old lease, or another path.
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as memory:
        memory.execute("PRAGMA page_size=4096").close()
        memory.execute("PRAGMA main.user_version=1").close()
        raw = memory.serialize()
    if len(raw) != 4096 or not _clean_header(raw[:100]):
        raise ValueError("unavailable empty lease format")
    return raw


@contextmanager
def _new_stage(api, stage, owner):
    # Only this new unpublished slot can use CREATE_NEW and initialize a lease.
    sid, volume, parent_check = owner
    parent_check()
    api.create_directory(str(stage), sid)
    with ExitStack() as held:
        dh = api.open_directory(str(stage), read_acl=True)
        held.callback(_checked_close, api, dh)
        did = _checked(api, dh, stage, sid, volume, directory=True)
        opened = [(stage, dh, did)]
        def review(*, clean=False):
            _native_slot_entries(api, stage, opened, sid, volume, parent_check, clean=clean)

        review()
        _entries(stage, set())
        lease, main = stage / ordinary._LEASE, stage / ordinary._APP
        with ExitStack() as creator:
            wh = api.new_lease_writer(str(lease), sid)
            creator.callback(_checked_close, api, wh)
            identity = _checked(api, wh, lease, sid, volume, directory=False)
            api.persist(wh, _fresh_lease_image())
            # No deletion/replacement window between write handle and pin. This
            # guard allows later real SQLite read/writes but not deletion.
            lh = api.open_app(str(lease))
            held.callback(_checked_close, api, lh)
            if (_checked(api, lh, lease, sid, volume, directory=False) != identity
                    or not _clean_header(api.header(lh))):
                raise ValueError("fresh exclusive lease creation not proved")
            opened.append((lease, lh, identity))
            review()
        mh = api.create_file(str(main), sid)
        held.callback(_checked_close, api, mh)
        mid = _checked(api, mh, main, sid, volume, directory=False)
        opened.append((main, mh, mid))
        review(clean=True)
        if main.stat().st_size != 0:
            raise ValueError("fresh primary not empty")
        yield main, review, (did, identity, mid)
        review(clean=True)


def _paths(confirmed):
    if confirmed is not True or os.name != "nt":
        raise ValueError("explicit Windows account workspace required")
    vendor = ordinary._local_vendor()
    for leaf in (vendor.parent / _ROOT / _PENDING, vendor.parent / _ROOT / _ACTIVE,
                 vendor / _SLOT / ordinary._LEASE,
                 vendor / (".account-pending-" + "0" * 32) / ordinary._LEASE):
        ordinary._local_shape(str(leaf))
    return _AccountNative(), vendor, vendor / _SLOT


@contextmanager
def enroll_new_account_workspace(*, confirmed=False):
    """Create one new protected workspace; no repair of missing or existing state."""
    api, vendor, data = _paths(confirmed)
    # Reject the occupied fixed candidate slot without manufacturing an owner.
    if not ordinary._absent(data):
        raise FileExistsError("refusing an existing account workspace")
    with _journal(api, vendor.parent, True) as journal, ordinary._ordinary_vendor(api, vendor) as owner:
        if owner[:2] != journal[1:3] or not ordinary._absent(data):
            raise ValueError("fresh account workspace unavailable")
        stage = vendor / (".account-pending-" + uuid4().hex)
        ordinary._local_shape(str(stage / "assistant.sqlite.service-lock"))
        with _new_stage(api, stage, owner) as (db, review, ids):
            with ordinary._ordinary_stores(db, review):
                pass  # Only new empty schema in an unpublished stage; no worker or service.
            review(clean=True)
            ordinary._complete_primary(api, db, ids[2])
            _pending(api, journal, ids)
        with _bound(api, journal, _PENDING) as recorded:
            if recorded != ids:
                raise ValueError("fresh owner record changed")
            owner[2]()
            api.publish(str(stage), str(data))  # Same volume, no replacement.
        with ordinary._held_pair(api, data, owner, expected=ids) as (db, review, _):
            ordinary._complete_primary(api, db, ids[2])
            root = journal[0]
            api.publish(str(root / _PENDING), str(root / _ACTIVE))  # last step, no replacement.
            with _bound(api, journal, _ACTIVE) as active:
                if active != ids:
                    raise ValueError("fresh owner activation changed")
                with ordinary._ordinary_stores(db, review) as stores:
                    yield stores


@contextmanager
def reopen_account_workspace(*, confirmed=False):
    """Independent cold admission for the registered slot; never recreate missing state."""
    api, vendor, data = _paths(confirmed)
    with _journal(api, vendor.parent, False) as journal, _bound(api, journal, _ACTIVE) as ids:
        with ordinary._ordinary_vendor(api, vendor, create_missing=False) as owner:
            if owner[:2] != journal[1:3]:
                raise ValueError("owner account or volume changed")
            with ordinary._held_pair(api, data, owner, expected=ids) as (db, review, _):
                ordinary._complete_primary(api, db.with_name(ordinary._LEASE), ids[1])
                ordinary._complete_primary(api, db, ids[2])
                # Workbench must acquire its separate zero-timeout service lease first.
                with ordinary._ordinary_stores(db, review) as stores:
                    yield stores
