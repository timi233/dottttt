"""Unshipped Linux witness of an actual NativeWorkspacePin's owned lease.

No archive bytes, native Apple API, user workspace, model, app registration or
release. Reuses the reviewed metadata-only Linux child. An actual ordinary
owner would have to route *all* pin access and shutdown through a reviewed
nonblocking protocol; existing bare Pin.current()/close() still block.
"""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import unittest

from ordinary_native_text_owner import NativeArchiveAnchorRefused, NativeWorkspacePin
from test_macos_archive_timeout_linux_control import _spawn, _marker, _release


class _PinOwnerWitness:
    """Own exactly one fixture operation, not a transferable lease or runner.

    Caller relinquishes operational access to its Pin until this witness has
    returned a *verified exit and ended lease*. It remains responsible for
    closing the original Pin only after all ordinary SQLite connections close.
    """
    def __init__(self, pin, *, hold_exit_witness=False):
        if type(pin) is not NativeWorkspacePin:
            raise ValueError("exact foreground fixture pin required")
        self._pin = pin
        self._lock = Lock()
        self._done = Event()
        self._reached = Event()
        self._fixture_release = Event()
        self._fixture_abnormal = False
        self._wait_reached = Event()
        self._allow_wait = Event()
        if not hold_exit_witness:
            self._allow_wait.set()
        self._worker = None
        self._phase = "ready"
        self._shutdown_requested = False
        self._uncertain = False
        self._lease_held = False
        self._started = 0
        self._exited = False
        self._code = None
        self._result = None

    def status(self):
        with self._lock:
            return (self._phase, self._shutdown_requested, self._lease_held,
                    self._started, self._exited)

    def try_current(self):
        # Candidate-only adapter to today's actual Pin, NOT a product API.
        # Existing current() takes this lock blocking. Refuse quickly rather
        # than allowing either UI inspection or shutdown to stall behind a
        # child: no promise that a busy pin is invalid or current.
        with self._lock:
            if self._phase in ("starting","admitted","held") or self._lease_held:
                return "busy"
            if self._shutdown_requested:
                return "shutdown-requested"
            if not self._pin._lock.acquire(blocking=False):
                return "busy"
            try:
                return "current" if self._pin._current_locked() else "retired"
            finally:
                self._pin._lock.release()

    def request_close(self):
        # This is a shutdown fence, not Pin.close(), a PID signal, or an
        # acknowledgement that SQLite or the held child has terminated.
        with self._lock:
            self._shutdown_requested = True
            if self._phase in ("starting","admitted","held") or self._lease_held:
                self._uncertain = True
                return "busy-quarantined"
            return "ordinary-owner-must-close-after-sqlite"

    def start(self):
        with self._lock:
            if self._phase != "ready" or self._shutdown_requested:
                return False
            self._phase = "starting"
            self._worker = Thread(target=self._run, name="synthetic-pin-owner")
            try:
                self._worker.start()
            except RuntimeError:
                self._phase = "terminal"
                self._uncertain = True
                self._result = "unknown"
                self._done.set()
                return False
        return True

    def _wait_actual_exit(self, proc):
        # No timeout on this owner wait. An unavailable wait result is never
        # termination. Keep the lease quarantined while requesting actual exit
        # evidence again. This is a status wait, not a replay of the operation.
        self._wait_reached.set()
        # Deterministic synthetic gate: the child may have completed its
        # metadata rendezvous but an exit witness has not yet been obtained.
        self._allow_wait.wait()
        while True:
            try:
                code = proc.wait()
                if type(code) is int:
                    with self._lock:
                        self._exited = True
                        self._code = code
                    return
            except BaseException:
                # This owner is not a cancellable UI task: an exceptional
                # wait cannot unwind the still-live capability context.
                pass
            with self._lock:
                self._uncertain = True
            Event().wait(.05)

    def _run(self):
        exited_lease = False
        refused_before_child = False
        try:
            # Acquire and exit in this sole owner worker. No transferring a
            # context manager, raw descriptor, lock or process handle to UI.
            with self._pin.archive_anchor_lease() as (fd, absolute):
                with self._lock:
                    self._lease_held = True
                    if self._shutdown_requested:
                        refused_before_child = True
                        return
                    self._phase = "admitted"
                # Only this known metadata-only *fixture* helper is launched.
                # A real launch adapter requires separate code/peer admission.
                proc = _spawn(fd, Path(absolute))
                with self._lock:
                    self._phase = "held"
                    self._started += 1
                try:
                    _marker(proc,b'H')
                    self._reached.set()
                    self._fixture_release.wait()
                    if not self._fixture_abnormal:
                        _release(proc)
                    # The explicit abnormal fixture leaves the known child
                    # waiting on its control pipe; EOF below yields code 33.
                finally:
                    # EOF is known to stop this particular cooperative test
                    # child. But even here EOF is NOT evidence that it exited.
                    try:
                        if proc.stdin and not proc.stdin.closed:
                            proc.stdin.close()
                    finally:
                        self._wait_actual_exit(proc)
                        if proc.stdout:
                            proc.stdout.close()
            exited_lease = True
        except NativeArchiveAnchorRefused:
            refused_before_child = True
        except BaseException:
            with self._lock:
                self._uncertain = True
        finally:
            with self._lock:
                # Only execution after the owner has left the pin context is
                # terminal; if native actual exit was not proved, no success.
                self._lease_held = False
                self._phase = "terminal"
                self._result = ("unknown" if self._uncertain else
                    "refused-before-child" if refused_before_child and not self._started else
                    "synthetic-exit" if exited_lease and self._exited and self._code == 0
                    else "unknown")
                self._done.set()

    def receipt(self, seconds):
        if not self._done.wait(seconds):
            with self._lock:
                self._uncertain = True
            return "unknown"
        with self._lock:
            return "unknown" if self._uncertain else self._result

    def fixture_at_barrier(self, seconds=5):
        return self._reached.wait(seconds)

    def fixture_complete(self, *, abnormal=False):
        # Test rendezvous only; the caller never receives stdin, pid or fd.
        with self._lock:
            if not self._fixture_release.is_set():
                self._fixture_abnormal = abnormal
                self._fixture_release.set()

    def fixture_waiting_for_verified_exit(self):
        return self._wait_reached.wait(5)

    def fixture_release_exit_witness(self):
        self._allow_wait.set()

    def ensure_fixture_stopped(self):
        self.fixture_complete()
        self.fixture_release_exit_witness()
        if self._worker is not None:
            self._worker.join(7)
            if self._worker.is_alive():
                raise AssertionError("metadata-only fixture did not stop")


# Separate process probes actual SQLite writer exclusion; it never writes or
# reads application content. Unlike in-process connections, this also detects
# a wrongly released POSIX record lock when an unrelated DB fd is closed.
_LOCK_PROBE = """
import sqlite3,sys
with sqlite3.connect(sys.argv[1],timeout=0,isolation_level=None) as db:
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as e:
        sys.exit(0 if e.sqlite_errorcode==sqlite3.SQLITE_BUSY else 2)
    db.rollback()
sys.exit(3)
"""


@unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0,
                     "actual unprivileged Linux fixture only; not Mac evidence")
class PinOwnerControls(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(TemporaryDirectory(prefix="pa-pin-owner-"))).resolve()
        self.workspace=self.home/"workspace"
        self.workspace.mkdir(0o700)
        self.db=self.workspace/"empty.sqlite"
        self.db.touch(mode=0o600)
        self.pin=NativeWorkspacePin(self.db)
        self.addCleanup(self.pin.close)
        self.owner=_PinOwnerWitness(self.pin)
        self.addCleanup(self.owner.ensure_fixture_stopped)

    def prompt(self, callback):
        result=[]
        def check():
            result.append(callback())
        thread=Thread(target=check)
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive(),"caller-facing operation blocked behind child")
        self.assertEqual(len(result),1)
        return result[0]

    def lock_busy(self):
        witness=subprocess.run([sys.executable,"-IBS","-c",_LOCK_PROBE,str(self.db)],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            env={"LC_ALL":"C"},cwd=self.workspace,close_fds=True,timeout=5)
        self.assertEqual(witness.returncode,0,"SQLite writer lock was lost")

    def test_actual_pin_busy_quarantine_and_sqlite_lock_until_exit(self):
        with closing(sqlite3.connect(self.db,timeout=0,isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            try:
                self.lock_busy()
                file_stamp=os.fstat(self.pin._file)
                directory_stamp=os.fstat(self.pin._dir)
                self.assertTrue(self.owner.start())
                self.assertTrue(self.owner.fixture_at_barrier())
                self.assertEqual(self.owner.receipt(.05),"unknown")
                self.assertEqual(self.owner.status(),("held",False,True,1,False))
                self.assertEqual(self.prompt(self.owner.try_current),"busy")
                self.assertFalse(self.prompt(self.owner.start))
                # Competing actual Pin borrow is an independent busy refusal,
                # not just the wrapper's tracking state.
                def compete():
                    try:
                        with self.pin.archive_anchor_lease():
                            return "incorrectly-admitted"
                    except NativeArchiveAnchorRefused:
                        return "refused"
                self.assertEqual(self.prompt(compete),"refused")
                self.assertEqual(self.prompt(self.owner.request_close),"busy-quarantined")
                self.assertEqual(self.owner.status(),("held",True,True,1,False))
                self.assertTrue(os.path.samestat(file_stamp,os.fstat(self.pin._file)))
                self.assertTrue(os.path.samestat(directory_stamp,os.fstat(self.pin._dir)))
                self.lock_busy()
                self.owner.fixture_complete()
                self.assertEqual(self.owner.receipt(5),"unknown")
                self.assertEqual(self.owner.status(),("terminal",True,False,1,True))
                self.assertEqual(self.owner.request_close(),"ordinary-owner-must-close-after-sqlite")
                self.assertEqual(self.owner.try_current(),"shutdown-requested")
                self.assertFalse(self.owner.start())
                # Even after actual child exit, this witness must NOT close
                # the original Pin while ordinary SQLite is still in use.
                self.assertTrue(os.path.samestat(file_stamp,os.fstat(self.pin._file)))
                self.lock_busy()
            finally:
                self.owner.ensure_fixture_stopped()
                writer.rollback()
        self.assertTrue(self.pin.current())
        self.assertEqual(self.db.read_bytes(),b"")
        self.assertEqual(list(self.workspace.iterdir()),[self.db])

    def test_actual_pin_remains_usable_after_timely_synthetic_exit(self):
        self.assertEqual(self.owner.try_current(),"current")
        self.assertTrue(self.owner.start())
        self.assertTrue(self.owner.fixture_at_barrier())
        self.owner.fixture_complete()
        self.assertEqual(self.owner.receipt(5),"synthetic-exit")
        self.assertEqual(self.owner.status(),("terminal",False,False,1,True))
        self.assertEqual(self.owner.try_current(),"current")
        self.assertFalse(self.owner.start())

    def test_already_borrowed_pin_refuses_without_new_child_or_waiting(self):
        with self.pin.archive_anchor_lease():
            self.assertEqual(self.prompt(self.owner.try_current),"busy")
            self.assertTrue(self.owner.start())  # schedules an admission attempt
            self.assertEqual(self.owner.receipt(3),"refused-before-child")
            self.assertEqual(self.owner.status(),("terminal",False,False,0,False))
            self.assertEqual(self.prompt(self.owner.try_current),"busy")
        self.assertEqual(self.owner.try_current(),"current")
        self.assertFalse(self.owner.start())

    def test_path_replacement_during_actual_lease_remains_retired_after_exit(self):
        self.assertTrue(self.owner.start())
        self.assertTrue(self.owner.fixture_at_barrier())
        moved=self.home/"moved"
        self.workspace.rename(moved)
        try:
            self.assertEqual(self.owner.receipt(.05),"unknown")
            self.assertEqual(self.owner.status(),("held",False,True,1,False))
            self.owner.fixture_complete()
            self.assertEqual(self.owner.receipt(5),"unknown")
            self.assertEqual(self.owner.status(),("terminal",False,False,1,True))
        finally:
            self.owner.ensure_fixture_stopped()
            moved.rename(self.workspace)
        self.assertEqual(self.owner.try_current(),"retired")
        self.assertFalse(self.pin.current())
        self.assertFalse(self.owner.start())
        self.assertEqual(list(self.workspace.iterdir()),[self.db])

    def test_marker_completion_without_exit_witness_still_holds_actual_lease(self):
        owner=_PinOwnerWitness(self.pin,hold_exit_witness=True)
        try:
            self.assertTrue(owner.start())
            self.assertTrue(owner.fixture_at_barrier())
            owner.fixture_complete()
            self.assertTrue(owner.fixture_waiting_for_verified_exit())
            self.assertEqual(owner.status(),("held",False,True,1,False))
            self.assertEqual(owner.receipt(.05),"unknown")
            self.assertEqual(self.prompt(owner.try_current),"busy")
            self.assertEqual(self.prompt(owner.request_close),"busy-quarantined")
            self.assertFalse(owner.start())
            owner.fixture_release_exit_witness()
            self.assertEqual(owner.receipt(5),"unknown")
            self.assertEqual(owner.status(),("terminal",True,False,1,True))
        finally:
            owner.ensure_fixture_stopped()
        self.assertTrue(self.pin.current())

    def test_actual_abnormal_exit_is_not_synthetic_success(self):
        self.assertTrue(self.owner.start())
        self.assertTrue(self.owner.fixture_at_barrier())
        self.owner.fixture_complete(abnormal=True)
        self.assertEqual(self.owner.receipt(5),"unknown")
        self.assertEqual(self.owner.status(),("terminal",False,False,1,True))
        self.assertEqual(self.owner._code,33)
        self.assertEqual(self.owner.try_current(),"current")
        self.assertFalse(self.owner.start())

    def test_shutdown_before_admission_does_not_close_or_spawn(self):
        self.assertEqual(self.owner.request_close(),"ordinary-owner-must-close-after-sqlite")
        self.assertFalse(self.owner.start())
        self.assertEqual(self.owner.try_current(),"shutdown-requested")
        self.assertTrue(self.pin.current())
        self.assertEqual(self.owner.status(),("ready",True,False,0,False))


if __name__=="__main__":
    unittest.main()
