"""Unshipped macOS export bridge. No chooser, archive reader, app route or compiler.

The trusted caller retains both directory leases throughout this operation. The
first must come from the *current* workspace; the second is independently held
after review of that workspace's direct archives folder and a specific new name.
The fixed expected workspace address must come from that same independent lease;
it cannot be a picker hint or a newly resolved location after launch.
A caller must never derive authority by reopening an arbitrary user-given path.
"""
import array
import ctypes
import os
import re
import socket
import stat
import struct
import sys
import time
import unicodedata

from ordinary_history_archive import (ArchiveLocationRefused, ArchivePublicationUnconfirmed,
                                      decode_history, encode_history)

# Reserved historical release placeholders. Not consulted by the public
# hard-refusal entry even if populated: an identity failure was observed.
_BUILD_HELPER = None
_BUILD_CDHASH = None
_BASENAME = 'macos_archive_capability_writer'
_REFUSAL = '没有通过本机归档导出核验，未发送会话内容。'
_UNKNOWN = '未能确认是否已保存；请先核对选定的文件，不会自动重试。'


def export_archive(anchor_fd, selected_fd, relative_directory, leaf, data, *, anchor_absolute):
    """Reserved, disabled candidate entry. A signed frozen product does not exist."""
    # An actual native run admitted a wrong CDHash under launchRequirement.
    # The source-only QA seam below is not adequate evidence for confidential
    # data, even if later static and live identity tests pass. No runtime pin,
    # build constant or symbol availability can enable this public entry.
    raise ArchiveLocationRefused('此版本尚未开放 macOS 会话导出。')


def _packet(directory, leaf, data):
    if (type(directory) is not str or directory != 'archives' or type(leaf) is not str
            or not leaf.endswith('.json') or leaf.startswith('.') or len(leaf) > 255
            or any(c in '/:\\' or unicodedata.category(c) in ('Cc','Cf','Cs','Zl','Zp')
                   for c in leaf)):
        raise ArchiveLocationRefused(_REFUSAL)
    raw = leaf.encode('utf-8')
    if len(raw) > 255:
        raise ArchiveLocationRefused(_REFUSAL)
    if type(data) is not bytes:
        raise ValueError('归档必须为不可变的标准文本格式。')
    if encode_history(*decode_history(data)) != data:
        raise ValueError('归档不是标准格式。')
    return (b'PAARCHW1' + struct.pack('>HHI', 8, len(raw), len(data))
            + b'archives' + raw + data)


def _anchor_claim(path):
    # Expected name is from the live workspace lease, never a selected hint,
    # never queried afresh from a held FD after the helper has started.
    try:
        name = os.fspath(path)
        if (type(name) is not str or len(name)>=1024 or not name.startswith('/') or
                any(part in ('', '.', '..') for part in name[1:].split('/')) or
                any(unicodedata.category(c) in ('Cc','Cf','Cs','Zl','Zp') for c in name)):
            raise ValueError
        raw = os.fsencode(name)
        if not 1 <= len(raw) < 1024:
            raise ValueError
        return name, b'PAANCHR1' + struct.pack('>H',len(raw)) + raw
    except (TypeError, ValueError):
        raise ArchiveLocationRefused(_REFUSAL) from None


def _directories(anchor, selected, expected):
    # Metadata only. Do not open arbitrary target names or duplicate an
    # arbitrary descriptor (closing a duplicate of a SQLite file loses locks).
    try:
        if (any(type(fd) is not int or fd < 3 for fd in (anchor,selected))
                or anchor == selected or os.get_inheritable(anchor) or os.get_inheritable(selected)):
            raise ValueError
        a, s = os.fstat(anchor), os.fstat(selected)
        if (any(not stat.S_ISDIR(d.st_mode) or stat.S_IMODE(d.st_mode) != 0o700
                or d.st_uid != os.geteuid() or not d.st_ino for d in (a,s))
                or a.st_dev != s.st_dev or os.path.samestat(a,s)
                or not os.path.samestat(a,os.stat(expected, follow_symlinks=False))
                or not os.path.samestat(s,os.stat('archives', dir_fd=anchor, follow_symlinks=False))):
            raise ValueError
    except (OSError, ValueError):
        raise ArchiveLocationRefused(_REFUSAL) from None


def _native_api(native):
    try:
        start = native.pa_archive_launch_v1
        start.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int32]
        start.restype = ctypes.c_void_p
        attest = native.pa_archive_attest_v1
        attest.argtypes = [ctypes.c_void_p]
        attest.restype = ctypes.c_int32
        finish = native.pa_archive_finish_v1
        finish.argtypes = [ctypes.c_void_p, ctypes.c_int32]
        finish.restype = ctypes.c_int32
        return start, attest, finish
    except (AttributeError, OSError):
        raise ArchiveLocationRefused(_REFUSAL) from None


def _export_from_layout(anchor_fd, selected_fd, relative_directory, leaf, data,
                        helper_path, cdhash_hex, native, *, anchor_absolute, _before_body=None):
    """Source-only synthetic QA seam; never pass confidential/user data to it.

    Static and dynamic native checks are required, not a proven execution or
    peer-authentication boundary. The ordinary entry remains hard disabled.
    """
    if sys.platform != 'darwin':
        raise ArchiveLocationRefused(_REFUSAL)
    helper = os.fspath(helper_path)
    if (type(helper) is not str or not helper.startswith('/') or '\0' in helper
            or os.path.basename(helper) != _BASENAME or os.path.normpath(helper) != helper
            or type(cdhash_hex) is not str or not re.fullmatch('[0-9a-f]{40}', cdhash_hex)):
        raise ArchiveLocationRefused(_REFUSAL)
    packet = _packet(relative_directory, leaf, data)
    expected, claim = _anchor_claim(anchor_absolute)
    _directories(anchor_fd, selected_fd, expected)
    pin = (ctypes.c_uint8 * 20).from_buffer_copy(bytes.fromhex(cdhash_hex))
    start, attest, finish = _native_api(native)
    rc, disclosed = None, False
    deadline = time.monotonic() + 20
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with parent, child:
        # Foundation receives a private, empty communication endpoint only.
        handle = start(os.fsencode(helper), pin, child.fileno())
        child.close()  # crucial: no stray local receiver to mask dead helper
        if not handle:
            raise ArchiveLocationRefused(_REFUSAL)
        try:
            parent.settimeout(max(0, deadline - time.monotonic()))
            if parent.recv(1) != b'M' or attest(handle) != 0:
                raise ArchiveLocationRefused(_REFUSAL)
            _directories(anchor_fd, selected_fd, expected)
            rights = array.array('i', (anchor_fd, selected_fd))
            parent.settimeout(max(0, deadline - time.monotonic()))
            if parent.sendmsg([b'D'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights)]) != 1:
                raise ArchiveLocationRefused(_REFUSAL)
            parent.settimeout(max(0, deadline - time.monotonic()))
            parent.sendall(claim)
            parent.settimeout(max(0, deadline - time.monotonic()))
            if parent.recv(1) != b'A' or attest(handle) != 0:
                raise ArchiveLocationRefused(_REFUSAL)
            _directories(anchor_fd, selected_fd, expected)
            # Optional *source-only* reviewed-owner lease recheck; never a
            # browser-supplied callback or substitute for native attestation.
            # Legacy synthetic fixtures remain raw seam controls only.
            if _before_body is not None and _before_body() is not True:
                raise ArchiveLocationRefused(_REFUSAL)
            disclosed = True
            parent.settimeout(max(0, deadline - time.monotonic()))
            parent.sendall(packet)
            parent.shutdown(socket.SHUT_WR)
        except OSError:
            error = ArchivePublicationUnconfirmed(_UNKNOWN) if disclosed else ArchiveLocationRefused(_REFUSAL)
            raise error from None
        finally:
            parent.close()  # even refusal/exception unblocks the trusted helper
            rc = finish(handle, max(0, int((deadline - time.monotonic()) * 1000)))
    if rc == 0:
        try:
            _directories(anchor_fd, selected_fd, expected)
        except ArchiveLocationRefused:
            raise ArchivePublicationUnconfirmed(_UNKNOWN) from None
        return
    if rc == 11:
        raise FileExistsError('文件已存在，未覆盖。')
    if rc == 12:
        raise ArchiveLocationRefused('本机写入条件未通过，未发布归档。')
    raise ArchivePublicationUnconfirmed(_UNKNOWN)
