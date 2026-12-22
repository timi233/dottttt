"""Opt-in, single-file local snapshot follow-up. No scheduler or network.

Supported only on Linux with procfs mount metadata. A deployment should only
construct this with the trusted app's existing private local SQLite path.
"""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import threading
import time
import unicodedata
import uuid


WATCH_FOLDER = "dot-watch"
MAX_BYTES = 128 * 1024
_NAME = re.compile(r"([a-z0-9][a-z0-9_-]{0,63})\.(txt|md|csv|tsv|json|log)\Z")
_RESERVED = frozenset({"con", "prn", "aux", "nul"} |
                      {f"{prefix}{n}" for prefix in ("com", "lpt") for n in range(10)})
_UUID = re.compile(r"[a-f0-9]{32}\Z")
_LOCAL_FS = frozenset(("ext2", "ext3", "ext4", "xfs", "btrfs", "tmpfs", "ramfs",
                      "overlay", "zfs", "f2fs", "bcachefs", "jfs"))


class WatchUnavailable(RuntimeError):
    """Unsupported platform or insecure/unavailable workspace or snapshot."""


def _linux():
    return (sys.platform.startswith("linux") and all(
        hasattr(os, attr) for attr in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK", "O_PATH", "O_CLOEXEC", "geteuid")
    ) and {os.open, os.stat, os.mkdir}.issubset(os.supports_dir_fd)
        and os.stat in os.supports_follow_symlinks)


def _filename(value):
    match = _NAME.fullmatch(value) if isinstance(value, str) else None
    if not match or match[1] in _RESERVED:
        raise ValueError("Expected one lower-case snapshot name, without a path")
    return value


def _record_id(value):
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise ValueError("Invalid local watch identifier")
    return value


def _private(info):
    return info.st_uid == os.geteuid() and not info.st_mode & 0o077


def _single_private_file(info):
    return stat.S_ISREG(info.st_mode) and _private(info) and info.st_nlink == 1


def _dir_flags():
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _node(info):
    return info.st_dev, info.st_ino


def _stamp(info):
    return (*_node(info), info.st_uid, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _mount(fd):
    # Linux process metadata, not an app input. Avoid aliases caused by
    # mounting a file (including a same-device bind mount) in the watch folder.
    try:
        with open(f"/proc/self/fdinfo/{fd}", "r", encoding="ascii") as f:
            meta = f.read(4096)
        for row in meta.splitlines():
            key, _, value = row.partition(":")
            if key == "mnt_id" and value.strip().isdecimal():
                return int(value.strip())
    except (OSError, UnicodeError):
        pass
    raise WatchUnavailable("Linux mount identity unavailable; snapshot access disabled")


def _mount_type(fd):
    marker = str(_mount(fd))
    try:
        with open("/proc/self/mountinfo", "r", encoding="utf-8", errors="surrogateescape") as f:
            listing = f.read(1024 * 1024 + 1)
        if len(listing) <= 1024 * 1024:
            for row in listing.splitlines():
                left, separator, right = row.partition(" - ")
                if separator and left.partition(" ")[0] == marker:
                    return right.partition(" ")[0]
    except OSError:
        pass
    raise WatchUnavailable("Linux workspace filesystem type unavailable")



def _root_marker(fd):
    dev, inode = _node(os.fstat(fd))
    return f"{dev}:{inode}:{_mount(fd)}"


def _plain_text(data):
    try:
        text = data.decode("utf-8-sig", errors="strict")
    except UnicodeError:
        return False
    return all(ch in "\r\n\t" or unicodedata.category(ch) != "Cc" for ch in text)


class FileWatch:
    """One active explicitly approved snapshot in this trusted local workspace.

    Building the store and preparing its folder do not arm anything. The
    application supplies its trusted SQLite path, never a request parameter.
    Only the owner's authenticated local application may call mutating methods.
    """
    def __init__(self, workspace_db):
        if not _linux():
            raise WatchUnavailable("Local snapshot watch is supported only on Linux")
        raw = os.fspath(workspace_db)
        if not isinstance(raw, str) or "\x00" in raw or raw.startswith("//"):
            raise WatchUnavailable("Expected the canonical trusted workspace database path")
        self._db_path = Path(raw)
        if (not self._db_path.is_absolute() or str(self._db_path) != raw or
                ".." in self._db_path.parts or not self._db_path.name):
            raise WatchUnavailable("Expected the canonical trusted workspace database path")
        self._lock = threading.RLock()
        self._db = None
        try:
            with self._workspace() as parent:
                before = self._sqlite_node(parent)
                db = sqlite3.connect(self._db_path.as_uri() + "?mode=rw", uri=True,
                                     timeout=2, isolation_level=None, check_same_thread=False)
                self._db = db
                if self._sqlite_node(parent) != before or not self._current_workspace(parent):
                    raise WatchUnavailable("Workspace changed while opening its database")
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS dot_file_watch_rules (
                        rule_id TEXT PRIMARY KEY, filename TEXT NOT NULL, root_marker TEXT NOT NULL,
                        active INTEGER NOT NULL CHECK(active IN (0,1)), digest TEXT NOT NULL,
                        candidate_digest TEXT, candidate_stamp TEXT, revision INTEGER NOT NULL DEFAULT 0,
                        epoch INTEGER NOT NULL DEFAULT 0, armed_ns INTEGER NOT NULL, stopped_ns INTEGER
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS dot_file_watch_one_active
                      ON dot_file_watch_rules(active) WHERE active=1;
                    CREATE TABLE IF NOT EXISTS dot_file_watch_receipts (
                        receipt_id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, revision INTEGER NOT NULL,
                        observed_ns INTEGER NOT NULL, acknowledged_ns INTEGER,
                        UNIQUE(rule_id, revision)
                    );
                """)
        except (OSError, sqlite3.Error):
            self.close()
            raise WatchUnavailable("Private workspace database unavailable") from None
        except BaseException:
            self.close()
            raise

    @property
    def folder(self):
        """The destination the local UI may show. Does not create or scan it."""
        return self._db_path.parent / WATCH_FOLDER

    @contextmanager
    def _workspace(self):
        fd = os.open("/", _dir_flags())
        try:
            for part in self._db_path.parent.parts[1:]:
                child = os.open(part, _dir_flags(), dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            if not _private(info):
                raise WatchUnavailable("Workspace directory must be owned by this user and private")
            if _mount_type(fd) not in _LOCAL_FS:
                raise WatchUnavailable("Workspace must be on a supported local Linux filesystem")
            yield fd
        finally:
            os.close(fd)

    def _current_workspace(self, fd):
        with self._workspace() as current:
            return _root_marker(current) == _root_marker(fd)

    def _sqlite_node(self, parent):
        name = self._db_path.name
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not _single_private_file(info):
            raise WatchUnavailable("The existing SQLite workspace must be private and not an alias")
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                sidecar = os.stat(name + suffix, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not _single_private_file(sidecar):
                raise WatchUnavailable("Unsafe workspace SQLite sidecar")
        return _node(info)

    @contextmanager
    def _watch_folder(self, workspace):
        fd = os.open(WATCH_FOLDER, _dir_flags(), dir_fd=workspace)
        try:
            if not _private(os.fstat(fd)) or _mount(fd) != _mount(workspace):
                raise WatchUnavailable("Watch folder must be private and not mounted separately")
            yield fd
        finally:
            os.close(fd)

    def _current_watch(self, workspace, folder):
        with self._watch_folder(workspace) as current:
            return (_root_marker(current) == _root_marker(folder)
                    and self._current_workspace(workspace))

    def prepare_folder(self):
        """Explicitly create the single app-managed drop folder, never a rule."""
        try:
            with self._workspace() as workspace:
                try:
                    os.mkdir(WATCH_FOLDER, mode=0o700, dir_fd=workspace)
                except FileExistsError:
                    pass
                with self._watch_folder(workspace) as folder:
                    if not self._current_watch(workspace, folder):
                        raise WatchUnavailable("Watch folder changed during setup")
        except OSError:
            raise WatchUnavailable("Could not prepare the private watch folder") from None
        return self.folder

    def _snapshot(self, filename, expected_root=None, still_allowed=None):
        # All reads of user-supplied bytes are below this exact directory
        # descriptor. Untrusted basenames are validated before any path I/O.
        _filename(filename)
        try:
            with self._workspace() as workspace, self._watch_folder(workspace) as folder:
                marker = _root_marker(folder)
                if expected_root is not None and marker != expected_root:
                    return None
                lead = os.stat(filename, dir_fd=folder, follow_symlinks=False)
                if not _single_private_file(lead) or not 0 <= lead.st_size <= MAX_BYTES:
                    return None
                # O_PATH pins the object without opening a device/FIFO even if
                # someone replaces the selected basename between stat and open.
                reference = os.open(filename, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC,
                                    dir_fd=folder)
                try:
                    before = os.fstat(reference)
                    stamp = _stamp(before)
                    if (not _single_private_file(before) or _stamp(lead) != stamp or
                            _mount(reference) != _mount(folder)):
                        return None
                    # Reopen only the vetted descriptor, not the untrusted
                    # basename a second time. The proc link is kernel-owned.
                    fd = os.open(f"/proc/self/fd/{reference}",
                                 os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
                    try:
                        if (_stamp(os.fstat(fd)) != stamp or _mount(fd) != _mount(folder)
                                or not self._current_watch(workspace, folder)):
                            return None
                        data = bytearray()
                        while len(data) <= MAX_BYTES:
                            if still_allowed is not None and not still_allowed():
                                return None
                            block = os.read(fd, min(8192, MAX_BYTES + 1 - len(data)))
                            if not block:
                                break
                            data.extend(block)
                        after = os.fstat(fd)
                        observed = os.stat(filename, dir_fd=folder, follow_symlinks=False)
                        if (len(data) != before.st_size or len(data) > MAX_BYTES or
                                stamp != _stamp(after) or stamp != _stamp(observed) or
                                not self._current_watch(workspace, folder) or not _plain_text(data)):
                            return None
                        return marker, hashlib.sha256(data).hexdigest(), ":".join(map(str, stamp))
                    finally:
                        os.close(fd)
                finally:
                    os.close(reference)
        except (OSError, WatchUnavailable):
            return None

    @contextmanager
    def _tx(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

    def _active(self):
        with self._lock:
            return self._db.execute("SELECT * FROM dot_file_watch_rules WHERE active=1").fetchone()

    def active_rule(self):
        row = self._active()
        if row is None:
            return None
        return {k: row[k] for k in ("rule_id", "filename", "revision", "armed_ns")}

    def arm(self, filename):
        """Require the owner's explicit action and an existing stable baseline."""
        _filename(filename)
        if self._active() is not None:
            raise WatchUnavailable("Stop the current watch before arming another")
        snap = self._snapshot(filename)
        if snap is None:
            raise WatchUnavailable("Place one private, valid snapshot in the watch folder first")
        marker, digest, _ = snap
        rule = uuid.uuid4().hex
        try:
            with self._tx():
                self._db.execute("""
                    INSERT INTO dot_file_watch_rules(rule_id,filename,root_marker,active,digest,armed_ns)
                    VALUES(?,?,?,1,?,?)
                """, (rule, filename, marker, digest, time.time_ns()))
        except sqlite3.IntegrityError:
            raise WatchUnavailable("A watch is already armed") from None
        return {"rule_id": rule, "filename": filename, "status": "armed"}

    def stop(self, rule_id):
        """Revoke durably; an already in-flight file read cannot publish after this."""
        _record_id(rule_id)
        with self._tx():
            changed = self._db.execute("""
                UPDATE dot_file_watch_rules SET active=0,stopped_ns=?,epoch=epoch+1,
                    candidate_digest=NULL,candidate_stamp=NULL WHERE rule_id=? AND active=1
            """, (time.time_ns(), rule_id)).rowcount
        return bool(changed)

    def poll(self):
        """One observation when a trusted local caller explicitly invokes it."""
        prior = self._active()
        if prior is None:
            return {"status": "inactive"}
        def still_allowed():
            with self._lock:
                return self._db.execute("""
                    SELECT 1 FROM dot_file_watch_rules WHERE rule_id=? AND active=1 AND epoch=?
                """, (prior["rule_id"], prior["epoch"])).fetchone() is not None

        snap = self._snapshot(prior["filename"], prior["root_marker"], still_allowed)
        with self._tx():
            current = self._active()
            if (current is None or current["rule_id"] != prior["rule_id"] or
                    current["epoch"] != prior["epoch"]):
                return {"status": "superseded"}
            rule = prior["rule_id"]
            if snap is None or snap[1] == prior["digest"]:
                if prior["candidate_digest"] is not None:
                    self._db.execute("""
                        UPDATE dot_file_watch_rules SET candidate_digest=NULL,candidate_stamp=NULL,
                          epoch=epoch+1 WHERE rule_id=?
                    """, (rule,))
                return {"status": "unavailable" if snap is None else "unchanged"}
            _, digest, stamp = snap
            if (digest != prior["candidate_digest"] or stamp != prior["candidate_stamp"]):
                self._db.execute("""
                    UPDATE dot_file_watch_rules SET candidate_digest=?,candidate_stamp=?,epoch=epoch+1
                    WHERE rule_id=?
                """, (digest, stamp, rule))
                return {"status": "confirming"}
            revision, receipt, observed = prior["revision"] + 1, uuid.uuid4().hex, time.time_ns()
            self._db.execute("""
                INSERT INTO dot_file_watch_receipts(receipt_id,rule_id,revision,observed_ns)
                VALUES(?,?,?,?)
            """, (receipt, rule, revision, observed))
            self._db.execute("""
                UPDATE dot_file_watch_rules SET digest=?,revision=?,epoch=epoch+1,
                    candidate_digest=NULL,candidate_stamp=NULL WHERE rule_id=?
            """, (digest, revision, rule))
        return {"status": "changed", "receipt_id": receipt, "rule_id": rule,
                "filename": prior["filename"], "revision": revision, "observed_ns": observed}

    def list_receipts(self, *, rule_id=None, unread_only=True, limit=50):
        """Read metadata-only receipts in oldest-first order; does not acknowledge."""
        if rule_id is not None:
            _record_id(rule_id)
        if type(unread_only) is not bool or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid receipt query")
        with self._lock:
            rows = self._db.execute("""
                SELECT p.receipt_id,p.rule_id,r.filename,p.revision,p.observed_ns,p.acknowledged_ns
                  FROM dot_file_watch_receipts p JOIN dot_file_watch_rules r USING(rule_id)
                 WHERE (? IS NULL OR p.rule_id=?) AND (?=0 OR p.acknowledged_ns IS NULL)
                 ORDER BY p.rowid LIMIT ?
            """, (rule_id, rule_id, unread_only, limit)).fetchall()
        return list(map(dict, rows))

    def unread_source(self, receipt_id, rule_id):
        """Inspect one original receipt, not the active rule or the current file."""
        _record_id(receipt_id)
        _record_id(rule_id)
        with self._lock:
            row = self._db.execute("""
                SELECT p.receipt_id, p.rule_id, r.filename, p.revision
                  FROM dot_file_watch_receipts p JOIN dot_file_watch_rules r USING(rule_id)
                 WHERE p.receipt_id=? AND p.rule_id=? AND p.acknowledged_ns IS NULL
            """, (receipt_id, rule_id)).fetchone()
        return dict(row) if row is not None else None

    def ack(self, receipt_id):
        """Idempotent acknowledgement; returns whether this is a known receipt."""
        _record_id(receipt_id)
        with self._tx():
            found = self._db.execute("""
                UPDATE dot_file_watch_receipts SET acknowledged_ns=COALESCE(acknowledged_ns,?)
                 WHERE receipt_id=?
            """, (time.time_ns(), receipt_id)).rowcount
        return bool(found)

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
