"""Source-only inspection of one explicitly selected ordinary backup. Never restore."""
from contextlib import ExitStack, closing, contextmanager
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass
from hashlib import sha256
import os
import sqlite3
from time import monotonic

from mobile_windows_app_preflight import _AppNative, _clean_header, _reviewed_path
from mobile_windows_private_acl import _FileInfo, _INVALID_HANDLE, _local_shape, _private_sddl
from mobile_windows_private_workspace import _APP, _checked_close, _held_creation_parent, _held_vendor, _local_vendor
from windows_ordinary_backup import (
    _BACKUP_NAME, _COPY_SECONDS, _MAX_BYTES, _LEGACY_MUST_BE_EMPTY, _MUST_BE_EMPTY, _backup_leaf, _schema,
)
from windows_ordinary_backup_schema import V1, V2, V3, V4


@dataclass(frozen=True, slots=True)
class OrdinaryBackupSummary:
    """Format and integrity observed at selection time; no provenance/restore token."""
    conversations: int
    messages: int


@dataclass(frozen=True, slots=True, repr=False)
class _SelectedSnapshotBinding:
    """Private comparison value, never a grant or proof of origin."""
    leaf: str
    sid: str
    known_folder: tuple
    vendor: tuple
    directory: tuple
    main: tuple
    size: int
    digest: bytes


class _BackupReader(_AppNative):
    def open_selected(self, path):
        # GENERIC_READ + READ_CONTROL, FILE_SHARE_READ only, OPEN_EXISTING,
        # OPEN_REPARSE_POINT. Refuse an open writer; never follow a junction.
        h = self._open(path, 0x80020000, 1, None, 3, 0x00200000, None)
        if h in (None, _INVALID_HANDLE):
            raise C.WinError(C.get_last_error())
        return h

    def read_image(self, handle, check_time):
        info = _FileInfo()
        if not self._info(handle, C.byref(info)):
            raise C.WinError(C.get_last_error())
        size = info.size_high << 32 | info.size_low
        if not 100 <= size <= _MAX_BYTES:
            raise ValueError("unsupported image size")
        # Check the fixed rollback-mode header first, on the same handle.
        header = self.header(handle)
        if not _clean_header(header):
            raise ValueError("unsupported image header")
        image = bytearray(size)
        image[:100] = header
        offset = 100
        while offset < size:
            check_time()
            want = min(size - offset, 1024 * 1024)
            buf = (C.c_char * want).from_buffer(image, offset)
            n = W.DWORD()
            if not self._read(handle, buf, want, C.byref(n), None) or n.value != want:
                raise ValueError("incomplete selected image")
            offset += want
        return image


@contextmanager
def _validated_image(image, check_time):
    if not 100 <= len(image) <= _MAX_BYTES or not _clean_header(image[:100]):
        raise ValueError("unsupported image")
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        # Never hand SQLite a filesystem path: no original, lease, sidecars or
        # persistent temp files are opened by the SQL engine, even on failure.
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.deserialize(image)
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 64 * 1024)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_BYTES)
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)

        def progress():
            try:
                check_time()
            except TimeoutError:
                return 1
            return 0

        db.set_progress_handler(progress, 1000)
        check_time()
        if (db.execute("PRAGMA database_list").fetchall() != [(0, 'main', '')]
                or db.execute("PRAGMA temp_store").fetchone() != (2,)
                or db.execute("PRAGMA trusted_schema").fetchone() != (0,)
                or db.execute("PRAGMA query_only").fetchone() != (1,)
                or (db.execute("PRAGMA page_size").fetchone()[0]
                    * db.execute("PRAGMA page_count").fetchone()[0] != len(image))
                or db.execute("PRAGMA main.user_version").fetchone() != (0,)
                or db.execute("PRAGMA main.application_id").fetchone() != (0,)
                or (schema := _schema(db)) not in (V1, V2, V3, V4)):
            raise ValueError("unsupported ordinary schema")
        if (any(db.execute(f"SELECT 1 FROM main.{table} LIMIT 1").fetchone()
                for table in (_MUST_BE_EMPTY if schema in (V3, V4) else _LEGACY_MUST_BE_EMPTY))
                or db.execute("PRAGMA main.integrity_check(1)").fetchone() != ('ok',)
                or db.execute("PRAGMA main.foreign_key_check").fetchone() is not None):
            raise ValueError("ordinary data format not verified")
        yield db
        check_time()


def _check_image(image, check_time):
    # The summary path never selects a title, identifier, message body or config.
    with _validated_image(image, check_time) as db:
        result = OrdinaryBackupSummary(db.execute("SELECT COUNT(*) FROM main.assistant_threads").fetchone()[0],
                                       db.execute("SELECT COUNT(*) FROM main.assistant_messages").fetchone()[0])
    return result


@contextmanager
def _held_selected_snapshot(api, vendor, leaf, *, bind):
    leaf = _backup_leaf(leaf)
    folder = vendor / leaf
    path = folder / _APP
    _local_shape(str(path))
    deadline = monotonic() + _COPY_SECONDS

    def in_budget():
        if monotonic() >= deadline:
            raise TimeoutError("inspection budget ended")

    with ExitStack() as held:
        # Review both existing parents just like the producer; these helpers
        # request metadata/list access only. No create-if-missing fallback.
        parent_options = {"checked_close": True, "create_right": 4}
        if bind:
            parent_options["include_parent_handle"] = True
        anchor = held.enter_context(_held_creation_parent(api, vendor.parent, **parent_options))
        owner = held.enter_context(_held_vendor(api, vendor, **parent_options))
        if owner[:2] != anchor[:2]:
            raise ValueError("profile mismatch")
        if bind:
            anchor_id, owner_id = api.identity(anchor[3]), api.identity(owner[3])
            if anchor_id == owner_id or anchor_id[0] != anchor[1] or owner_id[0] != owner[1]:
                raise ValueError("ambiguous selection parents")
        directory = api.open_directory(str(folder), read_acl=True)
        held.callback(_checked_close, api, directory)

        def verify(handle, name, is_dir):
            _reviewed_path(api, handle, str(name), directory=is_dir)
            ident = api.identity(handle)
            if ident[0] != owner[1] or not _private_sddl(api.sddl(handle), owner[0], directory=is_dir):
                raise ValueError("unreviewed selection")
            return ident

        def only_main():
            # Do not enumerate the vendor or follow any child links. Refuse
            # companion/authority material without reading a second file.
            with os.scandir(folder) as entries:
                first = next(entries, None)
                if first is None or first.name != _APP or next(entries, None) is not None:
                    raise ValueError("not a single-file backup")

        directory_id = verify(directory, folder, True)
        only_main()
        child = api.open_selected(str(path))
        held.callback(_checked_close, api, child)
        child_id = verify(child, path, False)
        if child_id == directory_id or (bind and len({anchor_id, owner_id, directory_id, child_id}) != 4):
            raise ValueError("ambiguous selection")

        def review():
            in_budget()
            anchor[2]()
            owner[2]()
            if bind and (api.identity(anchor[3]), api.identity(owner[3])) != (anchor_id, owner_id):
                raise ValueError("selection parents changed")
            if verify(directory, folder, True) != directory_id or verify(child, path, False) != child_id:
                raise ValueError("selection changed")
            only_main()

        review()
        image = api.read_image(child, in_budget)
        review()
        binding = None
        if bind:
            digest = sha256(image).digest()
            review()
            binding = _SelectedSnapshotBinding(leaf, owner[0], anchor_id, owner_id, directory_id,
                                               child_id, len(image), digest)
        yield image, in_budget, binding
        review()


@contextmanager
def _held_selected_image(api, vendor, leaf):
    # Keep the existing summary/projection paths and witness contract intact.
    with _held_selected_snapshot(api, vendor, leaf, bind=False) as (image, in_budget, _):
        yield image, in_budget


def _selected(api, vendor, leaf):
    with _held_selected_image(api, vendor, leaf) as (image, in_budget):
        result = _check_image(image, in_budget)
    return result


def inspect_selected_ordinary_backup(leaf=None, *, confirmed=False):
    """Explicit trusted local selection, current fixed KnownFolder only.

    No default lookup, URI/path handout, reuse of observed IDs, restoration,
    runner, proof of who made the backup, or future authorization. None means
    not inspected/verified; all outcomes intentionally reveal no private data.
    """
    if (confirmed is not True or os.name != 'nt' or type(leaf) is not str
            or _BACKUP_NAME.fullmatch(leaf) is None):
        return None
    try:
        return _selected(_BackupReader(), _local_vendor(), leaf)
    except (OSError, ValueError, sqlite3.Error, AttributeError, OverflowError):
        return None
