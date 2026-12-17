"""Candidate-only Windows ordinary-data first creation; no launcher caller.

Only a locally confirmed, create-only operation against an existing, held
vendor directory. No database or permission changes to any existing entry.
The returned observation is not a workspace/phone grant or an open path.
"""
from contextlib import ExitStack
import ctypes as C
from ctypes import wintypes as W
import os
import re

from mobile_windows_app_preflight import _reviewed_path
from mobile_windows_private_acl import _INVALID_HANDLE, _SID, _bind, _local_shape, _private_sddl
from mobile_windows_private_workspace import (
    _NativeCreation, _SecurityAttributes, _checked_close, _held_vendor,
)

_DATA = "data"
_VOLUME_PREFIX = re.compile(
    r"^\\\\\?\\Volume\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}\\"
)


class _OrdinaryDataNative(_NativeCreation):
    def __init__(self):
        super().__init__()
        # Windows 11 24H2 / Server 2025 or newer. Never use CreateDirectoryW
        # as fallback: it cannot return the identity of what it just created.
        kernel = C.WinDLL("kernel32", use_last_error=True)
        self._create_pinned = _bind(
            kernel, "CreateDirectory2W", W.HANDLE, W.LPCWSTR, W.DWORD,
            W.DWORD, W.DWORD, C.POINTER(_SecurityAttributes),
        )

    def volume_path(self, handle):
        buf = C.create_unicode_buffer(512)
        size = self._final(handle, buf, len(buf), 1)  # VOLUME_NAME_GUID
        if not 0 < size < len(buf):
            raise ValueError("canonical volume path unavailable")
        return buf.value

    def create_ordinary_data(self, path, sid):
        with self.attributes(sid, directory=True) as attrs:
            # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | READ_CONTROL.
            # Share read/write but never delete. DISALLOW_PATH_REDIRECTS.
            handle = self._create_pinned(path, 0x20081, 3, 1, C.byref(attrs))
            if handle in (None, _INVALID_HANDLE):
                raise C.WinError(C.get_last_error())
            return handle


def _create_under_held_vendor(api, parent, sid, volume, recheck, parent_handle, *, confirmed=False):
    """Internal test seam; the caller must retain _held_vendor throughout."""
    if confirmed is not True:
        return "confirmation_required"

    raw_parent = str(parent)
    path = raw_parent + "\\" + _DATA
    create_succeeded = False
    try:
        _, parts = _local_shape(path)
        if (parts[-2:] != ["Dottttt", _DATA] or type(sid) is not str
                or _SID.fullmatch(sid) is None):
            return "workspace_unavailable"
        recheck()
        parent_identity = api.identity(parent_handle)
        if parent_identity[0] != volume:
            return "workspace_unavailable"
        volume_parent = api.volume_path(parent_handle)
        prefix = _VOLUME_PREFIX.match(volume_parent)
        if prefix is None or volume_parent[prefix.end():] != raw_parent[3:]:
            return "workspace_unavailable"
        # Bind the create to the pinned parent's volume rather than resolving
        # its DOS drive alias again. All named ancestors remain held.
        volume_child = volume_parent + "\\" + _DATA
        recheck()

        with ExitStack() as handles:
            try:
                created = api.create_ordinary_data(volume_child, sid)
            except OSError as error:
                # Do not probe or open an occupied ordinary directory.
                if getattr(error, "winerror", None) in (80, 183):
                    return "data_exists"
                raise
            create_succeeded = True
            handles.callback(_checked_close, api, created)
            recheck()
            identity = api.identity(created)
            if identity[0] != volume or identity == parent_identity:
                raise ValueError("new ordinary data has unexpected native identity")

            def review(handle):
                _reviewed_path(api, handle, path, directory=True)
                if (api.identity(handle) != identity or api.volume_path(handle) != volume_child
                        or not _private_sddl(api.sddl(handle), sid, directory=True)):
                    raise ValueError("new ordinary data identity or ACL unproved")

            review(created)
            recheck()
            reopened = api.open_directory(path, read_acl=True)
            handles.callback(_checked_close, api, reopened)
            review(reopened)
            recheck()
        return "created_private_candidate"
    except (OSError, ValueError, TypeError, AttributeError):
        # No path delete/repair on failure. If an atomic create succeeded but
        # proof failed, a directory may remain; it is not safe to adopt.
        return "creation_incomplete" if create_succeeded else "workspace_unavailable"


def _create_windows_ordinary_data_candidate(vendor, *, confirmed=False):
    """No application entry point. The internal caller supplies an existing vendor."""
    if confirmed is not True:
        return "confirmation_required"
    if os.name != "nt":
        return "unsupported_platform"
    try:
        api = _OrdinaryDataNative()
    except (OSError, AttributeError):
        return "native_create_unsupported"
    result = "workspace_unavailable"
    entered = False
    try:
        with _held_vendor(api, vendor, checked_close=True, include_parent_handle=True,
                          create_right=0x4) as held:
            entered = True
            result = _create_under_held_vendor(api, vendor, *held, confirmed=confirmed)
    except (OSError, ValueError, TypeError, AttributeError):
        if not entered:
            return "workspace_unavailable"
        return ("creation_incomplete" if result in ("created_private_candidate", "creation_incomplete")
                else "guard_cleanup_unproved")
    return result
