"""A real, hosted-only source handoff. No user picker, .app export or file reader.

We hold a synthetic ordinary workspace exactly as its foreground launcher does.
An isolated QA child (never the SQLite parent) prepares the fixed archives
subdirectory. A second event then either confirms the exact target or refuses.
Only this test process constructs a candidate hash fixture; shipping is disabled.
"""
import ctypes
import importlib.util
import re
import os
from pathlib import Path
import select
import socket
import stat
import subprocess
import sys
import tempfile
import unittest

import ordinary_history_archive as codec
from ordinary_native_text_owner import NativeArchiveAnchorLost, NativeWorkspacePin
import test_macos_archive_candidate_e2e as prior

HERE = Path(__file__).resolve().parent
LEAF = 'selected-chat.json'
ROWS = (('user', '仅导出这一条合成会话。'), ('assistant', 'Keep the original order.'))
RAW = codec.encode_history('验收样例', ROWS)

# Only loaded inside the single-threaded QA child. No Python definition of
# Apple struct layouts, no FD obtained by opening a chooser-provided pathname.
SHIM = r'''
#include "macos_archive_picker_scope.h"
static struct pa_picker_scope scope;
int prepare(int pin, const char *directory, const char *leaf) {
    return pa_picker_scope_prepare(&scope,pin,directory,leaf);
}
int confirm(const char *directory, const char *leaf) {
    return pa_picker_scope_confirm(&scope,directory,leaf);
}
int current(void) { return pa_picker_scope_check(&scope); }
int anchor(void) { return scope.held.chain[0].fd; }
int selected(void) { return scope.held.selected; }
const char *relative(void) { return scope.relative; }
const char *leafname(void) { return scope.leaf; }
void finish(void) { pa_picker_scope_close(&scope); }
'''


def _broker(scratch, directory, pin, anchor_absolute):
    # Do not run this private test driver on a user's Mac even when invoked
    # on its own. Only the parent constructed the disposable fixture and pin.
    if not prior.HOSTED or os.getuid() == 0 or os.getuid() != os.geteuid():
        raise RuntimeError('hosted disposable fixture required')
    # pass_fds made the inherited anchor survive this broker's exec. Do not
    # let it survive another exec while the signed helper's identity is being
    # established: the bridge alone transfers its reviewed directory rights.
    pin = int(pin)
    os.set_inheritable(pin, False)
    scratch = Path(scratch)
    shim = ctypes.CDLL(str(scratch / 'macos_archive_scope_fixture.dylib'))
    chars, integer = ctypes.c_char_p, ctypes.c_int
    for name, args, result in (('prepare', (integer, chars, chars), integer),
                               ('confirm', (chars, chars), integer), ('current', (), integer),
                               ('anchor', (), integer), ('selected', (), integer),
                               ('relative', (), chars), ('leafname', (), chars), ('finish', (), None)):
        func = getattr(shim, name)
        func.argtypes, func.restype = args, result
    encoded = os.fsencode(directory)
    if shim.prepare(pin, encoded, LEAF.encode()):
        print('REFUSED_PREPARE', flush=True)
        return
    try:
        print('REVIEW', flush=True)
        decision = sys.stdin.buffer.readline(40)
        if decision == b'cancel\n':
            print('CANCELLED')
            return
        if decision not in (b'confirm\n', b'wrong-leaf\n', b'other-build\n', b'moved-anchor\n', b'moved-at-handoff\n',
                            b'owner-consent\n', b'owner-cancel-after-attest\n'):
            raise AssertionError('invalid test event')
        reviewed_leaf = 'different.json' if decision == b'wrong-leaf\n' else LEAF
        if shim.confirm(encoded, reviewed_leaf.encode()) or shim.current():
            print('REFUSED_CONFIRM')
            return
        rel, leaf = shim.relative().decode(), shim.leafname().decode()
        if (rel, leaf) != ('archives', LEAF):
            raise AssertionError('selection no longer equals the reviewed destination')
        other_build = decision == b'other-build\n'
        moved_anchor = decision == b'moved-anchor\n'
        moved_at_handoff = decision == b'moved-at-handoff\n'
        revoke_after_attest = decision == b'owner-cancel-after-attest\n'
        reviewed_intent = revoke_after_attest or decision == b'owner-consent\n'
        if moved_anchor:
            # The already-confirmed directory now stays pinned; no re-open at
            # the historical, independently supplied workspace pathname.
            print('READY_FOR_EXPORT', flush=True)
            if sys.stdin.buffer.readline(40) != b'proceed\n':
                raise AssertionError('missing move event')
        try:
            _export_fixture(scratch, shim.anchor(), shim.selected(), rel, leaf,
                            other_build, anchor_absolute, moved_at_handoff,
                            reviewed_intent=reviewed_intent, revoke_after_attest=revoke_after_attest)
        except codec.ArchiveLocationRefused:
            if not (other_build or moved_anchor or moved_at_handoff or revoke_after_attest):
                raise
            print('NOT_PUBLISHED')
            return
        if other_build or moved_anchor or moved_at_handoff or revoke_after_attest:
            raise AssertionError('changed code, owner intent or workspace path must be refused')
        if shim.current():
            raise RuntimeError('scope changed; not a success receipt')
        print('PUBLISHED')
    finally:
        shim.finish()


def _fixture_diagnostic(native):
    """Only the diagnostic-enabled hosted build exports the two numeric fields.

    Do not echo error objects, selected paths, signing metadata or archive bytes.
    """
    try:
        query = native.pa_archive_fixture_stage_v1
    except (AttributeError, OSError):
        raise AssertionError('missing hosted fixture diagnostic symbol') from None
    query.argtypes = (ctypes.POINTER(ctypes.c_int32), ctypes.POINTER(ctypes.c_int32))
    query.restype = None
    stage, status = ctypes.c_int32(), ctypes.c_int32()
    query(ctypes.byref(stage), ctypes.byref(status))
    print(f'PA_FIXTURE_DIAGNOSTIC stage={stage.value} status={status.value}',
          file=sys.stderr, flush=True)


def _export_fixture(scratch, anchor, selected, relative, leaf, other_build, anchor_absolute,
                    moved_at_handoff, *, reviewed_intent=False, revoke_after_attest=False):
    bridge_file = prior.SOURCE / 'macos_archive_export_bridge.py'
    spec = importlib.util.spec_from_file_location('_qa_archive_export', bridge_file)
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    native = ctypes.CDLL(str(scratch / 'macos_archive_verified_launch_fixture.dylib'))
    helper = scratch / 'macos_archive_capability_writer'
    cdhash = (scratch / 'macos_archive_qa_cdhash').read_text(encoding='ascii')
    if other_build:
        # Still a well-formed 20-byte pin; unlike malformed inputs this must
        # reach and exercise the native code-identity restriction.
        cdhash = ('0' if cdhash[0] != '0' else '1') + cdhash[1:]
    if moved_at_handoff:
        # Pause immediately after the *real* second metadata validation,
        # following the actual signed helper's ready marker. We do not
        # override its result, the native launcher, SCM_RIGHTS or kernel I/O.
        check = bridge._directories
        calls = 0

        def after_validation(*args):
            nonlocal calls
            calls += 1
            check(*args)
            if calls == 2:
                print('READY_FOR_EXPORT', flush=True)
                if sys.stdin.buffer.readline(40) != b'proceed\n':
                    raise AssertionError('missing move event')
        bridge._directories = after_validation
    try:
        if reviewed_intent:
            _reviewed_fixture(bridge, native, helper, cdhash, anchor, selected, leaf,
                              anchor_absolute, revoke_after_attest)
        else:
            bridge._export_from_layout(anchor, selected, relative, leaf, RAW, str(helper), cdhash, native,
                                       anchor_absolute=anchor_absolute)
    finally:
        _fixture_diagnostic(native)
        if moved_at_handoff and calls != 2:
            # If the native helper accepted the changed anchor, the bridge
            # would reach its third validation; a Python-only refusal there
            # must not be mistaken for native rejection of the original path.
            raise AssertionError('no native refusal at the path acknowledgement boundary')


def _reviewed_fixture(bridge, native, helper, cdhash, anchor, selected, leaf, absolute, revoke):
    """Use the real disposable native helper; the source/owner is synthetic.
    This is not a new Mac snapshot or picker implementation. The broker and
    lease remain the same isolated hosted acceptance fixture.
    """
    from evidence.desktop import macos_archive_export_consent_candidate as consent
    from unittest.mock import patch
    owner=object()
    snapshot=consent.ExportSnapshot('a'*32,1,b'v'*32,(1,2),'验收样例',ROWS)
    session=consent.ExportConsentSession(snapshot_reader=lambda:snapshot,current_owner=lambda:owner,
        anchor_fd=anchor,selected_fd=selected,anchor_absolute=absolute)
    review=session.prepare(leaf,explicit=True)
    if review is None or review.byte_count!=len(RAW) or review.messages!=ROWS:
        raise AssertionError("owner review must be exact before the fixture launch")
    permit=session.confirm(review,confirmed=True)
    if permit is None:
        raise AssertionError("owner review was not confirmed")
    api=native
    gate_results=[]
    actual=consent.bridge._export_from_layout
    def observe_bridge(*args,**kwargs):
        gate=kwargs.get('_before_body')
        if gate is None:raise AssertionError("missing exact consent body gate")
        def observe_gate():
            result=gate()
            gate_results.append(result)
            return result
        kwargs['_before_body']=observe_gate
        fds=(anchor, selected)
        before=tuple(os.fstat(fd).st_nlink for fd in fds)
        returned=False
        try:
            result=actual(*args,**kwargs)
            returned=True
            return result
        finally:
            # Hosted-only fixed categories. Distinguish accepted body, native
            # bridge return and a change in directory entry count without
            # emitting names, inode numbers, raw counts or archive bytes.
            delta=tuple(os.fstat(fd).st_nlink-old for fd,old in zip(fds,before))
            bucket=lambda n: n if n in (0,1) else 2
            print('PA_CONSENT_FIXTURE body=%d bridge=%d anchor=%d selected=%d' % (
                gate_results==[True], returned, bucket(delta[0]), bucket(delta[1])),
                file=sys.stderr,flush=True)
    if revoke:
        # The real signed child must reach BOTH live identity checks. Cancel
        # the consent at the exact successful second native attestation,
        # before _before_body; no mocked attestation result or subprocess.
        start, attest, finish=bridge._native_api(native)
        count=0
        cancelled=False
        class NativeView: pass
        api=NativeView()
        def observe(handle):
            nonlocal count,cancelled
            rc=attest(handle)
            count+=1
            if count==2 and rc==0:
                session.cancel()
                cancelled=True
            return rc
        api.pa_archive_launch_v1=start
        api.pa_archive_attest_v1=observe
        api.pa_archive_finish_v1=finish
    try:
        with patch.object(consent.bridge,'_export_from_layout',observe_bridge):
            session._handoff_reviewed_fixture(permit,helper_path=str(helper),cdhash_hex=cdhash,native=api)
    finally:
        if gate_results!=[not revoke] or revoke and (count!=2 or not cancelled):
            raise AssertionError("fixture did not exercise the intended exact owner gate after the native attestations")


def _sign_and_pin(executable):
    """Read only the independently built, disposable per-architecture image."""
    arch = os.uname().machine
    # The host/clang default must actually be the selected architecture. Avoid
    # interpreting a universal or differently targeted image's hash as ours.
    actual = prior._run('/usr/bin/lipo', '-archs', str(executable)).decode('ascii').strip()
    if actual != arch or arch != 'arm64':
        raise AssertionError('expected a single native arm64 test executable')
    prior._run('/usr/bin/codesign', '--force', '--sign', '-', '--timestamp=none', str(executable))
    prior._run('/usr/bin/codesign', '--verify', '--strict', str(executable))
    executable.chmod(0o555)
    details = subprocess.run(['/usr/bin/codesign', '-d', '--verbose=4', '--arch', arch, str(executable)],
                             check=True, capture_output=True, timeout=12)
    found = re.findall(rb'^CDHash=([0-9a-fA-F]{40})$', details.stderr, re.MULTILINE)
    if len(found) != 1:
        raise AssertionError('could not identify the verified synthetic helper architecture')
    return found[0].decode('ascii').lower()


def _identity_probe_sources(second):
    next_name = str(second)
    if not all(32 <= ord(c) < 127 and ord(c) not in (34, 92) for c in next_name):
        raise AssertionError('fixture path is not suitable for C literal')
    # The next executable is compiled/sign-pinned before launch and both
    # scripts are emitted only under the newly owned synthetic directory.
    code_a = ('#include <unistd.h>\n'
              'int main(void) { char event; char name[] = "macos_archive_next_witness";'
              'char *args[] = {name,0};'
              'if (write(0,"L",1)!=1 || read(0,&event,1)!=1 || event!=88) return 40;'
              'execv("' + next_name + '", args); return 41;}\n')
    code_b = ('#include <unistd.h>\n'
              'int main(void) {char c; if(write(0,"R",1)!=1) return 42;'
              'return read(0,&c,1)==0 ? 0 : 43;}\n')
    return code_a, code_b


@unittest.skipUnless(prior.HOSTED, 'requires actual disposable hosted macOS; no user Mac')
class HostedCodeIdentityControl(unittest.TestCase):
    """No workspace, directory capabilities, plaintext or file publication.

    A normal exec between two review-built, independently signed test images
    distinguishes the *current process* check from a pathname check or cached
    signature. The two one-byte replies are just QA rendezvous events; they
    cannot serialize or release any application data.
    """
    @classmethod
    def setUpClass(cls):
        if os.getuid() == 0 or os.getuid() != os.geteuid():
            raise RuntimeError('non-root runner required')
        parent = Path(os.environ['RUNNER_TEMP']).resolve(strict=True)
        cls.scratch = Path(cls.enterClassContext(tempfile.TemporaryDirectory(
            dir=parent, prefix='pa-code-identity-')))
        prior._fixture_acl_clear(cls.scratch)
        if stat.S_IMODE(cls.scratch.stat().st_mode) != 0o700:
            raise RuntimeError('private fixture directory required')
        cls.first = cls.scratch / 'macos_archive_capability_writer'
        cls.second = cls.scratch / 'macos_archive_next_witness'
        code_a, code_b = _identity_probe_sources(cls.second)
        pins = []
        for exe, source in ((cls.second, code_b), (cls.first, code_a)):
            path = exe.with_suffix('.c')
            path.write_text(source, encoding='ascii')
            prior._run('/usr/bin/xcrun', '--sdk', 'macosx', 'clang', '-std=c11',
                       '-Wall', '-Wextra', '-Werror', str(path), '-o', str(exe))
            pins.append(bytes.fromhex(_sign_and_pin(exe)))
        cls.pin_b, cls.pin_a = pins
        if cls.pin_a == cls.pin_b:
            raise AssertionError('the two native signed code identities must differ')
        native = cls.scratch / 'macos_archive_verified_launch_fixture.dylib'
        subprocess.run(['/usr/bin/xcrun', '--sdk', 'macosx', 'swiftc', '-D', 'PA_FIXTURE_DIAGNOSTIC', '-emit-library',
                        str(prior.SOURCE / 'macos_archive_verified_launch.swift'), '-o', str(native)],
                       check=True, capture_output=True, timeout=120)
        cls.native = ctypes.CDLL(str(native))
        cls.native.pa_archive_launch_v1.argtypes = (ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint8),
                                                    ctypes.c_int32)
        cls.native.pa_archive_launch_v1.restype = ctypes.c_void_p
        cls.native.pa_archive_attest_v1.argtypes = (ctypes.c_void_p,)
        cls.native.pa_archive_attest_v1.restype = ctypes.c_int32
        cls.native.pa_archive_finish_v1.argtypes = (ctypes.c_void_p, ctypes.c_int32)
        cls.native.pa_archive_finish_v1.restype = ctypes.c_int32

    def start(self, socket_fd, expected):
        pin = (ctypes.c_uint8 * 20).from_buffer_copy(expected)
        handle = self.native.pa_archive_launch_v1(os.fsencode(self.first), pin, socket_fd)
        _fixture_diagnostic(self.native)
        return handle

    def attest(self, handle):
        result = self.native.pa_archive_attest_v1(handle)
        _fixture_diagnostic(self.native)
        return result

    def test_timeout_experiment_requires_its_separate_fixture_build_flag(self):
        for suffix in ('launch', 'attest', 'wait'):
            with self.assertRaises(AttributeError):
                getattr(self.native, f'pa_archive_timeout_fixture_{suffix}_v2')

    def test_other_genuine_signed_image_is_not_accepted_as_static_pin(self):
        # This is a second real valid signature, not malformed hex; the first
        # executable cannot match it. No workspace is created in this class.
        parent, child = socket.socketpair()
        handle = None
        with parent, child:
            try:
                handle = self.start(child.fileno(), self.pin_b)
                child.close()
                self.assertFalse(handle, 'the distinct signed image passed static preflight')
            finally:
                parent.close()
                if handle:
                    self.native.pa_archive_finish_v1(handle, 5000)

    def test_current_running_identity_is_not_cached_across_fixture_exec(self):
        parent, child = socket.socketpair()
        handle = None
        rc = None
        with parent, child:
            try:
                handle = self.start(child.fileno(), self.pin_a)
                child.close()
                self.assertTrue(handle, 'valid signed image did not start')
                parent.settimeout(5)
                self.assertEqual(parent.recv(1), b'L', 'did not observe the positive image alive')
                self.assertEqual(self.attest(handle), 0,
                                 'live identity rejected the correct signed running image')
                parent.sendall(b'X')  # fixture-only event; never SCM_RIGHTS
                self.assertEqual(parent.recv(1), b'R', 'did not observe the second image after exec')
                self.assertNotEqual(self.attest(handle), 0,
                                    'live identity accepted a changed running image')
                parent.shutdown(socket.SHUT_WR)
            finally:
                parent.close()
                if handle:
                    rc = self.native.pa_archive_finish_v1(handle, 5000)
        self.assertEqual(rc, 0, 'the second synthetic witness failed to complete')



@unittest.skipUnless(prior.HOSTED, 'requires actual disposable hosted macOS; no user Mac')
class HostedArchiveExportHandoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.getuid() == 0 or os.getuid() != os.geteuid():
            raise RuntimeError('non-root runner required')
        temp = Path(os.environ['RUNNER_TEMP'])
        if not temp.is_absolute():
            raise RuntimeError('isolated temporary parent required')
        cls.scratch = Path(cls.enterClassContext(tempfile.TemporaryDirectory(
            dir=temp.resolve(strict=True), prefix='pa-mac-handoff-')))
        prior._fixture_acl_clear(cls.scratch)
        if stat.S_IMODE(cls.scratch.stat().st_mode) != 0o700:
            raise RuntimeError('private fixture directory required')
        src = cls.scratch / 'macos_archive_scope_fixture.c'
        src.write_text(SHIM, encoding='utf-8')
        compile_ = ('/usr/bin/xcrun', '--sdk', 'macosx', 'clang', '-std=c11',
                    '-D_DARWIN_C_SOURCE', '-Wall', '-Wextra', '-Werror')
        prior._run(*compile_, '-I', str(prior.SOURCE), '-dynamiclib', str(src),
                   '-o', str(cls.scratch / 'macos_archive_scope_fixture.dylib'))
        # The hash must cover an actual locally compiled Mach-O, never a
        # shell script that prints success, mock subprocess or fake .app.
        helper = cls.scratch / 'macos_archive_capability_writer'
        prior._run(*compile_, str(prior.SOURCE / 'macos_archive_capability_writer.c'), '-o', str(helper))
        (cls.scratch / 'macos_archive_qa_cdhash').write_text(_sign_and_pin(helper), encoding='ascii')
        from evidence.desktop.macos_archive_c_dependency_gate import audit_compiled_c_helper
        seal = audit_compiled_c_helper(helper)
        print("hosted C archive capability writer exact system direct load table sha256=" + seal, flush=True)
        subprocess.run(['/usr/bin/xcrun', '--sdk', 'macosx', 'swiftc', '-D', 'PA_FIXTURE_DIAGNOSTIC', '-emit-library',
                        str(prior.SOURCE / 'macos_archive_verified_launch.swift'), '-o',
                        str(cls.scratch / 'macos_archive_verified_launch_fixture.dylib')], check=True,
                       capture_output=True, timeout=120)

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.scratch)))
        prior._fixture_acl_clear(self.home)
        self.dst = self.home / 'archives'
        self.dst.mkdir(mode=0o700)
        prior._fixture_acl_clear(self.dst)
        db = self.home / 'fixture.sqlite'
        db.touch(mode=0o600)
        self.pin = NativeWorkspacePin(db)
        self.addCleanup(self.pin.close)
        self.assertTrue(self.pin.current())

    def broker(self, action, expected, *, dest=None, before=None, after=None,
               prepare=True, expect_lease_loss=False):
        verified, lost = False, False
        try:
            with self.pin.archive_anchor_lease() as (anchor, absolute):
                self._broker_with_lease(anchor, absolute, action, expected,
                                        dest=dest, before=before, after=after, prepare=prepare)
                verified = True
        except NativeArchiveAnchorLost as exc:
            if not verified:
                # Exit proof may fail, but cannot hide an unverified child.
                raise AssertionError('no verified child receipt before anchor lease loss') from exc
            lost = True
        self.assertEqual(lost, expect_lease_loss)

    def _broker_with_lease(self, anchor, absolute, action, expected, *, dest, before, after, prepare):
        code = ('import sys;sys.path.insert(0,sys.argv[1]);'
                'from test_macos_archive_export_handoff import _broker;_broker(*sys.argv[2:])')
        env = {k:os.environ[k] for k in ('RUNNER_ENVIRONMENT','GITHUB_ACTIONS','RUNNER_OS','RUNNER_TEMP')}
        env['HOME'] = str(self.home)
        with subprocess.Popen([sys.executable, '-IB', '-c', code, str(HERE),
                               str(self.scratch), str(dest or self.dst), str(anchor), absolute],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              cwd=self.scratch, env=env, pass_fds=(anchor,)) as child:
            try:
                first = b''
                if prepare:
                    self.assertTrue(select.select([child.stdout], [], [], 20)[0], 'no review event')
                    first = child.stdout.readline()
                if first == b'REVIEW\n' and before:
                    before()
                expected_events = b'REVIEW\n' if prepare else b''
                if after is not None:
                    self.assertEqual(first, b'REVIEW\n')
                    child.stdin.write(action)
                    child.stdin.flush()
                    self.assertTrue(select.select([child.stdout], [], [], 20)[0], 'no confirmed event')
                    ready = child.stdout.readline()
                    self.assertEqual(ready, b'READY_FOR_EXPORT\n')
                    first += ready
                    expected_events += ready
                    after()
                    action = b'proceed\n'
                out, err = child.communicate(action, timeout=25)
                # Report only the diagnostic build's numeric receipt, including
                # expected refusal cases whose child stderr was never exposed.
                for record in re.findall(
                        rb'^PA_FIXTURE_DIAGNOSTIC stage=[0-9]{1,2} status=-?[0-9]{1,10}$',
                        err, re.MULTILINE):
                    print(record.decode('ascii'), file=sys.stderr, flush=True)
                for record in re.findall(
                        rb'^PA_CONSENT_FIXTURE body=[01] bridge=[01] anchor=[0-2] selected=[0-2]$',
                        err, re.MULTILINE):
                    print(record.decode('ascii'), file=sys.stderr, flush=True)
                self.assertEqual(child.returncode, 0, 'hosted child failed: see numeric diagnostic receipt')
                self.assertEqual(first + out, expected_events + expected + b'\n')
            finally:
                if child.poll() is None:
                    child.kill()
                    child.communicate(timeout=5)

    def test_review_then_export_only_exact_canonical_new_file(self):
        self.broker(b'confirm\n', b'PUBLISHED')
        out = self.dst / LEAF
        self.assertEqual(tuple(self.dst.iterdir()), (out,))
        # Test-owned fixture output, not a general archive import.
        self.assertEqual(out.read_bytes(), RAW)
        self.assertEqual(codec.decode_history(RAW), ('验收样例', ROWS))
        s = out.lstat()
        self.assertEqual((stat.S_IFMT(s.st_mode),stat.S_IMODE(s.st_mode),s.st_uid,s.st_nlink),
                         (stat.S_IFREG,0o600,os.getuid(),1))
        self.assertTrue(self.pin.current())

    def test_exact_owner_review_intent_then_real_native_candidate_publication(self):
        self.broker(b'owner-consent\n', b'PUBLISHED')
        out=self.dst/LEAF
        self.assertEqual(tuple(self.dst.iterdir()),(out,))
        info=out.lstat()
        self.assertEqual((stat.S_IFMT(info.st_mode),stat.S_IMODE(info.st_mode),info.st_nlink,info.st_uid),
                         (stat.S_IFREG,0o600,1,os.getuid()))
        self.assertEqual(out.read_bytes(),RAW)
        self.assertTrue(self.pin.current())

    def test_cancel_after_both_real_attestations_never_publishes(self):
        self.broker(b'owner-cancel-after-attest\n', b'NOT_PUBLISHED')
        self.assertEqual(list(self.dst.iterdir()),[])
        self.assertTrue(self.pin.current())

    def test_confirmed_selection_still_needs_the_reviewed_helper_build(self):
        self.broker(b'other-build\n', b'NOT_PUBLISHED')
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertTrue(self.pin.current())

    def test_cancel_or_change_reviewed_leaf_creates_nothing(self):
        for event, receipt in ((b'cancel\n',b'CANCELLED'),(b'wrong-leaf\n',b'REFUSED_CONFIRM')):
            with self.subTest(event=event):
                self.broker(event, receipt)
                self.assertEqual(list(self.dst.iterdir()), [])

    def test_moved_workspace_between_review_and_helper_does_not_export(self):
        self._move_workspace_at(b'moved-anchor\n')

    def test_native_helper_refuses_moved_anchor_even_after_python_validation(self):
        self._move_workspace_at(b'moved-at-handoff\n')

    def _move_workspace_at(self, event):
        old = self.home
        moved = old.with_name(old.name + '-moved')
        folder_id = self.dst.stat().st_ino
        anchor_id = old.stat().st_ino

        def move():
            old.rename(moved)
            self.assertFalse(old.exists())
            # The original private selected directory is still live at the
            # changed anchor. The kernel-held identities alone have not changed.
            self.assertEqual((moved / 'archives').stat().st_ino, folder_id)
            self.assertEqual(anchor_id, moved.stat().st_ino)

        try:
            self.broker(event, b'NOT_PUBLISHED', after=move, expect_lease_loss=True)
            self.assertEqual(list((moved / 'archives').iterdir()), [])
            self.assertFalse(old.exists())
        finally:
            if moved.exists():
                moved.rename(old)
        self.assertFalse(self.pin.current(), 'a lost workspace lease must stay retired')

    def test_replaced_selection_requires_fresh_review(self):
        previous = self.home / 'previous'
        def change():
            self.dst.rename(previous)
            self.dst.mkdir(0o700)
            prior._fixture_acl_clear(self.dst)
        self.broker(b'confirm\n', b'REFUSED_CONFIRM', before=change)
        self.assertEqual(list(previous.iterdir()), [])
        self.assertEqual(list(self.dst.iterdir()), [])

    def test_unselected_sibling_never_reaches_review(self):
        sibling = self.home / 'not-archives'
        sibling.mkdir(0o700)
        prior._fixture_acl_clear(sibling)
        self.broker(b'', b'REFUSED_PREPARE', dest=sibling, prepare=False)
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertEqual(list(sibling.iterdir()), [])
