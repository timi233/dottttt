"""Combined *uninstalled* held-directory/termination experiment.

The signed native helper is a separate metadata marker, NEVER the APFS writer.
It receives only the two newly created fixture directory capabilities, fixed
anchor label and an exact constant test token. No file publication, real chat,
user device, ordinary bridge route or release is exercised. Linux's genuine
SOCK_STREAM/SCM_RIGHTS/Popen control is not signature or Darwin evidence.
"""
from array import array
from contextlib import closing
import ctypes
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest

from evidence.desktop.macos_archive_export_bridge import _anchor_claim, _directories
from ordinary_native_text_owner import NativeArchiveAnchorRefused, NativeWorkspacePin
import test_macos_archive_candidate_e2e as prior
from test_macos_archive_export_handoff import _fixture_diagnostic, _sign_and_pin
from test_macos_archive_pin_owner_candidate import _LOCK_PROBE, _PinOwnerWitness
from test_macos_archive_timeout_wait_v2 import _SENTINEL

_BODY = b"PA-METADATA-ONLY-fixture-v1"


def _one_nonblocking_frame(sock,payload,ancillary=()):
    # A Python timeout-mode socket otherwise polls before the syscall. This
    # witness insists on actual nonblocking mode, one application-level send,
    # no sendall, select, retry, or completion of a short transmission.
    # CPython may restart an interrupted (EINTR) syscall internally.
    if sock.gettimeout()!=0.0:
        raise AssertionError("fixture admission requires a nonblocking socket")
    return sock.sendmsg([payload],ancillary) if ancillary else sock.send(payload)


class _PortableControl:
    """Actual local child/socket, deliberately NO native signing claim."""
    def __init__(self, helper):
        self.helper = helper

    def start(self, fd):
        return subprocess.Popen([str(self.helper)], stdin=fd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, close_fds=True,
                                cwd=self.helper.parent, env={"LC_ALL":"C"})

    def live(self, proc):
        return proc.poll() is None

    def wait(self, proc, ms):
        try:
            code=proc.wait(timeout=ms/1000)
            return (0,code) if code>=0 else (2,-code)
        except subprocess.TimeoutExpired:
            return 1,_SENTINEL


class _HostedSignedControl:
    def __init__(self, helper, native, expected):
        self.helper, self.native, self.expected = helper, native, expected

    def start(self, fd):
        pin=(ctypes.c_uint8*20).from_buffer_copy(self.expected)
        return self.native.pa_archive_timeout_fixture_launch_v2(
            os.fsencode(self.helper),pin,fd) or None

    def live(self, ticket):
        rc=self.native.pa_archive_timeout_fixture_attest_v2(ticket)
        _fixture_diagnostic(self.native)
        return rc==0

    def wait(self, ticket, ms):
        status=ctypes.c_int32(_SENTINEL)
        outcome=self.native.pa_archive_timeout_fixture_wait_v2(ticket,ms,ctypes.byref(status))
        return outcome,status.value


class _MetadataOwner(_PinOwnerWitness):
    """Reuse the separate test-only foreground fence; sole owner of real Pin.

    Neither UI-facing status nor its deadline can see the native ticket, two
    directory descriptors, or socket. The actual child wait is owned by the
    same worker that entered the existing Pin context. The synthetic transfer
    gate shares the shutdown state lock for each single nonblocking send call.
    All metadata, identity and child waits remain outside that lock. Once a
    close wins the gate no later frame may start; a send that wins first may
    already have delivered rights/bytes and is not revoked. This is not an
    atomic filesystem/peer-identity guarantee or a universal kernel-latency
    bound. It does not wire the actual writer or ordinary UI.
    """
    def __init__(self,pin,runtime,*,hold_exit_witness=False,bad_body=False,
                 fail_close_receipt=False,pause_before=None):
        super().__init__(pin,hold_exit_witness=hold_exit_witness)
        if type(runtime) not in (_PortableControl,_HostedSignedControl):
            raise ValueError("fixed synthetic fixture only")
        self._runtime=runtime
        self._bad_body=bad_body
        self._rights_sent=False
        self._claim_sent=False
        self._body_sent=False
        self._transfer_calls={"rights":0,"claim":0,"body":0}
        if pause_before not in (None,"rights","claim","body"):
            raise ValueError("only fixed fixture transfer barriers")
        self._pause_before=pause_before
        self._paused=Event()
        self._resume=Event()
        self._completed_marker=False
        self._initial_wait=None
        self._fail_close_receipt=fail_close_receipt
        self._close_fault_seen=False

    def _transfer(self,parent,label,payload,ancillary=()):
        # A deterministic fixture pause outside any state lock, immediately
        # before admission (after the caller's real metadata/live checks).
        if label==self._pause_before:
            self._paused.set()
            self._resume.wait()
        parent.setblocking(False)
        try:
            with self._lock:
                if self._shutdown_requested or self._phase!="held" or not self._lease_held:
                    self._uncertain=True
                    raise AssertionError("fixture transfer fenced; no send call")
                self._transfer_calls[label]+=1
                # This lock linearizes close versus this nonblocking send call.
                # It never includes a poll, recv, metadata/attest, child wait,
                # or any block/retry to fit a short/failed transmission.
                try:
                    delivered=_one_nonblocking_frame(parent,payload,ancillary)
                except OSError:
                    self._uncertain=True
                    raise
                if delivered!=len(payload):
                    self._uncertain=True
                    raise AssertionError("partial fixture transfer; no retry")
                if label=="rights":
                    self._rights_sent=True
                elif label=="claim":
                    self._claim_sent=True
                else:
                    self._body_sent=True
        finally:
            parent.settimeout(5)

    def ensure_fixture_stopped(self):
        # Test assertion failure at a pause must not itself admit another
        # frame: fence first, then release the private synthetic rendezvous.
        if self._pause_before is not None and not self._resume.is_set():
            self.request_close()
        self._resume.set()
        super().ensure_fixture_stopped()

    def _close_parent(self,parent):
        parent.close()
        # A deterministic fault *after* real socket closure. This does not
        # leave the cooperative fixture blocked on a socket or fake its exit.
        if self._fail_close_receipt:
            self._close_fault_seen=True
            raise OSError("synthetic close receipt failure")

    def _wait_verified(self,handle):
        # Even EOF or a completion marker is not an exit witness.
        self._wait_reached.set()
        self._allow_wait.wait()
        while True:
            try:
                outcome,code=self._runtime.wait(handle,2000)
                if outcome in (0,2):
                    with self._lock:
                        self._code=code
                        self._exited=True
                        if outcome!=0:
                            self._uncertain=True
                    return
            except BaseException:
                pass
            # A pending/busy/invalid wait cannot unwind directory custody.
            with self._lock:
                self._uncertain=True
            Event().wait(.05)

    def _handoff(self,anchor,selected,absolute):
        expected,claim=_anchor_claim(absolute)
        _directories(anchor,selected,expected)
        parent,child=socket.socketpair()
        handle=None
        with parent,child:
            try:
                handle=self._runtime.start(child.fileno())
                child.close()
                if handle is None:
                    return False
                with self._lock:
                    self._phase="held"
                    self._started+=1
                parent.settimeout(5)
                if parent.recv(1)!=b'M' or not self._runtime.live(handle):
                    raise AssertionError("no live admission before rights")
                _directories(anchor,selected,expected)
                rights=array('i',(anchor,selected))
                self._transfer(parent,"rights",b'D',[(socket.SOL_SOCKET,socket.SCM_RIGHTS,rights)])
                self._transfer(parent,"claim",claim)
                if parent.recv(1)!=b'A' or not self._runtime.live(handle):
                    raise AssertionError("no live admission before test token")
                _directories(anchor,selected,expected)
                self._transfer(parent,"body",(b'X'+_BODY[1:]) if self._bad_body else _BODY)
                if parent.recv(1)!=b'B':
                    raise AssertionError("no custody and test-token rendezvous")
                self._initial_wait=self._runtime.wait(handle,20)
                if self._initial_wait!=(1,_SENTINEL):
                    # A terminal return would already have consumed a native
                    # ticket. Preserve that verified outcome, rather than
                    # trying to consume it a second time in finally.
                    if self._initial_wait[0] in (0,2):
                        with self._lock:
                            self._exited=True
                            self._code=self._initial_wait[1]
                    raise AssertionError("child was not pending at held-scope barrier")
                if not self._runtime.live(handle):
                    raise AssertionError("live identity did not survive the pending wait")
                self._reached.set()
                self._fixture_release.wait()
                if not self._fixture_abnormal:
                    parent.sendall(b'R')
                    parent.shutdown(socket.SHUT_WR)
                    self._completed_marker=parent.recv(1)==b'C'
                    if not self._completed_marker:
                        raise AssertionError("no final custody marker")
                return True
            finally:
                # Either local socket close may fail. Such an exception must
                # never unwind the still-held directory lease before an
                # actual termination witness for the exact launched child.
                try:
                    try:
                        self._close_parent(parent)
                    finally:
                        child.close()
                finally:
                    if handle is not None and not self._exited:
                        self._wait_verified(handle)

    def _run(self):
        exited_lease=False
        refused_before_child=False
        try:
            with self._pin.archive_anchor_lease() as (anchor,absolute):
                with self._lock:
                    self._lease_held=True
                    if self._shutdown_requested:
                        refused_before_child=True
                        return
                    self._phase="admitted"
                # The test constructed this fixed child directory. No user
                # picker path, arbitrary leaf, or SQLite FD is opened here.
                selected=os.open("archives",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,
                                 dir_fd=anchor)
                try:
                    refused_before_child=not self._handoff(anchor,selected,absolute)
                finally:
                    os.close(selected)
            exited_lease=True
        except NativeArchiveAnchorRefused:
            refused_before_child=True
        except BaseException:
            with self._lock:
                self._uncertain=True
        finally:
            with self._lock:
                self._lease_held=False
                self._phase="terminal"
                self._result=("unknown" if self._uncertain else
                    "refused-before-child" if refused_before_child and not self._started else
                    "synthetic-exit" if exited_lease and self._exited and self._code==0
                    and self._completed_marker else "unknown")
                self._done.set()


class _MetadataTests:
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.scratch))).resolve()
        self.workspace=self.home/"workspace"
        self.workspace.mkdir(0o700)
        self.archives=self.workspace/"archives"
        self.archives.mkdir(0o700)
        if prior.HOSTED:
            for path in (self.home,self.workspace,self.archives):
                prior._fixture_acl_clear(path)
        self.db=self.workspace/"empty.sqlite"
        self.db.touch(mode=0o600)
        self.sibling=self.home/"unselected"
        self.sibling.mkdir(0o700)
        self.sentinel=self.sibling/"sentinel"
        self.sentinel.write_bytes(b"separate synthetic sentinel")
        self.pin=NativeWorkspacePin(self.db)
        self.addCleanup(self.pin.close)

    def owner(self,**kw):
        witness=_MetadataOwner(self.pin,self.runtime,**kw)
        self.addCleanup(witness.ensure_fixture_stopped)
        return witness

    def prompt(self,callback):
        answer=[]
        thread=Thread(target=lambda:answer.append(callback()))
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive(),"fixture fence blocked on the native child")
        self.assertEqual(len(answer),1)
        return answer[0]

    def compete(self):
        with self.assertRaises(NativeArchiveAnchorRefused):
            with self.pin.archive_anchor_lease():
                self.fail("another owner obtained the held directory")
        return "refused"

    def lock_busy(self):
        witness=subprocess.run([sys.executable,"-IBS","-c",_LOCK_PROBE,str(self.db)],
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,cwd=self.workspace,
                               env={"LC_ALL":"C"},close_fds=True,timeout=5)
        self.assertEqual(witness.returncode,0,"actual SQLite writer lock was lost")

    def unchanged(self):
        self.assertEqual({p.name for p in self.home.iterdir()},{"workspace","unselected"})
        self.assertEqual({p.name for p in self.workspace.iterdir()},{"empty.sqlite","archives"})
        self.assertEqual(list(self.archives.iterdir()),[])
        self.assertEqual(self.db.read_bytes(),b"")
        self.assertEqual(list(self.sibling.iterdir()),[self.sentinel])
        self.assertEqual(self.sentinel.read_bytes(),b"separate synthetic sentinel")

    def test_real_rights_and_token_pending_keeps_pin_until_verified_exit(self):
        owner=self.owner(hold_exit_witness=True)
        with closing(sqlite3.connect(self.db,timeout=0,isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            try:
                self.assertTrue(owner.start())
                self.assertTrue(owner.fixture_at_barrier(10),"no held-scope B marker")
                self.assertEqual(owner._initial_wait,(1,_SENTINEL))
                self.assertTrue(owner._rights_sent and owner._body_sent)
                self.assertEqual(owner.receipt(0),"unknown")
                self.assertEqual(owner.status(),("held",False,True,1,False))
                self.assertEqual(self.prompt(owner.try_current),"busy")
                self.assertEqual(self.prompt(self.compete),"refused")
                self.assertFalse(self.prompt(owner.start))
                self.assertEqual(self.prompt(owner.request_close),"busy-quarantined")
                self.lock_busy()
                owner.fixture_complete()
                self.assertTrue(owner.fixture_waiting_for_verified_exit())
                self.assertTrue(owner._completed_marker)
                self.assertEqual(owner.status(),("held",True,True,1,False))
                self.assertEqual(self.prompt(self.compete),"refused")
                self.lock_busy()
                owner.fixture_release_exit_witness()
                self.assertEqual(owner.receipt(5),"unknown")
                self.assertEqual(owner.status(),("terminal",True,False,1,True))
                self.assertEqual(owner._code,0)
                self.assertFalse(owner.start())
                self.lock_busy()
            finally:
                owner.ensure_fixture_stopped()
                writer.rollback()
        self.assertTrue(self.pin.current())
        self.unchanged()

    def test_move_after_real_token_refuses_at_native_final_check_and_retires_pin(self):
        owner=self.owner()
        self.assertTrue(owner.start())
        self.assertTrue(owner.fixture_at_barrier(10))
        moved=self.home/"moved"
        self.workspace.rename(moved)
        try:
            self.assertEqual(owner.receipt(0),"unknown")
            owner.fixture_complete()
            self.assertEqual(owner.receipt(5),"unknown")
            self.assertEqual(owner.status(),("terminal",False,False,1,True))
            self.assertEqual(owner._code,54)
            self.assertFalse(owner._completed_marker)
        finally:
            owner.ensure_fixture_stopped()
            moved.rename(self.workspace)
        self.assertFalse(self.pin.current())
        self.assertFalse(owner.start())
        self.unchanged()

    def test_close_receipt_fault_cannot_unwind_lease_before_actual_exit(self):
        owner=self.owner(hold_exit_witness=True,fail_close_receipt=True)
        self.assertTrue(owner.start())
        self.assertTrue(owner.fixture_at_barrier(10))
        # The real child receives EOF and exits 53. The deliberately injected
        # OSError after socket close must not skip the native/Popen wait.
        owner.fixture_complete(abnormal=True)
        self.assertTrue(owner.fixture_waiting_for_verified_exit())
        self.assertTrue(owner._close_fault_seen)
        self.assertEqual(owner.status(),("held",False,True,1,False))
        self.assertEqual(owner.receipt(0),"unknown")
        self.assertEqual(self.prompt(self.compete),"refused")
        owner.fixture_release_exit_witness()
        self.assertEqual(owner.receipt(5),"unknown")
        self.assertEqual(owner.status(),("terminal",False,False,1,True))
        self.assertEqual(owner._code,53)
        self.assertTrue(self.pin.current())
        self.unchanged()

    def _close_at_transfer_boundary(self,label,code,prior_calls,sent):
        owner=self.owner(hold_exit_witness=True,pause_before=label)
        self.assertTrue(owner.start())
        self.assertTrue(owner._paused.wait(10),"no real pre-transfer rendezvous")
        self.assertEqual(owner.status(),("held",False,True,1,False))
        self.assertEqual(owner._transfer_calls,prior_calls)
        self.assertEqual((owner._rights_sent,owner._claim_sent,owner._body_sent),sent)
        self.assertEqual(owner.receipt(0),"unknown")
        self.assertEqual(self.prompt(owner.request_close),"busy-quarantined")
        self.assertFalse(self.prompt(owner.start))
        owner._resume.set()
        # Socket EOF is known only for this cooperative marker. Keep custody
        # until an actual Process/Popen exit even when no rights were sent.
        self.assertTrue(owner.fixture_waiting_for_verified_exit())
        self.assertEqual(owner.status(),("held",True,True,1,False))
        self.assertEqual(self.prompt(self.compete),"refused")
        self.assertEqual(owner._transfer_calls,prior_calls)
        self.assertEqual((owner._rights_sent,owner._claim_sent,owner._body_sent),sent)
        owner.fixture_release_exit_witness()
        self.assertEqual(owner.receipt(5),"unknown")
        self.assertEqual(owner.status(),("terminal",True,False,1,True))
        self.assertEqual(owner._code,code,"child did not witness exact EOF boundary")
        self.assertFalse(owner._reached.is_set() or owner._completed_marker)
        self.assertFalse(owner.start())
        self.assertTrue(self.pin.current())
        self.unchanged()

    def test_close_wins_before_rights_no_capabilities_arrive(self):
        self._close_at_transfer_boundary("rights",55,
            {"rights":0,"claim":0,"body":0},(False,False,False))

    def test_close_wins_after_rights_before_claim_no_later_claim_arrives(self):
        self._close_at_transfer_boundary("claim",57,
            {"rights":1,"claim":0,"body":0},(True,False,False))

    def test_close_wins_after_verified_anchor_before_token_no_body_arrives(self):
        self._close_at_transfer_boundary("body",56,
            {"rights":1,"claim":1,"body":0},(True,True,False))

    def test_changed_constant_body_never_reaches_held_scope_marker(self):
        owner=self.owner(bad_body=True)
        self.assertTrue(owner.start())
        self.assertEqual(owner.receipt(10),"unknown")
        self.assertEqual(owner.status(),("terminal",False,False,1,True))
        self.assertTrue(owner._rights_sent and owner._body_sent)
        self.assertEqual(owner._code,52)
        self.assertFalse(owner._reached.is_set())
        self.assertFalse(owner._completed_marker)
        self.assertTrue(self.pin.current())
        self.unchanged()


@unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0,
                     "actual unprivileged Linux portable control, not Apple evidence")
class MetadataPortableControl(_MetadataTests,unittest.TestCase):
    def test_real_socket_backpressure_single_nonblocking_frame_never_retries(self):
        # No child or rights in this independent transport control. Fill a
        # real socket buffer with an inert byte pattern, then prove the same
        # helper used under the state lock fails promptly, with no later
        # token or retry after space becomes available.
        parent,peer=socket.socketpair()
        with parent,peer:
            parent.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,4096)
            parent.setblocking(False)
            total=0
            while total<1024*1024:
                try:
                    sent=parent.send(b'z'*4096)
                    self.assertGreater(sent,0)
                    total+=sent
                except BlockingIOError:
                    break
            else:
                self.fail("fixture did not reach real socket backpressure")
            # Also exhaust any space usable by a short frame.
            while total<1024*1024:
                try:
                    sent=parent.send(b'z')
                    self.assertGreater(sent,0)
                    total+=sent
                except BlockingIOError:
                    break
            else:
                self.fail("fixture could not establish exhausted short-frame space")
            answer=[]
            def attempt():
                try:
                    answer.append(_one_nonblocking_frame(parent,_BODY))
                except BlockingIOError:
                    answer.append("would-block")
            thread=Thread(target=attempt)
            thread.start()
            thread.join(2)
            self.assertFalse(thread.is_alive(),"nonblocking frame waited for receiver")
            self.assertEqual(answer,["would-block"])
            parent.shutdown(socket.SHUT_WR)
            peer.settimeout(5)
            received=bytearray()
            while True:
                chunk=peer.recv(8192)
                if not chunk:
                    break
                received.extend(chunk)
            self.assertEqual(received,b'z'*total)
            self.unchanged()

    @classmethod
    def setUpClass(cls):
        cls.scratch=Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        helper=cls.scratch/"macos_archive_capability_writer"
        subprocess.run(["cc","-std=c11","-D_GNU_SOURCE","-DPA_ARCHIVE_TIMEOUT_METADATA_FIXTURE",
                        "-DPA_ARCHIVE_TIMEOUT_PORTABLE_CONTROL","-Wall","-Wextra","-Werror",
                        str(prior.SOURCE/"macos_archive_timeout_metadata_fixture.c"),"-o",str(helper)],
                       capture_output=True,check=True,timeout=20)
        cls.runtime=_PortableControl(helper)


@unittest.skipUnless(prior.HOSTED,"actual disposable hosted macOS only; no user Mac")
class HostedSignedMetadataControl(_MetadataTests,unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.getuid() or os.getuid()!=os.geteuid():
            raise RuntimeError("non-root runner required")
        cls.scratch=Path(cls.enterClassContext(tempfile.TemporaryDirectory(
            dir=Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)))).resolve()
        prior._fixture_acl_clear(cls.scratch)
        helper=cls.scratch/"macos_archive_capability_writer"
        prior._run("/usr/bin/xcrun","--sdk","macosx","clang","-std=c11","-D_DARWIN_C_SOURCE",
                   "-DPA_ARCHIVE_TIMEOUT_METADATA_FIXTURE","-Wall","-Wextra","-Werror",
                   str(prior.SOURCE/"macos_archive_timeout_metadata_fixture.c"),"-o",str(helper))
        expected=bytes.fromhex(_sign_and_pin(helper))
        native_path=cls.scratch/"macos_archive_timeout_metadata_fixture.dylib"
        subprocess.run(["/usr/bin/xcrun","--sdk","macosx","swiftc","-D","PA_FIXTURE_DIAGNOSTIC",
                        "-D","PA_ARCHIVE_TIMEOUT_FIXTURE","-emit-library",
                        str(prior.SOURCE/"macos_archive_verified_launch.swift"),"-o",str(native_path)],
                       capture_output=True,check=True,timeout=120)
        native=ctypes.CDLL(str(native_path))
        native.pa_archive_timeout_fixture_launch_v2.argtypes=(
            ctypes.c_char_p,ctypes.POINTER(ctypes.c_uint8),ctypes.c_int32)
        native.pa_archive_timeout_fixture_launch_v2.restype=ctypes.c_uint64
        native.pa_archive_timeout_fixture_attest_v2.argtypes=(ctypes.c_uint64,)
        native.pa_archive_timeout_fixture_attest_v2.restype=ctypes.c_int32
        native.pa_archive_timeout_fixture_wait_v2.argtypes=(
            ctypes.c_uint64,ctypes.c_int32,ctypes.POINTER(ctypes.c_int32))
        native.pa_archive_timeout_fixture_wait_v2.restype=ctypes.c_int32
        cls.runtime=_HostedSignedControl(helper,native,expected)

    def test_wrong_signed_pin_never_receives_disposable_rights_or_token(self):
        runtime=self.runtime
        self.runtime=_HostedSignedControl(runtime.helper,runtime.native,
                                          bytes([runtime.expected[0]^1])+runtime.expected[1:])
        owner=self.owner()
        self.assertTrue(owner.start())
        self.assertEqual(owner.receipt(5),"refused-before-child")
        self.assertEqual(owner.status(),("terminal",False,False,0,False))
        self.assertFalse(owner._rights_sent or owner._body_sent or owner._reached.is_set())
        _fixture_diagnostic(runtime.native)
        self.assertTrue(self.pin.current())
        self.unchanged()


if __name__=="__main__":
    unittest.main()
