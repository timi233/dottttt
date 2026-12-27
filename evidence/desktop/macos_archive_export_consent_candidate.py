"""Unshipped owner-review and one-use export handoff candidate.

A trusted local fixture supplies a versioned snapshot reader, its exact live
owner token and independently pinned directory FDs (not a user's path, not
a live NativeWorkspacePin lease retained across a dialog). No opening or
closing descriptors, reading files, compiler, network, publisher or product
entry here. A permit is private intent and never authority to launch a native
child or release confidential content. Only the separately staged synthetic
bridge seam below can exercise the one-shot transport.
"""
from dataclasses import dataclass
from hashlib import sha256
import os
import re
import stat
from threading import Lock, get_ident
from time import monotonic

from ordinary_history_archive import ArchiveLocationRefused, ArchivePublicationUnconfirmed, encode_history
from evidence.desktop import macos_archive_export_bridge as bridge


_REVIEW_SECONDS = 30.0
_REFUSED = "导出核对已失效，未发送会话内容。"
_UNKNOWN = "写入授权或工作区已变化，无法确认归档结果；请先核对原文件，不会重试。"


@dataclass(frozen=True, slots=True, repr=False)
class ExportSnapshot:
    thread_id: str
    selection_epoch: int
    thread_stamp: bytes
    row_ids: tuple
    title: str
    messages: tuple


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class ExportReview:
    thread_id: str
    selection_epoch: int
    title: str
    messages: tuple
    anchor_absolute: str
    leaf: str
    byte_count: int
    sha256: str


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class ExportPermit:
    """Opaque, in-process local intent. Cannot write or expose bytes."""

    _identity: object


@dataclass(frozen=True, slots=True, repr=False)
class _State:
    owner: object
    snapshot: ExportSnapshot
    data: bytes
    directories: tuple
    siblings: bytes
    leaf: str


def _encode(snapshot):
    if (type(snapshot) is not ExportSnapshot or type(snapshot.thread_id) is not str
            or re.fullmatch("[0-9a-f]{32}", snapshot.thread_id) is None
            or type(snapshot.selection_epoch) is not int or not 0 <= snapshot.selection_epoch < 1 << 63
            or type(snapshot.thread_stamp) is not bytes or len(snapshot.thread_stamp) != 32
            or type(snapshot.row_ids) is not tuple or type(snapshot.messages) is not tuple
            or not 1 <= len(snapshot.row_ids) == len(snapshot.messages) <= 500
            or any(type(value) is not int or not 0 < value < 1 << 63 for value in snapshot.row_ids)
            or tuple(sorted(set(snapshot.row_ids))) != snapshot.row_ids
            or any(type(row) is not tuple for row in snapshot.messages)):
        raise ValueError(_REFUSED)
    return encode_history(snapshot.title, snapshot.messages)


@dataclass(frozen=True, slots=True)
class _DirectoryStamp:
    identity: tuple
    count: int
    version: tuple


def _dir_stamp(info):
    return _DirectoryStamp(
        (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
         getattr(info, "st_gen", 0), getattr(info, "st_flags", 0)),
        info.st_nlink, (info.st_ctime_ns, info.st_mtime_ns))


class ExportConsentSession:
    """Metadata-only review, exact owner/snapshot/target, one local intent.

    Construct and review on the trusted native owner's same thread. The
    trusted reader supplies exact independently reconciled source stamps;
    this class doesn't create those stamps or query an arbitrary thread id.
    Directory FDs are independently owned by the caller throughout this
    disposable test lifecycle. Do not hold a synchronous NativeWorkspacePin
    lease across UI waits, or invoke callbacks under a borrowed Pin lock.
    The actual native owner/custody integration remains a separate blocker.
    """

    def __init__(self, *, snapshot_reader, current_owner, anchor_fd, selected_fd, anchor_absolute):
        if (not callable(snapshot_reader) or not callable(current_owner)
                or type(anchor_absolute) is not str):
            raise ArchiveLocationRefused(_REFUSED)
        self._read, self._owner = snapshot_reader, current_owner
        self._directory = anchor_fd, selected_fd, bridge._anchor_claim(anchor_absolute)[0]
        self._pid, self._thread = os.getpid(), get_ident()
        self._lock, self._generation = Lock(), object()
        self._review = self._permit = self._state = None
        self._deadline = 0.0

    def _local(self):
        return os.getpid() == self._pid and get_ident() == self._thread

    def _directories(self, leaf, *, before_publication, published_size):
        anchor, selected, expected = self._directory
        bridge._directories(anchor, selected, expected)
        def stamps():
            return tuple(_dir_stamp(os.fstat(fd)) for fd in (anchor, selected))
        original = stamps()
        # Only directly held directory entries; never open or inspect sibling
        # content. Keep a bounded digest of names + inode numbers, not a list of
        # other archive names in the review or diagnostics.
        entries = []
        with os.scandir(selected) as listing:
            for entry in listing:
                if entry.name == leaf:
                    continue
                if len(entries) >= 512 or not entry.inode():
                    raise ArchiveLocationRefused(_REFUSED)
                entries.append((os.fsencode(entry.name), entry.inode()))
        membership = sha256()
        for name, inode in sorted(entries):
            membership.update(len(name).to_bytes(2, 'big') + name + inode.to_bytes(8, 'big'))
        if before_publication or published_size is not None:
            # No file open, cleanup or retry; a zero native receipt additionally
            # requires observable metadata for the *same* reviewed leaf. Only
            # the native helper, not this owner-side metadata, verifies bytes.
            try:
                info = os.stat(leaf, dir_fd=selected, follow_symlinks=False)
            except FileNotFoundError:
                if not before_publication:
                    raise ArchiveLocationRefused(_REFUSED) from None
            else:
                if (before_publication or not stat.S_ISREG(info.st_mode)
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid()
                        or info.st_dev != original[1].identity[0] or not info.st_ino
                        or info.st_nlink != 1 or info.st_size != published_size):
                    raise ArchiveLocationRefused(_REFUSED)
        bridge._directories(anchor, selected, expected)
        if original != stamps():
            raise ArchiveLocationRefused(_REFUSED)
        return original, membership.digest()

    def _capture(self, leaf, *, before_publication=True, published=False):
        if not self._local():
            raise ArchiveLocationRefused(_REFUSED)
        owner = self._owner()
        # A fresh per-owner object, never a truthy assertion or supplied ID.
        if type(owner) is not object:
            raise ArchiveLocationRefused(_REFUSED)
        snapshot = self._read()
        data = _encode(snapshot)
        # Reuse the exact writer's canonical leaf/codec validation.
        bridge._packet("archives", leaf, data)
        stamps, siblings = self._directories(leaf, before_publication=before_publication,
            published_size=len(data) if published else None)
        current = self._read()
        if (self._owner() is not owner or type(current) is not ExportSnapshot
                or _encode(current) != data or current != snapshot):
            raise ArchiveLocationRefused(_REFUSED)
        return _State(owner, snapshot, data, stamps, siblings, leaf)

    def _same(self, state, *, before_publication, published=False):
        try:
            fresh = self._capture(state.leaf, before_publication=before_publication, published=published)
            if before_publication:
                directories_match = fresh.directories == state.directories
            else:
                anchor, selected = state.directories
                current_anchor, current_selected = fresh.directories
                # APFS directory st_nlink may count ordinary child entries.
                # Only a *confirmed native publication* can explain exactly +1
                # in the selected directory. Parent version, all identities,
                # sibling membership and the exact leaf metadata remain bound.
                directories_match = (current_anchor == anchor
                    and selected.identity == current_selected.identity
                    and current_selected.count - selected.count in ((0, 1) if published else (0,)))
            return (fresh.owner is state.owner and fresh.snapshot == state.snapshot
                    and fresh.data == state.data and fresh.siblings == state.siblings and directories_match)
        except Exception:
            return False

    def _clear(self):
        self._generation = object()
        self._review = self._permit = self._state = None
        self._deadline = 0.0

    def cancel(self):
        with self._lock:
            self._clear()

    def pending(self, review):
        with self._lock:
            if not self._local() or review is None or review is not self._review:
                return False
            if monotonic() >= self._deadline:
                self._clear()
                return False
            return True

    def dismiss(self, review):
        with self._lock:
            if not self._local() or review is None or review is not self._review:
                return False
            self._clear()
            return True

    def prepare(self, leaf, *, explicit=False):
        if not self._local():
            return None
        with self._lock:
            self._clear()
            generation = self._generation
            deadline = monotonic() + _REVIEW_SECONDS
        if explicit is not True:
            return None
        try:
            state = self._capture(leaf)
            snapshot = state.snapshot
            review = ExportReview(snapshot.thread_id, snapshot.selection_epoch, snapshot.title, snapshot.messages,
                                  self._directory[2], leaf, len(state.data), sha256(state.data).hexdigest())
        except Exception:
            return None
        with self._lock:
            if generation is not self._generation or monotonic() >= deadline:
                return None
            self._review, self._state, self._deadline = review, state, deadline
            return review

    def confirm(self, review, *, confirmed=False):
        if not self._local():
            return None
        with self._lock:
            if review is None or review is not self._review:
                return None
            generation, state, deadline = self._generation, self._state, self._deadline
            self._review = None  # A double click is not a different confirmation.
        live = confirmed is True and monotonic() < deadline and self._same(state, before_publication=True)
        with self._lock:
            if generation is not self._generation:
                return None
            if not live or monotonic() >= deadline:
                self._clear()
                return None
            permit = self._permit = ExportPermit(object())
            return permit

    def _handoff_reviewed_fixture(self, permit, *, helper_path, cdhash_hex, native):
        """Private synthetic-only bridge, never an ordinary Mac export.

        Consume the exact permit before launch, then check again immediately
        before the bytes can leave the parent. The caller independently keeps
        the directory custody through verified child exit; old v1 timeouts do
        not prove exit. No inferred success after owner/cancel/source change.
        """
        if not self._local():
            raise ArchiveLocationRefused(_REFUSED)
        with self._lock:
            if permit is None or permit is not self._permit:
                raise ArchiveLocationRefused(_REFUSED)
            generation, state, deadline = self._generation, self._state, self._deadline
            self._permit = None
        disclosed = False

        def check(before_publication, *, published=False):
            with self._lock:
                live = generation is self._generation and monotonic() < deadline
            if not live or not self._same(state, before_publication=before_publication, published=published):
                return False
            with self._lock:
                # No content/provider I/O under this small state lock.
                return generation is self._generation and monotonic() < deadline

        def before_body():
            nonlocal disclosed
            if not check(True):
                return False
            with self._lock:
                if generation is not self._generation or monotonic() >= deadline:
                    return False
                # Linearize this one local release decision. Cancellation
                # after this point cannot promise no bytes traveled.
                disclosed = True
                return True

        try:
            if not check(True):
                raise ArchiveLocationRefused(_REFUSED)
            anchor, selected, expected = self._directory
            try:
                bridge._export_from_layout(anchor, selected, "archives", state.leaf, state.data,
                    helper_path, cdhash_hex, native, anchor_absolute=expected, _before_body=before_body)
            except (ArchiveLocationRefused, ArchivePublicationUnconfirmed, FileExistsError):
                if disclosed and not check(False):
                    raise ArchivePublicationUnconfirmed(_UNKNOWN) from None
                raise
            if not disclosed or not check(False, published=True):
                raise ArchivePublicationUnconfirmed(_UNKNOWN)
        finally:
            with self._lock:
                if generation is self._generation:
                    self._clear()
