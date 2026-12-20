"""Explicit Windows-only creation of an empty local workspace.

This is not launch, migration, ownership of a live Workbench, or phone
authorization. The internal same-call scope only keeps storage identity
while a trusted in-process owner uses the new files. No HTTP or model.
Never inspect the ordinary data directory. An unfinished
stage has no product entry; the final name appears only after publication.
"""
from contextlib import ExitStack, closing, contextmanager
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import sqlite3
from threading import current_thread
from time import monotonic_ns
import uuid

from mobile_windows_app_preflight import _AppNative, _absent_app_sidecars, _clean_header, _reviewed_path
from mobile_windows_private_acl import _INVALID_HANDLE, _bind, _local_shape, _private_sddl

_SLOT = "private-workspace-v1"
_APP = "assistant.sqlite"
_LEASE = _APP + ".service-lock"
_LOCAL_APP_DATA = uuid.UUID("F1B32785-6FBA-4FCF-9D55-7B8E7F157091")
_CREATE_NEW = 1
_READ_WRITE_CONTROL = 0x80000000 | 0x40000000 | 0x00020000
_SHARE_READ_WRITE = 1 | 2
_NORMAL_NO_REPARSE = 0x80 | 0x00200000
_MOVEFILE_WRITE_THROUGH = 8  # Deliberately no REPLACE_EXISTING or COPY_ALLOWED.
_READ_EXECUTE = 0x001200A9 | 0x80000000 | 0x20000000


class _SecurityAttributes(C.Structure):
    _fields_ = [("nLength", W.DWORD), ("lpSecurityDescriptor", C.c_void_p), ("bInheritHandle", W.BOOL)]


def _known_local_data():
    get = _bind(C.WinDLL("shell32"), "SHGetKnownFolderPath", C.c_long, C.c_void_p,
                W.DWORD, W.HANDLE, C.POINTER(C.c_void_p))
    free = _bind(C.WinDLL("ole32"), "CoTaskMemFree", None, C.c_void_p)
    guid = C.create_string_buffer(_LOCAL_APP_DATA.bytes_le)
    pointer = C.c_void_p()
    try:
        # Locate the current principal only, never provision or load a profile.
        if get(guid, 0x4000, None, C.byref(pointer)) != 0 or not pointer:  # KF_FLAG_DONT_VERIFY
            raise OSError("LocalAppData unavailable")
        return C.wstring_at(pointer)
    finally:
        if pointer:
            free(pointer)


class _NativeCreation(_AppNative):
    def __init__(self):
        super().__init__()
        kernel = C.WinDLL("kernel32", use_last_error=True)
        advapi = C.WinDLL("advapi32", use_last_error=True)
        self._make_directory = _bind(kernel, "CreateDirectoryW", W.BOOL,
                                     W.LPCWSTR, C.POINTER(_SecurityAttributes))
        self._move = _bind(kernel, "MoveFileExW", W.BOOL, W.LPCWSTR, W.LPCWSTR, W.DWORD)
        self._decode = _bind(advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW",
                             W.BOOL, W.LPCWSTR, W.DWORD, C.POINTER(C.c_void_p), C.c_void_p)

    @contextmanager
    def attributes(self, sid, *, directory):
        descriptor = C.c_void_p()
        try:
            flags = "OICI" if directory else ""
            if not self._decode(f"O:{sid}D:P(A;{flags};FA;;;{sid})", 1, C.byref(descriptor), None):
                raise C.WinError(C.get_last_error())
            yield _SecurityAttributes(C.sizeof(_SecurityAttributes), descriptor.value, False)
        finally:
            if descriptor:
                self._free(descriptor)

    def create_directory(self, name, sid):
        with self.attributes(sid, directory=True) as attrs:
            if not self._make_directory(name, C.byref(attrs)):
                raise C.WinError(C.get_last_error())

    def create_file(self, name, sid):
        with self.attributes(sid, directory=False) as attrs:
            handle = self._open(name, _READ_WRITE_CONTROL, _SHARE_READ_WRITE, C.byref(attrs),
                                _CREATE_NEW, _NORMAL_NO_REPARSE, None)
            if handle in (None, _INVALID_HANDLE):
                raise C.WinError(C.get_last_error())
            return handle

    def publish(self, staged, final):
        if not self._move(staged, final, _MOVEFILE_WRITE_THROUGH):
            raise C.WinError(C.get_last_error())


def _parent_acl(parts, sid, *, create_right=0x2):
    # Different check from the private leaf ACL (which remains unchanged).
    # The user's existing vendor folder may inherit read-only ACEs. Do not
    # permit any foreign principal to write, rename, alter permissions or
    # become an owner through it. Always reject ambiguous/non-simple ACLs.
    trusted = (sid, "S-1-5-18", "S-1-5-32-544")
    if parts is None or create_right not in (0x2, 0x4):
        return False
    owner, control, entries = parts
    return (owner in trusted and bool(control & 0x4) and not control & 0x0100
            and bool(entries) and any(who == sid and rights & create_right and not flags & 0x8
                                      for flags, rights, who in entries)
            and all(not flags & ~0x1F and (who in trusted or not rights & ~_READ_EXECUTE)
                    for flags, rights, who in entries))


def _checked_close(api, handle):
    if not api.close(handle):
        raise C.WinError(C.get_last_error())


def _held_vendor(api, parent, *, checked_close=False, include_parent_handle=False, create_right=0x2):
    _, parts = _local_shape(str(parent))
    if parts[-1] != "Dottttt":
        raise ValueError("invalid vendor directory")
    return _held_creation_parent(api, parent, checked_close=checked_close,
                                 include_parent_handle=include_parent_handle, create_right=create_right)


@contextmanager
def _held_creation_parent(api, parent, *, checked_close=False, include_parent_handle=False, create_right=0x2):
    """Pin an already chosen local parent under the unchanged ACL policy."""
    drive, parts = _local_shape(str(parent))
    if not api.fixed_ntfs(drive):
        raise ValueError("invalid creation parent")
    with ExitStack() as stack:
        opened, name, sid = [], drive, api.user_sid()
        for i in range(len(parts) + 1):
            handle = api.open_directory(name, read_acl=i == len(parts))
            if checked_close:
                stack.callback(_checked_close, api, handle)
            else:
                stack.callback(api.close, handle)
            _reviewed_path(api, handle, name, directory=True)
            opened.append((handle, name, api.identity(handle)))
            if i != len(parts):
                name += ("" if i == 0 else "\\") + parts[i]

        def recheck():
            for handle, path, identity in opened:
                _reviewed_path(api, handle, path, directory=True)
                if api.identity(handle) != identity:
                    raise ValueError("vendor identity changed")
            if not _parent_acl(api._security_parts(opened[-1][0], max_aces=24), sid, create_right=create_right):
                raise ValueError("ambiguous vendor permissions")

        recheck()
        context = sid, opened[-1][2][0], recheck
        yield (*context, opened[-1][0]) if include_parent_handle else context


def _native_slot_entries(api, slot, opened, sid, volume, parent_recheck, *, clean=True):
    parent_recheck()
    identities = []
    for index, (path, handle, expected) in enumerate(opened):
        is_directory = index == 0
        _reviewed_path(api, handle, str(path), directory=is_directory)
        identity = api.identity(handle)
        if (identity != expected or identity[0] != volume
                or not _private_sddl(api.sddl(handle), sid, directory=is_directory)):
            raise ValueError("private slot no longer matches")
        identities.append(identity)
    if len(set(identities)) != len(identities):
        raise ValueError("ambiguous private slot identity")
    if clean and len(opened) == 3:
        # Includes SQLite super-journal leftovers, not only known sidecars.
        if {entry.name for entry in slot.iterdir()} != {_APP, _LEASE}:
            raise ValueError("unexpected private slot file")
        for path, _, _ in opened[1:]:
            _absent_app_sidecars(api, str(path))


def _joined(db, app, lease, mode):
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("ATTACH DATABASE ? AS lease", (lease.as_uri() + "?mode=" + mode,))
    rows = db.execute("PRAGMA database_list").fetchall()
    if ([(i, schema) for i, schema, _ in rows] != [(0, "main"), (2, "lease")]
            or any((name.replace("/", "\\") if os.name == "nt" else name) != str(expected)
                   for (_, _, name), expected in zip(rows, (app, lease)))
            or any(db.execute(f"PRAGMA {schema}.journal_mode").fetchone() != ("delete",)
                   for schema in ("main", "lease"))):
        raise ValueError("unexpected SQLite workspace")


def _initialize_pair(app, lease, recheck):
    # No mode=rwc and no default file creation by SQLite. Only the two
    # previously created, held, empty files may participate.
    marker = os.urandom(16)  # Paired-workspace correlation, not a capability.
    schemas = (("main", "app"), ("lease", "lease"))
    recheck()
    with closing(sqlite3.connect(app.as_uri() + "?mode=rw", uri=True, timeout=0, isolation_level=None)) as db:
        _joined(db, app, lease, "rw")
        for schema, _ in schemas:
            if db.execute(f"PRAGMA {schema}.page_count").fetchone() != (0,):
                raise ValueError("not empty SQLite workspace")
            db.execute(f"PRAGMA {schema}.synchronous=FULL")
        recheck()
        db.execute("BEGIN IMMEDIATE")
        try:
            for schema, role in schemas:
                if db.execute(f"SELECT 1 FROM {schema}.sqlite_schema LIMIT 1").fetchone() is not None:
                    raise ValueError("not a new SQLite workspace")
                db.execute(f"CREATE TABLE {schema}.private_workspace_marker("
                           "version INTEGER PRIMARY KEY CHECK(version=1), "
                           "marker BLOB NOT NULL CHECK(length(marker)=16), "
                           "role TEXT NOT NULL CHECK(role IN ('app','lease')))")
                db.execute(f"INSERT INTO {schema}.private_workspace_marker VALUES(1,?,?)", (marker, role))
            db.commit()
        except BaseException:
            db.rollback()
            raise
    recheck()
    return marker


def _verify_pair(app, lease, marker, recheck):
    recheck()
    with closing(sqlite3.connect(app.as_uri() + "?mode=ro", uri=True, timeout=0, isolation_level=None)) as db:
        _joined(db, app, lease, "ro")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        for schema, role in (("main", "app"), ("lease", "lease")):
            if db.execute(f"SELECT version, marker, role FROM {schema}.private_workspace_marker LIMIT 2"
                          ).fetchall() != [(1, marker, role)]:
                raise ValueError("private workspace commit did not verify")
        db.rollback()
    recheck()


def _verify_headers(api, opened):
    for path, _, identity in opened[1:]:
        fresh = api.open_app(str(path))
        try:
            _reviewed_path(api, fresh, str(path), directory=False)
            if api.identity(fresh) != identity or not _clean_header(api.header(fresh)):
                raise ValueError("invalid private SQLite header")
        finally:
            api.close(fresh)


def _verify_published(api, slot, expected, marker, sid, volume, parent_recheck):
    with _hold_published(api, slot, expected, marker, sid, volume, parent_recheck):
        pass


@contextmanager
def _hold_published(api, slot, expected, marker, sid, volume, parent_recheck, *, checked_close=False):
    # We never adopt an arbitrary directory that happens to have two similar
    # database files. Only this invocation's exact staging identities match.
    # Assumes no arbitrary same-user code (owner's own process principal).
    with ExitStack() as stack:
        parent_recheck()
        paths = (slot, slot / _APP, slot / _LEASE)
        if len(expected) != len(paths):
            raise ValueError("incomplete creation identities")
        opened = []
        for index, (path, identity) in enumerate(zip(paths, expected)):
            handle = api.open_directory(str(path), read_acl=True) if index == 0 else api.open_app(str(path))
            if checked_close:
                stack.callback(_checked_close, api, handle)
            else:
                stack.callback(api.close, handle)
            _reviewed_path(api, handle, str(path), directory=index == 0)
            if api.identity(handle) != identity:
                raise ValueError("published workspace identity changed")
            opened.append((path, handle, identity))

        def recheck():
            _native_slot_entries(api, slot, opened, sid, volume, parent_recheck)

        recheck()
        _verify_headers(api, opened)
        _verify_pair(paths[1], paths[2], marker, recheck)

        def review_owned():
            # The running app can create legitimate rollback journals or
            # its own artifacts. Do not rerun pristine-preopen checks or SQL.
            _native_slot_entries(api, slot, opened, sid, volume, parent_recheck, clean=False)

        yield recheck, review_owned


def _slot_absent(api, final):
    try:
        existing = api.open(str(final))  # Presence only. No bytes or ACL.
    except FileNotFoundError as error:
        if error.winerror == 2:
            return True
        raise
    api.close(existing)
    return False


def _provision(parent, api, *, retain=None):
    final = parent / _SLOT
    _local_shape(str(final / _LEASE))  # Preserve safe app/lease separator and length bounds.
    with ExitStack() as guards:
        sid, volume, parent_recheck = guards.enter_context(
            _held_vendor(api, parent, checked_close=retain is not None))
        if not _slot_absent(api, final):
            return "slot_exists"
        # Same directory/volume. A failed or abandoned stage is never found
        # by ordinary startup or a later explicit invocation. Never delete it
        # or adopt its contents, and never replace a published directory.
        staged = parent / (".private-unpublished-" + uuid.uuid4().hex)
        _local_shape(str(staged / _LEASE))
        try:
            api.create_directory(str(staged), sid)
        except OSError:
            return "workspace_unavailable"
        try:
            with ExitStack() as stage_guard:
                directory = api.open_directory(str(staged), read_acl=True)
                stage_guard.callback(api.close, directory)
                opened = [(staged, directory, api.identity(directory))]

                def recheck():
                    _native_slot_entries(api, staged, opened, sid, volume, parent_recheck)

                recheck()
                for base in (_APP, _LEASE):
                    path = staged / base
                    handle = api.create_file(str(path), sid)
                    stage_guard.callback(api.close, handle)
                    opened.append((path, handle, api.identity(handle)))
                    recheck()
                app, lease = opened[1][0], opened[2][0]
                marker = _initialize_pair(app, lease, recheck)
                _verify_headers(api, opened)
                _verify_pair(app, lease, marker, recheck)
                expected = tuple(identity for _, _, identity in opened)
            # Windows cannot rename while the child paths have no-delete
            # handles. The non-foreign-writable parent remains pinned.
            parent_recheck()
            try:
                api.publish(str(staged), str(final))
            except OSError as error:
                if error.winerror in (80, 183):  # No-replace collision.
                    return "slot_exists"
                # Some Windows versions map an occupied destination to
                # ACCESS_DENIED instead of ALREADY_EXISTS. Never delete.
                return "creation_incomplete" if _slot_absent(api, final) else "slot_exists"
            if retain is None:
                _verify_published(api, final, expected, marker, sid, volume, parent_recheck)
            else:
                # No bridge across MoveFileEx. The earlier phase preserves
                # same-call native IDs; keep the original verified final handles
                # together with the protected parent through Backend teardown.
                preopen, review = guards.enter_context(
                    _hold_published(api, final, expected, marker, sid, volume, parent_recheck, checked_close=True))
                owner = _PrivateWorkspaceFirstOpen(final / _APP, preopen, review)
                retain.enter_context(guards.pop_all())
                return owner
        except (OSError, ValueError, sqlite3.Error):
            return "creation_incomplete"
    return "created_local_only"


class _PrivateWorkspaceFirstOpen:
    """Owner-thread witness for the new slot, never stored or returned to UI."""

    def __init__(self, app, preopen, review):
        self._binding = (os.getpid(), current_thread())
        self._deadline = monotonic_ns() + 1_000_000_000
        self._pending = (app, preopen, review)
        self._active = False

    def _is_owner(self):
        return self._binding == (os.getpid(), current_thread())

    def retire(self):
        self._pending = None
        self._active = False

    @contextmanager
    def open(self):
        pending = self._pending
        if not self._is_owner() or pending is None:
            raise ValueError("independent workspace opening no longer available")
        self._pending = None  # A failed attempt must also consume it.
        app, preopen, review = pending
        if monotonic_ns() >= self._deadline:
            raise ValueError("independent workspace opening expired")
        preopen()
        if monotonic_ns() >= self._deadline:
            raise ValueError("independent workspace opening expired")

        self._active = True

        def current():
            if not self._active or not self._is_owner():
                raise ValueError("independent workspace owner retired")
            review()

        try:
            yield app, current
        finally:
            try:
                current()
            finally:
                self.retire()


def _local_vendor():
    folder = _known_local_data()
    _local_shape(folder)
    if folder != os.environ.get("LOCALAPPDATA"):
        # Avoid using a different Windows profile than the ordinary launcher.
        raise ValueError("unexpected LocalAppData")
    return Path(folder) / "Dottttt"


@contextmanager
def _new_private_workspace_owner(*, confirmed=False):
    if confirmed is not True or os.name != "nt":
        raise ValueError("explicit Windows workspace creation required")
    with ExitStack() as lifetime:
        claim = _provision(_local_vendor(), _NativeCreation(), retain=lifetime)
        if type(claim) is not _PrivateWorkspaceFirstOpen:
            # Status text, preexisting layout and markers are not permission.
            raise ValueError("independent workspace could not be created for first open")
        lifetime.callback(claim.retire)
        yield claim


def create_windows_private_workspace(*, confirmed=False):
    """Return only a fixed outcome code. No path, grant, socket or model."""
    if confirmed is not True:
        return "confirmation_required"
    if os.name != "nt":
        return "unsupported_platform"
    try:
        return _provision(_local_vendor(), _NativeCreation())
    except (OSError, ValueError, sqlite3.Error):
        return "workspace_unavailable"
