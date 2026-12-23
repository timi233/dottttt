"""Real hosted APFS prerequisites, not evidence for a Mac archive entry.

Run by the ordinary macOS-15 source suite. Never use a user's Mac, an existing
file, a device image or the network. Neither the test nor the application adds
an exporter, a restore route, a provider call or a user-device permission.
"""
from contextlib import closing
import ctypes
import errno
import os
from pathlib import Path
import plistlib
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

import ordinary_history_archive as archive


def _hosted():
    return (sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("RUNNER_OS") == "macOS")


def _system(args):
    return subprocess.run(args, check=True, capture_output=True, timeout=10,
                          env={**os.environ, "LC_ALL": "C"}).stdout


class _HostedScratch(unittest.TestCase):
    def setUp(self):
        base = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
        if not base.is_dir() or os.geteuid() == 0:
            self.skipTest("requires a non-root disposable runner")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="pa-archive-proof-", dir=base)))
        self.assertEqual(self.root.parent, base)
        self.assertEqual(stat.S_IMODE(self.root.lstat().st_mode), 0o700)
        self.raw = archive.encode_history("合成记录", [("user", "仅用于本机受控验收")])


@unittest.skipUnless(_hosted(), "requires disposable GitHub-hosted macOS/APFS; never a user Mac")
class DarwinArchivePrerequisites(_HostedScratch):
    def setUp(self):
        super().setUp()
        try:
            device = _system(["/bin/df", "-P", str(self.root)]).splitlines()[-1].split()[0]
            if not device.startswith(b"/dev/disk") or not device[9:].isalnum():
                self.skipTest("NO-GO: runner scratch is not a verified local disk device")
            info = plistlib.loads(_system(["/usr/sbin/diskutil", "info", "-plist", os.fsdecode(device)]))
        except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
            self.skipTest(f"NO-GO: runner volume verification failed: {type(exc).__name__} "
                          f"{getattr(exc, 'errno', None)}")
        fstype = info.get("FilesystemType")
        if fstype != "apfs":
            self.skipTest(f"NO-GO: verified APFS required; observed filesystem {fstype!r}")
        try:
            self.clone = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True).fclonefileat
        except (OSError, AttributeError) as exc:
            self.skipTest(f"NO-GO: fclonefileat unavailable: {type(exc).__name__} "
                          f"{getattr(exc, 'errno', None)}")
        self.clone.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
        self.clone.restype = ctypes.c_int
        self.stage = self.enterContext(tempfile.TemporaryFile(mode="w+b", dir=self.root))
        # On Darwin the path is unlinked immediately, before any plaintext.
        if os.fstat(self.stage.fileno()).st_nlink != 0:
            self.skipTest("NO-GO: not an unlinked source stage; no plaintext written")
        self.assertEqual(stat.S_IMODE(os.fstat(self.stage.fileno()).st_mode), 0o600)
        self.stage.write(self.raw)
        self.stage.flush()
        os.fsync(self.stage.fileno())

    def clone_to(self, parent, leaf):
        # Raw kernel prerequisite only. A product cannot call this without its
        # own admission, identity, ACL, private-volume and consent checks.
        self.assertEqual(parent.parent, self.root)
        self.assertIn(leaf, (b"saved.json", b"existing", b"alias"))
        fd = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            if self.clone(self.stage.fileno(), fd, leaf, 0) != 0:
                err = ctypes.get_errno()
                raise OSError(err, os.strerror(err))
        finally:
            os.close(fd)

    def clone_fresh_or_no_go(self, parent):
        # An experimental anonymous-source clone may be refused legitimately.
        # An error that has left even a partial leaf is never downgraded to skip.
        self.assertEqual(list(parent.iterdir()), [])
        try:
            self.clone_to(parent, b"saved.json")
        except OSError as exc:
            self.assertEqual(list(parent.iterdir()), [], "failed clone left a visible file")
            unsupported = {errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EINVAL,
                           errno.ENOENT, errno.EPERM, errno.EACCES, errno.EXDEV,
                           errno.EROFS, errno.EBADF}
            if exc.errno in unsupported:
                self.skipTest(f"NO-GO: anonymous fclonefileat refused: "
                              f"{errno.errorcode.get(exc.errno, 'unknown')} ({exc.errno})")
            raise

    def test_native_complete_copy_and_existing_normal_hard_or_symbolic_leaf_not_overwritten(self):
        parent = self.root / "plain"
        parent.mkdir(mode=0o700)
        self.clone_fresh_or_no_go(parent)
        name = parent / "saved.json"
        self.assertEqual(archive.decode_history(name.read_bytes()), archive.decode_history(self.raw))
        self.assertEqual((stat.S_IMODE(name.stat().st_mode), name.stat().st_nlink), (0o600, 1))
        self.assertNotEqual(name.stat().st_ino, os.fstat(self.stage.fileno()).st_ino)
        incumbent = parent / "existing"
        incumbent.write_bytes(b"other synthetic document")
        alias = parent / "alias"
        for kind in ("existing", "hard", "symbolic"):
            with self.subTest(kind=kind):
                if kind == "hard":
                    os.link(incumbent, alias)
                elif kind == "symbolic":
                    alias.symlink_to(incumbent)
                target = incumbent if kind == "existing" else alias
                before = target.lstat()
                with self.assertRaises(OSError) as exc:
                    self.clone_to(parent, os.fsencode(target.name))
                self.assertEqual(exc.exception.errno, errno.EEXIST)
                after = target.lstat()
                self.assertEqual((before.st_dev, before.st_ino, before.st_mtime_ns),
                                 (after.st_dev, after.st_ino, after.st_mtime_ns))
                self.assertEqual(incumbent.read_bytes(), b"other synthetic document")
                if kind != "existing":
                    alias.unlink()

    def test_actual_inherited_acl_survives_clone_even_with_0600_mode(self):
        parent = self.root / "inherit"
        parent.mkdir(mode=0o700)
        # The ACL and the synthetic content remain under our new private root.
        # Never apply it to RUNNER_TEMP itself. The ACE does not grant access
        # to this folder; it is inherited by files created under it.
        try:
            _system(["/bin/chmod", "+a", "everyone allow read,file_inherit,only_inherit", str(parent)])
        except subprocess.CalledProcessError as exc:
            self.skipTest(f"NO-GO: disposable folder cannot exercise inherited ACL (chmod {exc.returncode})")
        self.assertIn(b"file_inherit", _system(["/bin/ls", "-lde", str(parent)]))
        self.clone_fresh_or_no_go(parent)
        file = parent / "saved.json"
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        aces = _system(["/bin/ls", "-lde", str(file)]).splitlines()[1:]
        self.assertTrue(any(all(word in ace for word in (b"everyone", b"inherited", b"allow", b"read"))
                            for ace in aces), "mode alone must not be mistaken for a private archive")

        # An explicit deny ACE is neither a 0600 proof nor a reason to edit
        # the selected file's ACL on the user's behalf.
        denied = parent / "explicit.json"
        denied.write_bytes(self.raw)
        denied.chmod(0o600)
        _system(["/bin/chmod", "+a", "everyone deny execute", str(denied)])
        old_acl = _system(["/bin/ls", "-lde", str(denied)]).splitlines()[1:]
        self.assertTrue(any(b"deny" in entry for entry in old_acl))
        with self.assertRaises(ValueError):
            archive.read_archive(denied)
        self.assertEqual(old_acl, _system(["/bin/ls", "-lde", str(denied)]).splitlines()[1:])
        self.assertEqual(denied.read_bytes(), self.raw)


@unittest.skipUnless(_hosted(), "requires disposable GitHub-hosted macOS; never a user Mac")
class DarwinClosedArchiveBoundary(_HostedScratch):
    def test_closed_product_path_leaves_destination_and_active_sqlite_lock_untouched(self):
        # No Darwin GUI is being driven or claimed here. Empty selection,
        # changed parent and active database must be inert even though the
        # portable codec itself remains usable on Darwin.
        self.assertFalse(archive.FILE_IO_SUPPORTED)
        original = self.root / "selected"
        original.mkdir(mode=0o700)
        former = self.root / "former"
        original.rename(former)
        original.mkdir(mode=0o700)
        for path in ("", original/"new.json"):
            with self.assertRaises(ValueError):
                archive.write_archive(path, self.raw)
        self.assertEqual(list(original.iterdir()), [])
        self.assertEqual(list(former.iterdir()), [])
        db = self.root / "working.sqlite"
        with closing(sqlite3.connect(db, timeout=0)) as conn:
            conn.execute("CREATE TABLE sample(text)")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO sample VALUES ('uncommitted synthetic text')")
            db.chmod(0o600)
            def writer_is_locked():
                probe = """import sqlite3, sys
db=sqlite3.connect(sys.argv[1], timeout=0)
try:
    db.execute('BEGIN IMMEDIATE')
except sqlite3.OperationalError as e:
    sys.exit(0 if e.sqlite_errorcode == sqlite3.SQLITE_BUSY else 2)
else:
    db.rollback()
    sys.exit(1)
"""
                result = subprocess.run([sys.executable, "-IB", "-c", probe, str(db)], timeout=10,
                                        capture_output=True, check=False)
                self.assertEqual(result.returncode, 0, "independent synthetic writer should remain locked")
            writer_is_locked()
            for call in (lambda: archive.read_archive(db), lambda: archive.write_archive(db, self.raw)):
                with self.assertRaises(ValueError):
                    call()
            writer_is_locked()
            conn.rollback()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sample").fetchone()[0], 0)

    def test_preheld_descriptor_closed_by_child_preserves_parent_sqlite_writer(self):
        # A synthetic descriptor-transfer boundary, NOT an Aqua picker or Mac
        # reader. Both original FDs come directly from O_CREAT|O_EXCL in this
        # dedicated fixture before the parent starts its SQLite transaction.
        archive_path, db_path = self.root / "preheld.json", self.root / "live.sqlite"
        def fresh(path):
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
            self.addCleanup(os.close, fd)  # Runs after rollback and sqlite close.
            return fd
        text_fd, db_fd = fresh(archive_path), fresh(db_path)
        self.assertEqual(os.write(text_fd, self.raw), len(self.raw))
        db_identity = os.fstat(db_fd)
        self.assertNotEqual(os.fstat(text_fd).st_ino, db_identity.st_ino)
        # Only inspect an already-transferred FD. Never open the selected leaf
        # in the working process, or reinterpret the check as picker authority.
        inspect_held = """
import os, stat, sys
sys.path.insert(0, sys.argv[1])
from ordinary_history_archive import MAX_FILE_BYTES, decode_history
fd, db_dev, db_ino = map(int, sys.argv[2:])
try:
    before = os.fstat(fd)
    if (before.st_dev, before.st_ino) == (db_dev, db_ino):
        print('active-refused-without-read')
    else:
        assert stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
        assert stat.S_IMODE(before.st_mode) == 0o600 and before.st_nlink == 1
        assert 0 < before.st_size <= MAX_FILE_BYTES
        raw = os.pread(fd, before.st_size + 1, 0)
        assert len(raw) == before.st_size
        assert decode_history(raw) == ('合成记录', (('user', '仅用于本机受控验收'),))
        after = os.fstat(fd)
        assert (before.st_size, before.st_ctime_ns, before.st_mtime_ns) == (
                after.st_size, after.st_ctime_ns, after.st_mtime_ns)
        print('held-synthetic-archive-only')
finally:
    os.close(fd)
"""
        contender = """
import sqlite3, sys
db=sqlite3.connect(sys.argv[1],timeout=0)
try:
    try: db.execute('BEGIN IMMEDIATE')
    except sqlite3.OperationalError as exc:
        assert exc.sqlite_errorcode == sqlite3.SQLITE_BUSY
        print('busy')
    else:
        db.rollback()
        print('available')
finally:
    db.close()
"""
        def writer_state():
            return subprocess.run([sys.executable, "-IB", "-c", contender, str(db_path)], check=True,
                                  capture_output=True, timeout=10).stdout.strip()
        with closing(sqlite3.connect(db_path,timeout=0)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=DELETE").fetchone(), ("delete",))
            db.execute("CREATE TABLE example(note)")
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO example VALUES ('pending')")
            self.assertEqual(writer_state(), b"busy")
            for fd, expected in ((text_fd, b"held-synthetic-archive-only"),
                                 (db_fd, b"active-refused-without-read")):
                with self.subTest(expected=expected):
                    result = subprocess.run([sys.executable, "-IB", "-c", inspect_held,
                            str(Path(__file__).resolve().parent), str(fd), str(db_identity.st_dev),
                            str(db_identity.st_ino)], close_fds=True, pass_fds=(fd,),
                            check=True, capture_output=True, timeout=10)
                    self.assertEqual(result.stdout.strip(), expected)
                    self.assertEqual(writer_state(), b"busy")
            db.commit()
            self.assertEqual(db.execute("SELECT note FROM example").fetchall(), [("pending",)])
        self.assertEqual(writer_state(), b"available")
