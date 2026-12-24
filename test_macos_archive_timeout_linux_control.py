"""Linux-only process/FD lifetime controls for a *future* archive supervisor.

No Apple APIs, archive data, application route or production integration.
The legacy negative intentionally violates archive_anchor_lease's documented
caller obligation (no surviving child); it shows why timeout cannot prove
termination. The new witness owns only a disposal fixture directory descriptor,
NOT a NativeWorkspacePin or any user workspace. It tests supervision semantics,
not Mac peer identity, native write safety, or a release-ready design.
"""
from contextlib import closing
import errno
import os
from pathlib import Path
import select
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import unittest

from ordinary_native_text_owner import NativeWorkspacePin


# The child receives only the numeric directory capability, expected metadata
# and control pipes. It never reads file contents, opens paths inside the
# directory, writes a file, or receives a real archive payload.
_CHILD = r"""
import errno, os, stat, sys
fd, dev, ino = map(int, sys.argv[1:4])
allowed = {0, 1, 2, fd}
live = set()
for name in os.listdir('/proc/self/fd'):
    n = int(name)
    try:
        os.fstat(n)
    except OSError as error:
        if error.errno == errno.EBADF:
            continue
        raise
    live.add(n)
if fd < 3 or live != allowed:
    sys.exit(31)
def identity():
    info = os.fstat(fd)
    return (stat.S_ISDIR(info.st_mode), info.st_dev, info.st_ino,
            info.st_uid, stat.S_IMODE(info.st_mode))
expected = (True, dev, ino, os.geteuid(), 0o700)
if identity() != expected:
    sys.exit(32)
os.write(1,b'H')
if os.read(0,1) != b'R':
    sys.exit(33)
if identity() != expected:
    sys.exit(34)
os.write(1,b'E')
"""


def _spawn(fd, directory):
    info=os.fstat(fd)
    assert stat.S_ISDIR(info.st_mode) and info.st_uid==os.geteuid() and stat.S_IMODE(info.st_mode)==0o700
    return subprocess.Popen([sys.executable,"-IBS","-c",_CHILD,str(fd),str(info.st_dev),str(info.st_ino)],
                            cwd=directory,env={"LC_ALL":"C"},pass_fds=(fd,),
                            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)


def _marker(proc, wanted):
    if not select.select([proc.stdout],[],[],5)[0] or os.read(proc.stdout.fileno(),1)!=wanted:
        raise AssertionError("cooperative fixture did not reach its metadata-only barrier")


def _release(proc):
    proc.stdin.write(b'R')
    proc.stdin.flush()
    _marker(proc,b'E')


def _clean_child(proc):
    # EOF safely ends this particular reviewed synthetic child if an earlier
    # assertion failed. Production timeout cannot infer exit from socket EOF.
    if proc.stdin and not proc.stdin.closed:
        proc.stdin.close()
    proc.wait(timeout=5)
    if proc.stdout:
        proc.stdout.close()


class _SyntheticSupervisor:
    """Single-use *test witness*, not a product API or a workspace lease transfer.

    The only blocking wait belongs to the owner worker, which owns the actual
    Popen child identity and the private directory dup. The caller's deadline
    publishes only unknown and does not close the child/lease or submit again.
    The small state lock is never held around the child wait. Nothing here
    treats a timeout as cancellation, signals a PID, or guesses publication.
    """
    def __init__(self, fd, directory):
        self.fd=os.dup(fd)
        self.info=os.fstat(self.fd)
        self.directory=directory
        self.state_lock=Lock()
        self.done=Event()
        self.phase="ready"
        self.uncertain=False
        self.child=None
        self.worker=None
        self.exit_status=None
        self.lease_open=True

    def start(self):
        with self.state_lock:
            if self.phase!="ready":
                return False
            self.phase="starting"
        try:
            child=_spawn(self.fd,self.directory)
        except BaseException:
            with self.state_lock:
                os.close(self.fd)
                self.lease_open=False
                self.phase="terminal"
                self.uncertain=True
                self.done.set()
            raise
        with self.state_lock:
            self.child=child
            self.phase="held"
        self.worker=Thread(target=self._owner_wait)
        self.worker.start()
        return True

    def _owner_wait(self):
        status=self.child.wait()
        with self.state_lock:
            self.exit_status=status
            os.close(self.fd)
            self.lease_open=False
            self.phase="terminal"
            self.done.set()

    def receipt(self, seconds):
        expired=not self.done.wait(seconds)
        with self.state_lock:
            if expired:
                self.uncertain=True
            return "unknown" if self.uncertain or self.exit_status!=0 else "synthetic-exit"

    def close_requested(self):
        with self.state_lock:
            # A caller cannot close an active/starting child or substitute a
            # directory descriptor. Verify exit in the owner; not a PID guess.
            return self.phase=="terminal"

    def clean(self):
        if self.child is None:
            if self.lease_open:
                os.close(self.fd)
                self.lease_open=False
            return
        if self.child.stdin and not self.child.stdin.closed:
            self.child.stdin.close()
        self.worker.join(5)
        if self.child.stdout:
            self.child.stdout.close()
        if self.worker.is_alive():
            raise AssertionError("cooperative fixture did not complete owner wait")


@unittest.skipUnless(sys.platform=="linux" and hasattr(os,"geteuid") and os.geteuid()!=0,
                     "real unprivileged Linux child/FD lifetime witness only")
class ArchiveTimeoutLinuxControls(unittest.TestCase):
    def setUp(self):
        self.scratch=Path(self.enterContext(TemporaryDirectory(prefix="pa-archive-lifetime-"))).resolve()
        self.workspace=self.scratch/"workspace"
        self.workspace.mkdir(0o700)
        self.db=self.workspace/"synthetic.sqlite"
        self.db.touch(mode=0o600)
        self.sibling=self.scratch/"unrelated"
        self.sibling.mkdir(0o700)
        self.sentinel=self.sibling/"sentinel"
        self.sentinel.write_bytes(b"unrelated synthetic sentinel")
        self.sentinel.chmod(0o600)
        # Keep an unrelated directory descriptor live in the parent. The
        # child's actual /proc/self/fd enumeration must prove it was not inherited.
        self.sibling_fd=os.open(self.sibling,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        self.addCleanup(os.close,self.sibling_fd)
        self.assertFalse(os.get_inheritable(self.sibling_fd))
        self.addCleanup(self._unchanged)

    def _unchanged(self):
        self.assertEqual({p.name for p in self.scratch.iterdir()},{"workspace","unrelated"})
        self.assertEqual(list(self.workspace.iterdir()),[self.db])
        self.assertEqual(self.db.read_bytes(),b"")
        self.assertEqual(list(self.sibling.iterdir()),[self.sentinel])
        self.assertEqual(self.sentinel.read_bytes(),b"unrelated synthetic sentinel")

    def test_legacy_sync_scope_does_not_prove_its_child_exited_at_deadline(self):
        proc=None
        with closing(NativeWorkspacePin(self.db)) as pin:
            try:
                with pin.archive_anchor_lease() as (fd,absolute):
                    self.assertEqual(absolute,str(self.workspace))
                    proc=_spawn(fd,self.workspace)
                    _marker(proc,b'H')
                    self.assertIsNone(proc.poll())
                # Negative control ONLY: this deliberately breaches the
                # caller's no-surviving-child contract. Scope exit and even
                # pin close don't revoke a child's already acquired directory.
                self.assertIsNone(proc.poll())
                pin.close()
                self.assertFalse(pin.current())
                _release(proc)
                self.assertEqual(proc.wait(timeout=5),0)
            finally:
                if proc is not None:
                    _clean_child(proc)

    def test_retaining_existing_sync_lease_blocks_the_same_pin_current_lock(self):
        attempted,finished=Event(),Event()
        result=[]
        proc=probe=None
        with closing(NativeWorkspacePin(self.db)) as pin:
            def inspect():
                attempted.set()
                result.append(pin.current())
                finished.set()
            try:
                with pin.archive_anchor_lease() as (fd,_):
                    proc=_spawn(fd,self.workspace)
                    _marker(proc,b'H')
                    probe=Thread(target=inspect)
                    probe.start()
                    self.assertTrue(attempted.wait(2))
                    self.assertFalse(finished.wait(.10),
                                     "existing current() entered while the sync lease lock was held")
                    self.assertIsNone(proc.poll())
                    _release(proc)
                    self.assertEqual(proc.wait(timeout=5),0)
                    self.assertFalse(finished.is_set(),
                                     "actual child exit itself does not release the caller's context lock")
                self.assertTrue(finished.wait(2))
                self.assertEqual(result,[True])
            finally:
                if proc is not None:
                    _clean_child(proc)
                if probe is not None:
                    probe.join(5)
                    self.assertFalse(probe.is_alive())

    def test_independent_owner_holds_lease_after_deadline_until_actual_exit(self):
        original=os.open(self.workspace,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            owner=_SyntheticSupervisor(original,self.workspace)
        finally:
            os.close(original)
        try:
            self.assertTrue(owner.start())
            _marker(owner.child,b'H')
            self.assertEqual(owner.receipt(.05),"unknown")
            self.assertFalse(owner.done.is_set())
            self.assertTrue(owner.lease_open)
            self.assertTrue(os.path.samestat(os.fstat(owner.fd),owner.info))
            # A different caller must promptly get refusal, rather than wait
            # for the child, close its lease, or schedule another attempt.
            answers=[]
            fence=Thread(target=lambda: answers.extend((owner.close_requested(),owner.start())))
            fence.start()
            fence.join(2)
            self.assertFalse(fence.is_alive(),"caller-facing fence blocked on child completion")
            self.assertEqual(answers,[False,False])
            self.assertTrue(owner.lease_open)
            _release(owner.child)
            self.assertTrue(owner.done.wait(5))
            owner.worker.join(5)
            self.assertFalse(owner.worker.is_alive())
            self.assertEqual(owner.exit_status,0)
            self.assertFalse(owner.lease_open)
            self.assertTrue(owner.close_requested())
            self.assertFalse(owner.start())
            self.assertEqual(owner.receipt(0),"unknown","deadline was never an implicit retry or success")
        finally:
            owner.clean()

    def test_actual_abnormal_child_exit_releases_only_after_wait_and_never_reports_success(self):
        fd=os.open(self.workspace,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            owner=_SyntheticSupervisor(fd,self.workspace)
        finally:
            os.close(fd)
        try:
            self.assertTrue(owner.start())
            _marker(owner.child,b'H')
            self.assertEqual(owner.receipt(.05),"unknown")
            self.assertTrue(owner.lease_open)
            # The independently reviewed fixture exits with 33 on EOF, not
            # a successful marker. The owner still must observe real exit.
            owner.child.stdin.close()
            self.assertTrue(owner.done.wait(5))
            owner.worker.join(5)
            self.assertEqual(owner.exit_status,33)
            self.assertFalse(owner.lease_open)
            self.assertEqual(owner.receipt(0),"unknown")
            self.assertFalse(owner.start())
        finally:
            owner.clean()
