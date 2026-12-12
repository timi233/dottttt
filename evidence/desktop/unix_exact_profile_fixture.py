"""Evidence-only Unix selected profile pin; no preference or model actions."""
from contextlib import ExitStack, contextmanager
import os
import stat
from threading import get_ident


_DB_HEADER = b"SQLite format 3\0"
_COMPONENTS_MAX = 48
_PATH_BYTES_MAX = 1024


class ProfileUnavailable(ValueError):
    """No usable, exact owner-selected SQLite profile is available."""


def _components(selected):
    if not isinstance(selected, (str, os.PathLike)):
        raise ProfileUnavailable("expected explicit canonical absolute DB")
    value = os.fspath(selected)
    if not isinstance(value, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ProfileUnavailable("expected explicit canonical absolute DB")
    parts = value.split("/")
    try:
        byte_length = len(os.fsencode(value))
    except UnicodeError:
        raise ProfileUnavailable("expected explicit canonical absolute DB") from None
    if (not 3 <= len(parts) <= _COMPONENTS_MAX + 1 or parts[0] != ""
            or any(not part or part in (".", "..") for part in parts[1:])
            or byte_length > _PATH_BYTES_MAX):
        raise ProfileUnavailable("expected explicit canonical absolute DB")
    return tuple(parts[1:])


def _ident(info):
    if not info.st_ino:
        raise ProfileUnavailable("unrecognized filesystem identity")
    return info.st_dev, info.st_ino


def _owner_parent(info, *, final):
    if not stat.S_ISDIR(info.st_mode):
        raise ProfileUnavailable("expected ordinary owner directory")
    uid = os.geteuid()
    if final:
        if info.st_uid != uid or info.st_mode & 0o077:
            raise ProfileUnavailable("selected profile requires private owner directory")
    elif (info.st_uid not in (0, uid)
            or (info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
        raise ProfileUnavailable("untrusted profile directory component")
    _ident(info)


def _db_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or info.st_mode & 0o077):
        raise ProfileUnavailable("selected DB must be a private owner-owned ordinary single-link file")
    return _ident(info)


@contextmanager
def _parent(parts):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current = os.open("/", flags)
    try:
        _owner_parent(os.fstat(current), final=False)
        for index, directory in enumerate(parts[:-1]):
            child = os.open(directory, flags, dir_fd=current)
            os.close(current)
            current = child
            _owner_parent(os.fstat(current), final=index == len(parts) - 2)
        yield current
    finally:
        os.close(current)


def _named(parent, leaf):
    return os.stat(leaf, dir_fd=parent, follow_symlinks=False)


class _PinnedProfile:
    """Holds scope only for the lifetime of the evidence context manager."""

    def __init__(self, parts, parent, database):
        self._parts, self._parent, self._db = parts, parent, database
        self._valid = True
        self._owner_thread = get_ident()
        self._review = None

    def _live_revision(self):
        if not self._valid:
            raise ProfileUnavailable("selected profile no longer live")
        try:
            with _parent(self._parts) as fresh:
                pinned_parent, named_parent = os.fstat(self._parent), os.fstat(fresh)
                pinned_file = os.fstat(self._db)
                named_file = _named(fresh, self._parts[-1])
                _owner_parent(pinned_parent, final=True)
                if (_ident(pinned_parent) != _ident(named_parent)
                        or _db_file(pinned_file) != _db_file(named_file)):
                    raise ProfileUnavailable("selected profile identity changed")
                if (pinned_parent.st_ctime_ns != named_parent.st_ctime_ns
                        or pinned_file.st_ctime_ns != named_file.st_ctime_ns):
                    raise ProfileUnavailable("selected profile changed during verification")
                return (
                    pinned_parent.st_ctime_ns, pinned_parent.st_mtime_ns,
                    pinned_file.st_ctime_ns, pinned_file.st_mtime_ns, pinned_file.st_size,
                )
        except (OSError, ProfileUnavailable):
            # A known-lost binding can never come back just because a path was
            # restored. Obtain a new explicit profile selection after this.
            self.invalidate()
            raise ProfileUnavailable("selected profile is no longer safe") from None

    def review(self):
        """Issue a single-process opaque review; no provider or file write."""
        if get_ident() != self._owner_thread:
            raise ProfileUnavailable("profile review belongs to its creating owner thread")
        self._review = None
        revision = self._live_revision()
        receipt = object()
        self._review = receipt, revision
        return receipt

    def confirm(self, receipt, *, confirmed):
        if get_ident() != self._owner_thread:
            return False
        review = self._review
        if review is None or review[0] is not receipt:
            return False
        self._review = None
        if confirmed is not True:
            return False
        try:
            return self._live_revision() == review[1]
        except ProfileUnavailable:
            return False

    def invalidate(self):
        self._review = None
        self._valid = False


@contextmanager
def open_selected_profile(selected):
    """Do not create a missing DB or read from unrelated preference paths."""
    parts = _components(selected)
    with ExitStack() as held:
        try:
            parent = held.enter_context(_parent(parts))
            leaf = parts[-1]
            known = _db_file(_named(parent, leaf))
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            database = os.open(leaf, flags, dir_fd=parent)
            held.callback(os.close, database)
            if _db_file(os.fstat(database)) != known:
                raise ProfileUnavailable("selected DB changed during open")
            pinned = _PinnedProfile(parts, parent, database)
            held.callback(pinned.invalidate)
            before = pinned._live_revision()
            # Inspect only format magic, not schema, settings, or user rows.
            if os.pread(database, len(_DB_HEADER), 0) != _DB_HEADER or pinned._live_revision() != before:
                raise ProfileUnavailable("selected DB is not a stable initialized SQLite file")
        except FileNotFoundError:
            raise ProfileUnavailable("selected DB is not initialized yet") from None
        except OSError:
            raise ProfileUnavailable("cannot prove exact private owner DB") from None
        # Do not catch/transform caller exceptions as validation failures.
        yield pinned
