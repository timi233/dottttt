"""Unshipped Linux owner integration witness; never launch a real archive helper.

The only transfer is a private fixture directory and a fixed synthetic packet.
This is cooperative process-lifetime evidence, not Darwin peer identity, an
arbitrary runner, production shutdown, or a grant to publish/archive anything.
"""
from array import array
from contextlib import closing
import os
from pathlib import Path
import socket
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_store import AssistantStore
from ordinary_native_text_owner import NativeTextOwner, NativeWorkspacePin
from test_macos_archive_pin_owner_candidate import _LOCK_PROBE


_BODY = b"one fixed synthetic packet, not an archive"
_CHILD = r'''
from array import array
import errno, os, socket, stat, sys
sfd,dev,ino=map(int,sys.argv[1:4])

def live():
    result=set()
    for name in os.listdir('/proc/self/fd'):
        fd=int(name)
        try:
            os.fstat(fd)
        except OSError as e:
            if e.errno==errno.EBADF:
                continue
            raise
        result.add(fd)
    return result

assert live()=={0,1,2,sfd}
s=socket.socket(fileno=sfd)
s.sendall(b'M')
size=array('i').itemsize
msg,anc,flags,addr=s.recvmsg(1,socket.CMSG_SPACE(size),socket.MSG_CMSG_CLOEXEC)
if not msg and not anc:
    sys.exit(36)   # known fixture stopped before any directory arrived
assert msg==b'D' and not flags & (socket.MSG_TRUNC|socket.MSG_CTRUNC)
assert len(anc)==1 and anc[0][:2]==(socket.SOL_SOCKET,socket.SCM_RIGHTS) and len(anc[0][2])==size
rights=array('i'); rights.frombytes(anc[0][2]); fd=rights[0]
def check():
    st=os.fstat(fd)
    assert fd>2 and not os.get_inheritable(fd) and live()=={0,1,2,sfd,fd}
    assert stat.S_ISDIR(st.st_mode) and (st.st_dev,st.st_ino,st.st_uid,stat.S_IMODE(st.st_mode))==(dev,ino,os.geteuid(),0o700)
check()
s.sendall(b'A')
body=s.recv(100)
if not body:
    check(); os.close(fd); s.close(); sys.exit(37)  # rights only, no body
assert body==b'one fixed synthetic packet, not an archive'
# This is a real delivered payload acknowledgement, NOT process termination.
check(); s.sendall(b'B')
cmd=s.recv(1)
check(); os.close(fd); s.close()
sys.exit(0 if cmd==b'R' else 35)
'''


def _marker(sock, expected):
    if sock.recv(1) != expected:
        raise ValueError("fixture rendezvous failed")


class _OwnedWorkspaceFixture:
    """Own the Real Pin+Store+NativeTextOwner from construction to closure.

    The candidate does not retrofit today's public raw owner references. It
    creates its own disposable scope and exposes only a fixed set of calls.
    No callable, pathname, descriptor or process handle is accepted by the
    archive operation. No raw object is returned to the caller. A real product
    would have to migrate *all* of its owners (including scheduler, Workbench
    and Markdown stores) to its separately reviewed equivalent of this gate.
    """
    def __init__(self, db, *, hold_sqlite=False):
        self.__pin = NativeWorkspacePin(db)
        try:
            self.__store = AssistantStore(db)
        except BaseException:
            self.__pin.close()
            raise
        self.__owner = None
        try:
            self.__store._ordinary_native_text_pin = self.__pin
            self.__thread = self.__store.new_thread("synthetic owner")["id"]
            self.__alive = Event(); self.__alive.set()
            self.__owner = NativeTextOwner(db, self.__store, service_port=8765,
                                           alive=self.__alive.is_set)
            if hold_sqlite:
                # Metadata-only test transaction. Independent process
                # tests prove the real SQLite lock lives through custody.
                self.__store._db.execute("BEGIN IMMEDIATE")
        except BaseException:
            if self.__owner is not None:
                self.__owner.close()
            # If an actual close raises, never proceed to the Pin close.
            self.__store.close()
            self.__pin.close()
            raise
        self.__lock = Lock()
        self.__phase = "idle"
        self.__retiring = False
        self.__started = False
        self.__uncertain = False
        self.__receipt = None
        self.__archive_done = Event()
        self.__body = Event()
        self.__release = Event()
        self.__closed = Event()
        self.__worker = None
        self.__closer = None
        self.__child_exit = None
        self.__children = 0
        self.__abnormal = False

    def status(self):
        with self.__lock:
            return (self.__phase, self.__retiring, self.__children,
                    self.__child_exit, self.__receipt)

    def _reserve(self):
        with self.__lock:
            if self.__retiring:
                return "shutdown-requested"
            if self.__phase != "idle":
                return "busy"
            self.__phase = "ordinary"
        return None

    def _maybe_close_locked(self):
        # Start cleanup on its own worker only after actual archive lease
        # release *and* any ordinary caller has finished. This short state
        # lock is not held across any SQLite, Pin, native call or child wait.
        if self.__retiring and self.__phase == "idle":
            self.__phase = "closing"
            self.__closer = Thread(target=self._close_all, name="fixture-close")
            try:
                self.__closer.start()
            except RuntimeError:
                self.__phase = "close-error"
                self.__closed.set()

    def _release_ordinary(self):
        with self.__lock:
            self.__phase = "idle"
            self._maybe_close_locked()

    def _ordinary(self, method, *args):
        refused = self._reserve()
        if refused:
            return refused
        try:
            return method(*args)
        finally:
            self._release_ordinary()

    def current(self):
        # Invoke the real existing owner profile (and Pin.current()), not a
        # cached boolean. Filesystem calls can stall, so do not hold state lock.
        return self._ordinary(self.__owner._profile)

    def prepare(self):
        return self._ordinary(self.__owner.prepare, self.__thread, 1,
                              "fixed synthetic never-send offer", "local-fixture", 8766)

    def approve(self, offer):
        return self._ordinary(self.__owner.approve, offer)

    def run(self, offer):
        # Tests ONLY call a previously revoked offer, or call while fenced.
        # No approved model turn will run; connect is forbidden by test guard.
        return self._ordinary(self.__owner.run, offer)

    def invalidate(self):
        return self._ordinary(self.__owner.invalidate)

    def request_close(self):
        with self.__lock:
            self.__alive.clear()
            self.__retiring = True
            if self.__phase == "archive":
                self.__uncertain = True
                self.__receipt = "unknown"
            self._maybe_close_locked()
            if self.__phase == "closed":
                return "closed"
            if self.__phase == "close-error":
                return "close-error"
            return "pending-close"

    def _close_all(self):
        try:
            # Real owner ordering. If SQLite close failed, the Pin must not
            # be closed; do not pretend shutdown completed or permit reuse.
            self.__owner.close()
            self.__store.close()
            self.__pin.close()
        except BaseException:
            with self.__lock:
                self.__phase = "close-error"
                self.__closed.set()
        else:
            with self.__lock:
                self.__phase = "closed"
                self.__closed.set()

    def start(self):
        with self.__lock:
            if self.__retiring or self.__phase != "idle" or self.__started:
                return False
            self.__started = True
            self.__phase = "archive"
            self.__worker = Thread(target=self._archive, name="fixture-archive")
            try:
                self.__worker.start()
            except RuntimeError:
                self.__uncertain = True
                self.__receipt = "unknown"
                self.__phase = "idle"
                self.__archive_done.set()
                return False
        return True

    def _wait_exit(self, proc):
        while True:
            try:
                code = proc.wait()
                if type(code) is int:
                    with self.__lock:
                        self.__child_exit = code
                    return
            except BaseException:
                pass
            # No missing/errored wait result can release custody.
            with self.__lock:
                self.__uncertain = True
                self.__receipt = "unknown"
            Event().wait(.05)

    def _archive(self):
        completed = False
        try:
            # The gate first excludes every ordinary call. Retire old review
            # offers; a pre-archive approval may not survive a new custody epoch.
            self.__owner.invalidate()
            with self.__pin.archive_anchor_lease() as (cap, _):
                with self.__lock:
                    if self.__retiring:
                        return
                info = os.fstat(cap)
                parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                with parent, child:
                    parent.settimeout(5)
                    proc = subprocess.Popen([sys.executable, "-IBS", "-c", _CHILD,
                                             str(child.fileno()), str(info.st_dev), str(info.st_ino)],
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, env={"LC_ALL": "C"},
                                            close_fds=True, pass_fds=(child.fileno(),))
                    try:
                        with self.__lock:
                            self.__children += 1
                        child.close()  # parent must not keep the child's socket half
                        _marker(parent, b"M")
                        # Serialize each one-shot, nonblocking transmission
                        # with shutdown. A returned close request cannot be
                        # followed by a fresh directory/body transfer. No
                        # blocking socket receive or child wait under this lock.
                        parent.setblocking(False)
                        with self.__lock:
                            if self.__retiring:
                                return
                            if parent.sendmsg([b"D"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                                        array("i", [cap]))], socket.MSG_DONTWAIT) != 1:
                                raise ValueError("fixture rights not delivered")
                        parent.settimeout(5)
                        _marker(parent, b"A")
                        parent.setblocking(False)
                        with self.__lock:
                            if self.__retiring:
                                return
                            if parent.send(_BODY, socket.MSG_DONTWAIT) != len(_BODY):
                                raise ValueError("fixture body not delivered")
                        parent.settimeout(5)
                        _marker(parent, b"B")
                        self.__body.set()
                        self.__release.wait()  # test only; never a production UI wait
                        if not self.__abnormal and parent.send(b"R") != 1:
                            raise ValueError("fixture completion marker failed")
                    finally:
                        # EOF is known to stop this cooperative child, but
                        # closing the fixture socket never proves process exit.
                        try:
                            parent.close()
                        finally:
                            self._wait_exit(proc)
            completed = True
        except BaseException:
            with self.__lock:
                self.__uncertain = True
        finally:
            with self.__lock:
                self.__receipt = ("synthetic-exit" if completed and
                                  not self.__uncertain and self.__child_exit == 0 else "unknown")
                self.__phase = "idle"
                self.__archive_done.set()
                self._maybe_close_locked()

    def receipt(self, seconds):
        with self.__lock:
            if not self.__started:
                return "not-started"
        expired = not self.__archive_done.wait(seconds)
        with self.__lock:
            if expired:
                self.__uncertain = True
                # A terminal result may race the expired wait. All future
                # views, including status(), must show the same unknown.
                self.__receipt = "unknown"
            return self.__receipt

    def fixture_body_received(self):
        return self.__body.wait(5)

    def fixture_release(self, *, abnormal=False):
        with self.__lock:
            if not self.__release.is_set():
                self.__abnormal = abnormal
                self.__release.set()

    def wait_closed(self, seconds):
        return self.__closed.wait(seconds) and self.status()[0] == "closed"

    def cleanup(self):
        self.fixture_release()
        self.request_close()
        if self.__worker is not None and self.__worker.ident is not None:
            self.__worker.join(7)
            if self.__worker.is_alive():
                raise AssertionError("fixture still owns child or lease")
        if not self.wait_closed(7):
            raise AssertionError("fixture closure not established")
        if self.__closer is not None and self.__closer.ident is not None:
            self.__closer.join(2)


@skipUnless(sys.platform == "linux" and hasattr(os, "geteuid") and os.geteuid() != 0,
            "unprivileged Linux SCM_RIGHTS + SQLite witness, not Darwin acceptance")
class OwnerIntegrationControls(TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory(prefix="pa-owner-gate-"))).resolve()
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir(0o700)
        self.db = self.workspace / "synthetic.sqlite"
        self.db.touch(mode=0o600)
        self.known_paths = {self.db}
        unrelated = self.tmp / "unrelated"
        unrelated.mkdir(0o700)
        self.sentinel = unrelated / "sentinel"
        self.sentinel.write_bytes(b"synthetic unrelated data")
        self.sentinel.chmod(0o600)
        # Ambient inheritance negative control: the fixture child's enumeration
        # must still permit only stdio, socket and the received directory.
        extra = os.open(unrelated, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.addCleanup(os.close, extra)
        os.set_inheritable(extra, True)
        self.addCleanup(lambda: self.assertEqual(self.sentinel.read_bytes(), b"synthetic unrelated data"))
        # No provider can be reached even if a stale offer is mistakenly run.
        self.connect = self.enterContext(patch("http.client.HTTPConnection.connect",
                                               side_effect=AssertionError("network forbidden")))

    def owner(self, **kwargs):
        self.known_paths.add(self.db)
        candidate = _OwnedWorkspaceFixture(self.db, **kwargs)
        self.addCleanup(candidate.cleanup)
        return candidate

    def prompt(self, callback, expected):
        actual = []
        t = Thread(target=lambda: actual.append(callback()))
        t.start(); t.join(2)
        self.assertFalse(t.is_alive(), "owner call blocked behind custody")
        self.assertEqual(actual, [expected])

    def lock_probe(self, busy):
        completed = subprocess.run([sys.executable, "-IBS", "-c", _LOCK_PROBE, str(self.db)],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env={"LC_ALL": "C"},
                                   cwd=self.tmp, close_fds=True, timeout=5)
        self.assertEqual(completed.returncode, 0 if busy else 3)

    def no_turn(self):
        with closing(sqlite3.connect(self.db, timeout=0)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_turn_operations").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_messages").fetchone()[0], 0)
        self.connect.assert_not_called()
        self.assertEqual(set(self.workspace.iterdir()), self.known_paths)

    def test_actual_rights_body_receipt_close_is_pending_until_exit_and_db_order(self):
        order = []
        original_owner = NativeTextOwner.close
        original_store = AssistantStore.close
        original_pin = NativeWorkspacePin.close
        def owner_close(obj):
            order.append("native-owner")
            return original_owner(obj)
        def store_close(obj):
            self.lock_probe(True)
            order.append("sqlite")
            return original_store(obj)
        def pin_close(obj):
            self.lock_probe(False)
            order.append("pin")
            return original_pin(obj)
        with patch.object(NativeTextOwner, "close", owner_close), \
             patch.object(AssistantStore, "close", store_close), \
             patch.object(NativeWorkspacePin, "close", pin_close):
            o = self.owner(hold_sqlite=True)
            old = o.prepare()
            self.assertTrue(o.approve(old))
            self.lock_probe(True)
            self.assertTrue(o.start())
            self.assertTrue(o.fixture_body_received())
            self.assertEqual(o.status(), ("archive", False, 1, None, None))
            # Actual body receipt is separated from process exit. Every
            # ordinary entry, including state and approval, must refuse now.
            self.assertEqual(o.receipt(.05), "unknown")
            for method in (o.current, o.prepare, lambda: o.approve(old), lambda: o.run(old), o.invalidate):
                self.prompt(method, "busy")
            self.prompt(o.start, False)
            self.prompt(o.request_close, "pending-close")
            self.assertFalse(o.wait_closed(.05))
            self.assertEqual(order, [])
            for method in (o.current, o.prepare, lambda: o.approve(old), lambda: o.run(old), o.invalidate):
                self.prompt(method, "shutdown-requested")
            self.prompt(o.start, False)
            self.lock_probe(True)
            o.fixture_release()
            self.assertEqual(o.receipt(5), "unknown")
            self.assertTrue(o.wait_closed(5))
            self.assertEqual(o.status(), ("closed", True, 1, 0, "unknown"))
            self.assertEqual(order, ["native-owner", "sqlite", "pin"])
            self.lock_probe(False)
            self.no_turn()

    def test_after_verified_exit_prior_native_approval_is_retired_and_no_replay(self):
        o = self.owner()
        previous = o.prepare()
        self.assertTrue(o.approve(previous))
        self.assertTrue(o.current())
        self.assertTrue(o.start())
        self.assertTrue(o.fixture_body_received())
        o.fixture_release()
        self.assertEqual(o.receipt(5), "synthetic-exit")
        self.assertTrue(o.current())
        self.assertFalse(o.approve(previous))
        self.assertEqual(o.run(previous).state, "not_authorized")
        self.assertFalse(o.start())
        newer = o.prepare()
        self.assertNotEqual(newer.operation, previous.operation)
        self.assertTrue(o.approve(newer))
        self.assertIsNone(o.invalidate())
        self.assertFalse(o.approve(newer))
        self.assertEqual(o.run(newer).state, "not_authorized")
        o.request_close()
        self.assertTrue(o.wait_closed(5))
        self.no_turn()

    def test_abnormal_child_after_body_ack_never_becomes_success(self):
        o = self.owner()
        self.assertTrue(o.start())
        self.assertTrue(o.fixture_body_received())
        o.fixture_release(abnormal=True)
        self.assertEqual(o.receipt(5), "unknown")
        self.assertEqual(o.status(), ("idle", False, 1, 35, "unknown"))
        self.assertTrue(o.current())
        self.assertFalse(o.start())
        self.assertEqual(o.request_close(), "pending-close")
        self.assertTrue(o.wait_closed(5))
        self.no_turn()

    def test_close_between_real_handshakes_prevents_later_rights_or_body(self):
        # Separate real subprocess runs in independent private workspace paths.
        # The fixture exits 36 only on receiving EOF with no rights, 37 only
        # after validating the actual received directory and receiving no body.
        for barrier, wanted in ((b"M", 36), (b"A", 37)):
            with self.subTest(barrier=barrier):
                self.db = self.workspace / ("before-rights.sqlite" if barrier == b"M" else "before-body.sqlite")
                self.db.touch(mode=0o600)
                o = self.owner()
                reached, resume = Event(), Event()
                marker = _marker
                def delayed(sock, expected):
                    marker(sock, expected)
                    if expected == barrier:
                        reached.set()
                        if not resume.wait(5):
                            raise AssertionError("fixture not released")
                with patch(f"{__name__}._marker", delayed):
                    try:
                        self.assertTrue(o.start())
                        self.assertTrue(reached.wait(3))
                        self.assertEqual(o.status(), ("archive", False, 1, None, None))
                        self.prompt(o.request_close, "pending-close")
                        self.assertFalse(o.wait_closed(.05))
                    finally:
                        resume.set()
                    self.assertEqual(o.receipt(5), "unknown")
                    self.assertTrue(o.wait_closed(5))
                    self.assertEqual(o.status(), ("closed", True, 1, wanted, "unknown"))
                    self.no_turn()

    def test_expired_receipt_is_consistent_in_status_after_real_success(self):
        o = self.owner()
        self.assertEqual(o.receipt(0), "not-started")
        self.assertTrue(o.start())
        self.assertTrue(o.fixture_body_received())
        self.assertEqual(o.receipt(.05), "unknown")
        self.assertEqual(o.status(), ("archive", False, 1, None, "unknown"))
        o.fixture_release()
        self.assertEqual(o.receipt(5), "unknown")
        self.assertEqual(o.status(), ("idle", False, 1, 0, "unknown"))
        self.assertTrue(o.current())
        self.assertFalse(o.start())
        self.assertEqual(o.request_close(), "pending-close")
        self.assertTrue(o.wait_closed(5))
        self.no_turn()

    def test_workspace_moved_after_rights_and_body_exit_retires_real_pin(self):
        o = self.owner()
        self.assertTrue(o.start())
        self.assertTrue(o.fixture_body_received())
        moved = self.tmp / "moved-workspace"
        self.workspace.rename(moved)
        try:
            o.fixture_release()
            self.assertEqual(o.receipt(5), "unknown")
            self.assertEqual(o.status(), ("idle", False, 1, 0, "unknown"))
        finally:
            self.workspace = moved.rename(self.workspace)
        self.assertFalse(o.current())
        self.assertFalse(o.start())
        self.assertEqual(o.request_close(), "pending-close")
        self.assertTrue(o.wait_closed(5))
        self.no_turn()

    def test_ordinary_admission_in_flight_is_not_escaped_by_start_or_close(self):
        o = self.owner(hold_sqlite=True)
        entered, release = Event(), Event()
        profile = NativeTextOwner._profile
        def slow_profile(obj):
            entered.set()
            if not release.wait(5):
                raise AssertionError("fixture gate not released")
            return profile(obj)
        with patch.object(NativeTextOwner, "_profile", slow_profile):
            result = []
            t = Thread(target=lambda: result.append(o.current()))
            t.start()
            try:
                self.assertTrue(entered.wait(3))
                self.prompt(o.start, False)
                self.prompt(o.current, "busy")
                self.prompt(o.request_close, "pending-close")
                self.assertFalse(o.wait_closed(.05))
                self.assertEqual(o.status(), ("ordinary", True, 0, None, None))
                self.lock_probe(True)
            finally:
                release.set(); t.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual(result, [False])
            self.assertTrue(o.wait_closed(5))
            self.assertEqual(o.status(), ("closed", True, 0, None, None))
            self.lock_probe(False)
            self.no_turn()


if __name__ == "__main__":
    import unittest
    unittest.main()
