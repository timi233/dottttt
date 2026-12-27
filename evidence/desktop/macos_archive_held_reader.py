"""Source-only synthetic held-FD result decoder, not a file acquisition API.

A caller must ultimately prove independent native acquisition, actual helper
identity and bounded completion. This decoder can only verify the exact
claimed identity, bytes, digest, strictly bounded v1 format and exit data of a
synthetic fixture. It cannot establish that those values came from an OS
picker or a real verified child. Do not pass user archives or credentials.
"""
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import struct

from evidence.desktop.macos_archive_bytes_review_candidate import LiteralHistory
from ordinary_history_archive import MAX_FILE_BYTES, ArchiveLocationRefused, decode_history


_FRAME = struct.Struct(">8sQQI32s")
_MAGIC = b"PAHREAD1"


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class HeldArchiveReview:
    file_identity: tuple[int, int]
    byte_count: int
    sha256: str
    literal: LiteralHistory


def read_archive(*_args, **_kwargs):
    """Deliberately unavailable ordinary/native file entry; no override."""
    raise ArchiveLocationRefused("此版本尚未开放 macOS 文件归档读取。")


def review_held_archive_frame(returncode, stdout, stderr, *, expected_identity, synthetic_fixture=False):
    """Accept only exact clean fixture exit and bounded digest-labeled bytes."""
    if (synthetic_fixture is not True or type(returncode) is not int or returncode != 0
            or type(stdout) is not bytes or not _FRAME.size < len(stdout) <= _FRAME.size + MAX_FILE_BYTES
            or type(stderr) is not bytes or stderr != b""
            or type(expected_identity) is not tuple or len(expected_identity) != 2
            or any(type(value) is not int or not 1 <= value < 2**64 for value in expected_identity)):
        return None
    magic, dev, ino, size, digest = _FRAME.unpack_from(stdout)
    if (magic != _MAGIC or (dev, ino) != expected_identity
            or not 1 <= size <= MAX_FILE_BYTES or len(stdout) != _FRAME.size + size):
        return None
    raw = stdout[_FRAME.size:]
    if not compare_digest(sha256(raw).digest(), digest):
        return None
    try:
        title, rows = decode_history(raw)
    except ValueError:
        return None
    return HeldArchiveReview(expected_identity, size, digest.hex(), LiteralHistory(title, rows))
