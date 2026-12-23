"""Hosted macOS/APFS *source candidates*, never a Mac chooser, import or release.

Only the routine disposable runner can create fixtures. This test builds QA helpers
from this checkout with the local SDK. It creates its own private root below
RUNNER_TEMP; existing files, real accounts, models, devices and networks are not inputs.
A genuine unsupported kernel primitive is NO-GO, never a green candidate receipt.
"""
from contextlib import closing, ExitStack
import ctypes
import errno
import importlib.util
import os
from pathlib import Path
import plistlib
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

from assistant_store import AssistantStore
import ordinary_history_archive as stock

HOSTED = (sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS") == "true"
          and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
          and os.environ.get("RUNNER_OS") == "macOS")
SOURCE = Path(__file__).resolve().parent / "evidence" / "desktop"
HELD_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def _run(*args, **kw):
    return subprocess.run(args, check=True, capture_output=True, timeout=20, **kw).stdout


def _fixture_acl_clear(path):
    # Never clear a user's permissions or edit RUNNER_TEMP itself.
    _run("/bin/chmod", "-N", str(path))


def _private_file(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                           0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _stamp(path):
    s = path.lstat()
    return s.st_dev, s.st_ino, s.st_uid, s.st_mode, s.st_size, s.st_nlink, s.st_ctime_ns, s.st_mtime_ns


def _module(scratch, name):
    # Fixtures invoke native children from this trusted private build directory,
    # not PATH, environment-supplied binaries or the application install.
    py = SOURCE / (name + ".py")
    code = SOURCE / (name + ".c")
    _run("/usr/bin/xcrun", "--sdk", "macosx", "clang", "-std=c11", "-D_DARWIN_C_SOURCE",
         "-Wall", "-Wextra", "-Werror", str(code), "-o", str(scratch / (name + "_helper")))
    target = scratch / py.name
    shutil.copyfile(py, target)
    spec = importlib.util.spec_from_file_location("_e2e_" + name, target)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_WRITER_LOCK = """
import sqlite3, sys
from contextlib import closing
with closing(sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None)) as db:
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        sys.exit(0 if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY else 2)
    db.rollback()
    sys.exit(1)
"""


@unittest.skipUnless(HOSTED, "native disposable hosted macOS/APFS required; never use a user Mac")
class DarwinArchiveCandidateE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.getuid() != os.geteuid() or os.geteuid() == 0:
            raise RuntimeError("non-root disposable runner required")
        temp = os.environ.get("RUNNER_TEMP", "")
        if not os.path.isabs(temp) or not Path(temp).is_dir():
            raise RuntimeError("RUNNER_TEMP unavailable")
        cls.scratch = Path(cls.enterClassContext(tempfile.TemporaryDirectory(
            dir=Path(temp).resolve(strict=True), prefix="pa-candidate-")))
        _fixture_acl_clear(cls.scratch)
        if stat.S_IMODE(cls.scratch.stat().st_mode) != 0o700:
            raise RuntimeError("QA build root is not private")
        device = _run("/bin/df", "-P", str(cls.scratch)).splitlines()[-1].split()[0]
        if not device.startswith(b"/dev/disk") or not device[9:].isalnum():
            raise unittest.SkipTest("NO-GO: hosted scratch is not a verified local disk")
        volume = plistlib.loads(_run("/usr/sbin/diskutil", "info", "-plist", os.fsdecode(device)))
        if volume.get("FilesystemType") != "apfs":
            raise unittest.SkipTest("NO-GO: hosted scratch is not APFS")
        cls.writer = _module(cls.scratch, "macos_archive_writer")
        # Independently check the valid native policy requests. Unsupported
        # OS policy is an explicit NO-GO, not a successful writer receipt.
        probe = cls.scratch / "custody-policy-probe"
        _run("/usr/bin/xcrun", "--sdk", "macosx", "clang", "-std=c11", "-D_DARWIN_C_SOURCE",
             "-Wall", "-Wextra", "-Werror", str(SOURCE / "macos_archive_custody_witness.c"), "-o", str(probe))
        policy = subprocess.run([str(probe), "policy-probe"], capture_output=True, timeout=8, check=False)
        if (policy.returncode, policy.stdout) == (0, b"POLICY_OK\n"):
            cls.policy_supported = True
        elif (policy.returncode, policy.stdout) == (77, b"POLICY_UNAVAILABLE\n"):
            cls.policy_supported = False
        else:
            raise AssertionError("unexpected native policy result; not a voluntary platform skip")

    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=self.scratch)))
        self.src, self.dst = self.root / "source", self.root / "dest"
        for path in (self.src, self.dst):
            path.mkdir(mode=0o700)
        for path in (self.root, self.src, self.dst):
            _fixture_acl_clear(path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        self.rootfd, self.dstfd = self.hold(self.root), self.hold(self.dst)
        self.rows = (("user", "今天织了一只红色纸鹤。"), ("assistant", "保留原文。\n第二行"))
        self.title = "合成聊天"
        self.raw = stock.encode_history(self.title, self.rows)
        if not self.policy_supported:
            with self.assertRaises(stock.ArchiveLocationRefused):
                self.writer_call("policy-denied.json")
            self.assertEqual(list(self.dst.iterdir()), [])
            self.skipTest("NO-GO: unprivileged hosted OS refused required I/O policy")

    def hold(self, path):
        fd = os.open(path, HELD_FLAGS)
        self.stack.callback(os.close, fd)
        return fd

    def writer_call(self, name, data=None):
        return self.writer.write_archive(self.rootfd, self.dstfd, "dest", name,
                                         self.raw if data is None else data)

    def prove_clone_supported(self):
        # A positive production primitive may legitimately be absent. Establish
        # that fact independently: only raw syscall refusal *with zero output*
        # on a verified empty, private APFS test dir can count as unsupported.
        # A failure of the candidate itself must NOT become a skip.
        d = self.root / "capability"
        d.mkdir(0o700)
        _fixture_acl_clear(d)
        fd = self.hold(d)
        try:
            native = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True).fclonefileat
        except AttributeError:
            self.skipTest("NO-GO: anonymous fclonefileat symbol not provided")
        native.argtypes = ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_int
        native.restype = ctypes.c_int
        with tempfile.TemporaryFile(mode="w+b", dir=d) as f:
            s = os.fstat(f.fileno())
            self.assertEqual((s.st_nlink, stat.S_IMODE(s.st_mode)), (0, 0o600))
            f.write(b"capability-only")
            f.flush()
            os.fsync(f.fileno())
            if native(f.fileno(), fd, b"witness", 0):
                why = ctypes.get_errno()
                self.assertEqual(list(d.iterdir()), [], "failure left materialized content")
                if why in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOENT):
                    self.skipTest("NO-GO: anonymous APFS clone unavailable: " + str(why))
                self.fail(f"unexpected anonymous clone errno {why}")
            clone = d / "witness"
            self.assertEqual(clone.read_bytes(), b"capability-only")
            self.assertNotEqual(clone.stat().st_ino, s.st_ino)

    def test_verified_anonymous_clone_and_cold_plaintext_remain_inert(self):
        self.prove_clone_supported()
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as observer:
            observer.bind(("127.0.0.1", 0))
            observer.listen(1)
            observer.setblocking(False)
            rows = self.rows + (("user", f"只是文字 http://127.0.0.1:{observer.getsockname()[1]}/sample"),)
            archive = self.src / "selected.json"
            raw = stock.encode_history(self.title, rows)
            _private_file(archive, raw)
            original = _stamp(archive)
            # Stores and ordinary model histories are real, but synthetic and
            # independent of the archive. No current chat is an import target.
            with closing(AssistantStore(self.root / "ordinary.sqlite")) as store:
                a, b = [store.new_thread(self.title)["id"] for _ in range(2)]
                store.append(a, "user", "A-live-only")
                store.append(b, "user", "B-live-only")
                store.save_memory("saved only in the live store")
                before = tuple(store._db.iterdump())
                model_a, model_b = store.model_history(a), store.model_history(b)
                # QA created and closed this exact archive. Reading our own
                # cold fixture supplies known bytes, NOT a product path reader.
                payload = archive.read_bytes()
                self.assertEqual(payload, raw)
                self.assertIsNone(self.writer_call("output.json", payload))
                target = self.dst / "output.json"
                self.assertEqual(tuple(self.dst.iterdir()), (target,))
                self.assertEqual(tuple(self.src.iterdir()), (archive,))
                self.assertEqual((_stamp(archive), archive.read_bytes()), (original, raw))
                s = target.lstat()
                self.assertTrue(stat.S_ISREG(s.st_mode))
                self.assertEqual((s.st_uid, stat.S_IMODE(s.st_mode), s.st_nlink, s.st_size),
                                 (os.getuid(), 0o600, 1, len(raw)))
                self.assertNotEqual(s.st_ino, archive.stat().st_ino)
                self.assertEqual(len(_run("/bin/ls", "-lde", str(target)).splitlines()), 1)
                self.assertEqual(target.read_bytes(), raw)
                # This decode is a portable content check, NOT a Mac pathname
                # reader or proof of a safe user-selected file descriptor.
                self.assertEqual(stock.decode_history(target.read_bytes()), (self.title, rows))
                self.assertFalse(stock.FILE_IO_SUPPORTED)
                with self.assertRaises(ValueError):
                    stock.read_archive(target)
                self.assertEqual((store.model_history(a), store.model_history(b)), (model_a, model_b))
                self.assertEqual(tuple(store._db.iterdump()), before)
            with self.assertRaises(BlockingIOError):
                observer.accept()

    def test_incomplete_or_extra_authority_fields_never_create_a_file(self):
        invalid = (b"", self.raw[:-3], self.raw.replace(b'"version":1', b'"version":1,"model":"synthetic"'),
                   self.raw + b" " * stock.MAX_FILE_BYTES)
        for data in invalid:
            with self.subTest(size=len(data)):
                with self.assertRaises(ValueError):
                    self.writer_call("incomplete.json", data)
                self.assertEqual(list(self.dst.iterdir()), [])
                self.assertEqual(list(self.src.iterdir()), [])

    def test_existing_regular_hardlink_and_symlink_never_replaced(self):
        original = self.dst / "occupied.json"
        _private_file(original, b"owned unrelated content")
        hard, link = self.dst / "hard.json", self.dst / "link.json"
        for name in (original, hard, link):
            with self.subTest(path=name.name):
                if name == original:
                    self.assertEqual(original.stat().st_nlink, 1)
                elif name == hard:
                    os.link(original, hard)
                else:
                    link.symlink_to(original)
                initial = {p: _stamp(p) for p in self.dst.iterdir()}
                with self.assertRaises(FileExistsError):
                    self.writer_call(name.name)
                self.assertEqual({p: _stamp(p) for p in self.dst.iterdir()}, initial)
                self.assertEqual(original.read_bytes(), b"owned unrelated content")

    def test_inherited_acl_on_destination_or_anchor_refuses_without_publication(self):
        self.prove_clone_supported()
        # A successful clean sibling/calibration makes rejection attributable to
        # ACL/identity, not a generally nonfunctional candidate.
        self.writer_call("control.json")
        for path in (self.dst, self.root):
            with self.subTest(path=path.name):
                _run("/bin/chmod", "+a", "everyone allow read,file_inherit,only_inherit", str(path))
                aces = _run("/bin/ls", "-lde", str(path)).splitlines()[1:]
                self.assertTrue(any(b"file_inherit" in row for row in aces))
                try:
                    with self.assertRaises(stock.ArchiveLocationRefused):
                        self.writer_call("not-created.json")
                    self.assertEqual([p.name for p in self.dst.iterdir()], ["control.json"])
                    self.assertEqual(_run("/bin/ls", "-lde", str(path)).splitlines()[1:], aces)
                finally:
                    _fixture_acl_clear(path)

    def test_selected_parent_replaced_fails_without_either_destination_changed(self):
        retired = self.root / "retired"
        self.dst.rename(retired)
        self.dst.mkdir(mode=0o700)
        with self.assertRaises(stock.ArchiveLocationRefused):
            self.writer_call("must-not-appear.json")
        self.assertEqual(list(retired.iterdir()), [])
        self.assertEqual(list(self.dst.iterdir()), [])

    def test_direct_then_hardlink_active_sqlite_preserves_real_writer_lock(self):
        live, alias = self.dst / "active.json", self.dst / "alias.json"
        with closing(sqlite3.connect(live, timeout=0, isolation_level=None)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("CREATE TABLE q(t TEXT)")
            live.chmod(0o600)
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO q VALUES ('pending private text')")
            # NEVER open/read/close a second parent-process data FD to this live
            # inode. A competing PROCESS checks lock continuity immediately
            # before and after EACH action.
            def locked():
                r = subprocess.run([sys.executable, "-IB", "-c", _WRITER_LOCK, str(live)],
                                   timeout=10, capture_output=True)
                self.assertEqual(r.returncode, 0, "independent writer did not observe SQLITE_BUSY")
            for path in (live, alias):
                if path == alias:
                    os.link(live, alias)
                    self.assertTrue(os.path.samestat(live.stat(), alias.stat()))
                stamp = _stamp(path)
                locked()
                with self.assertRaises(FileExistsError):
                    self.writer_call(path.name)
                locked()
                for do in (lambda: stock.read_archive(path), lambda: stock.write_archive(path, self.raw)):
                    with self.assertRaises(ValueError):
                        do()
                    locked()
                self.assertEqual(_stamp(path), stamp)
                self.assertEqual(db.execute("SELECT t FROM q").fetchall(), [("pending private text",)])
            db.rollback()
            self.assertEqual(db.execute("SELECT t FROM q").fetchall(), [])
        with closing(sqlite3.connect(live, timeout=0)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("SELECT count(*) FROM q").fetchone(), (0,))
