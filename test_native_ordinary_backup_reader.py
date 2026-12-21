"""Source acceptance controls proved independently of hosted Windows."""
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
import copy
import ctypes as C
from ctypes import wintypes as W
import io
import json
import os
from pathlib import PureWindowsPath
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evidence.desktop import native_ordinary_backup_reader as candidate
from mobile_windows_private_acl import _DIRECTORY, _REPARSE, _Native
from mobile_windows_private_workspace import _held_creation_parent, _held_vendor
import test_native_fresh_owned_runtime as prior_tests
import windows_ordinary_backup as producer


class NativeReaderAdmission(unittest.TestCase):
    def test_only_exact_single_first_push_event(self):
        sha = 'a' * 40
        head = {'id': sha, 'message': candidate._SUBJECT}
        event = {'ref': candidate._REF, 'before': candidate._PARENT, 'after': sha,
                 'created': False, 'deleted': False, 'forced': False,
                 'repository': {'full_name': candidate._REPO, 'private': False},
                 'head_commit': head, 'commits': [dict(head)]}
        self.assertTrue(candidate._matches_event(event, sha))
        for key, value in (('before', 'b' * 40), ('after', 'b' * 40), ('ref', 'refs/heads/main'),
                           ('created', None), ('deleted', True), ('forced', True), ('commits', [head, head]),
                           ('repository', {'full_name': candidate._REPO, 'private': True}),
                           ('head_commit', {'id': sha, 'message': candidate._SUBJECT + ' extra'})):
            with self.subTest(key=key):
                case = copy.deepcopy(event)
                case[key] = value
                self.assertFalse(candidate._matches_event(case, sha))

    def test_admission_refusal_precedes_profile_and_fixture_and_never_prints_values(self):
        out = io.StringIO()
        with (patch.object(candidate, '_admit', side_effect=ValueError('synthetic private failure')),
              patch.object(candidate.prior, '_native_profile') as resolve,
              patch.object(candidate, '_run') as execute, redirect_stdout(out)):
            self.assertEqual(candidate.main(['--commit', 'a' * 40]), 2)
        resolve.assert_not_called()
        execute.assert_not_called()
        self.assertEqual(json.loads(out.getvalue()), {'result': 'blocked', 'stage': 'admission', 'category': 'validation',
                                                     'selected_backup_reader': False, 'installed': False,
                                                     'standard_user': False, 'restart_custody': False,
                                                     'restorable': False, 'phone': False, 'release_ready': False})
        self.assertNotIn('private failure', out.getvalue())

    def test_diagnostic_receipt_never_uses_raw_error_text_attributes_or_unknown_codes(self):
        error = OSError('synthetic unsafe details')
        cases = [((123, 'invalid_native_name'), ('reader_open_selected', 'reader_open_selected')),
                 ((4599, 'filesystem'), ('fake raw stage', 'unexpected')),
                 (('raw winerror', 'filesystem'), ('reader_file_read', 'reader_file_read'))]
        for (raw, public), (phase, expected) in cases:
            error.winerror = raw
            result = candidate.ReaderDiagnostic(phase, candidate._category(error))
            out = io.StringIO()
            with (patch.object(candidate, '_admit'), patch.object(candidate.prior, '_native_profile', return_value=(0, 0)),
                  patch.object(candidate, '_run', side_effect=result), redirect_stdout(out)):
                self.assertEqual(candidate.main(['--commit', 'a' * 40]), 2)
            receipt = json.loads(out.getvalue())
            self.assertEqual((receipt['stage'], receipt['category']), (expected, public))
            self.assertIs(receipt['selected_backup_reader'], False)
            self.assertNotIn('raw', out.getvalue())
            self.assertNotIn('unsafe details', out.getvalue())

    def test_ctypes_native_width_and_image_buffer_acceptance_real_python_interfaces(self):
        # Exercise actual ctypes marshaling/SQLite deserialize with the same
        # declarations and a wide HANDLE. Not a Win32 kernel proof.
        native = candidate.reader._BackupReader.__new__(candidate.reader._BackupReader)
        intptr = 0x123456789 if C.sizeof(W.HANDLE) == 8 else 0x12345678
        with closing(sqlite3.connect(':memory:')) as source:
            source.execute('CREATE TABLE abi_probe (number INTEGER PRIMARY KEY)')
            source.execute('INSERT INTO abi_probe VALUES (23)')
            raw = source.serialize()
        seen = []
        abi = getattr(C, 'WINFUNCTYPE', C.CFUNCTYPE)

        @abi(W.BOOL, W.HANDLE, C.POINTER(candidate.reader._FileInfo))
        def info(handle, target):
            seen.append(handle)
            target.contents.size_low = len(raw)
            return 1

        @abi(W.BOOL, W.HANDLE, C.c_void_p, W.DWORD, C.POINTER(W.DWORD), C.c_void_p)
        def read(handle, pointer, want, got, _overlapped):
            seen.append(handle)
            start = 0 if want == 100 else 100
            C.memmove(pointer, raw[start:start + want], want)
            got.contents.value = want
            return 1

        native._info, native._read = info, read
        result = native.read_image(intptr, lambda: None)
        self.assertIs(type(result), bytearray)
        self.assertEqual(result, raw)
        self.assertEqual(seen, [intptr, intptr, intptr])
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            db.deserialize(result)
            db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            self.assertEqual(db.execute('PRAGMA query_only').fetchone(), (1,))
            self.assertEqual(db.execute('SELECT * FROM abi_probe').fetchone(), (23,))

    def test_exact_windows_root_and_ancestors_match_unmodified_native_traversal(self):
        vendor = PureWindowsPath(r'C:\Users\fixture\AppData\Local\Dottttt')
        allowed = {str(vendor), *(str(p) for p in vendor.parents)}
        opened, closed = [], []
        sid = 'S-1-5-21-1-2-3-1001'

        def open_directory(path, *, read_acl):
            self.assertIn(path, allowed)
            opened.append((path, read_acl))
            return len(opened)

        def fixed_ntfs(drive):
            self.assertEqual(drive, vendor.anchor)
            self.assertEqual(len(drive), 3)
            return True

        def close(handle):
            closed.append(handle)
            return True

        api = SimpleNamespace(fixed_ntfs=fixed_ntfs, user_sid=lambda: sid, open_directory=open_directory,
                              info=lambda h: (_DIRECTORY, 1), final=lambda h: '\\\\?\\' + opened[h - 1][0],
                              identity=lambda h: (99, h), close=close,
                              _security_parts=lambda h, *, max_aces: (sid, 4, [(0, 0x1F01FF, sid)]))
        for parent, hold in ((vendor.parent, _held_creation_parent), (vendor, _held_vendor)):
            with hold(api, parent, checked_close=True, create_right=4) as (owner, volume, recheck):
                self.assertEqual((owner, volume), (sid, 99))
                recheck()
        parents = list(map(str, reversed(vendor.parents)))
        self.assertEqual([p for p, _ in opened], parents + parents + [str(vendor)])
        self.assertEqual([i for i, (_p, acl) in enumerate(opened) if acl], [len(parents) - 1, len(opened) - 1])
        self.assertEqual(len(closed), len(opened))

    def test_no_operator_paths_or_restore_flag(self):
        for flag in ('--profile', '--backup', '--restore', '--skip-profile-preflight'):
            err = io.StringIO()
            with patch.object(candidate, '_admit') as admit, redirect_stderr(err):
                with self.assertRaises(SystemExit):
                    candidate.main(['--commit', 'a' * 40, flag, 'synthetic-private'])
            admit.assert_not_called()
            self.assertNotIn('synthetic-private', err.getvalue())


@unittest.skipUnless(os.name == 'posix', 'stand-in tests do not attest native Windows')
class PortableReader(unittest.TestCase):
    setup = prior_tests.PortableSourceOrdering
    _anchor, sid = setup._anchor, setup.sid
    native_factory, unoccupied, held = setup.native_factory, setup.unoccupied, setup.held
    facts = staticmethod(setup.facts)

    def setUp(self):
        self.setup.setUp(self)
        native = self.native
        native.open_selected = native.open_app
        native.read_image = lambda fd, budget: os.read(fd, 1024 * 1024)
        module = candidate.reader
        for target, attr, value in (
                (module, 'os', SimpleNamespace(name='nt', scandir=os.scandir)),
                (module, '_BackupReader', lambda: native),
                (module, '_local_vendor', lambda: self.profile.vendor),
                (module, '_local_shape', lambda _path: None),
                (module, '_held_creation_parent', self._anchor),
                (module, '_held_vendor', self._anchor),
                (producer, '_local_shape', lambda _path: None),
                (candidate, '_writer_probe', self.writer_probe),
        ):
            self.enterContext(patch.object(target, attr, value))
        self.reader_probes = []
        self.share_probes = []

    def writer_probe(self, native, path, *, blocked):
        # Not a portable imitation of Windows sharing; prove witness
        # positioning at the same call that will require Windows error 32.
        self.assertIs(native, self.native)
        self.assertEqual(set(native.paths.values()), {path, path.parent} if blocked else set())
        if blocked:
            self.reader_probes.append(path)
        self.share_probes.append(blocked)

    def test_exact_producer_and_read_only_real_memory_sqlite(self):
        candidate._run(self.native, self.profile)
        self.assertEqual(self.reader_probes, [self.profile.vendor / candidate._CHOSEN / candidate._APP])
        self.assertEqual(self.share_probes, [False, True, False])

    def test_guessable_valid_name_still_proves_no_profile_resolution_without_confirmation(self):
        real = candidate.reader.inspect_selected_ordinary_backup

        def ignoring_confirmation(leaf, *, confirmed):
            if leaf == candidate._CHOSEN:
                return real(leaf, confirmed=True)
            return real(leaf, confirmed=confirmed)

        with patch.object(candidate.reader, 'inspect_selected_ordinary_backup', ignoring_confirmation):
            with self.assertRaisesRegex(candidate.ReaderEvidenceError, '^confirmation$'):
                candidate._run(self.native, self.profile)
        self.assertFalse(self.reader_probes)

    def test_count_is_measured_and_not_replaced_with_same_shape_wrong_result(self):
        original = candidate.reader._check_image

        def incorrect(image, budget):
            real = original(image, budget)
            return candidate.reader.OrdinaryBackupSummary(real.conversations, real.messages + 1)

        with patch.object(candidate.reader, '_check_image', incorrect):
            with self.assertRaisesRegex(candidate.ReaderEvidenceError, '^summary$'):
                candidate._run(self.native, self.profile)
        self.assertEqual(len(self.reader_probes), 1)

    def test_sql_engine_is_never_given_archived_or_original_database_path(self):
        def unexpected_path(_image, _budget):
            sqlite3.connect(self.profile.vendor / candidate._CHOSEN / candidate._APP)

        with patch.object(candidate.reader, '_check_image', unexpected_path):
            with self.assertRaisesRegex(candidate.ReaderEvidenceError, '^memory_only$'):
                candidate._run(self.native, self.profile)
        self.assertEqual(len(self.reader_probes), 1)

    def test_open_failure_is_classified_before_actual_reader_construction(self):
        error = OSError('synthetic fixture path')
        error.winerror = 5
        with (patch.object(candidate.prior.storage, '_open_new_ordinary_storage', side_effect=error),
              patch.object(candidate, '_exercise') as exercise, self.assertRaises(candidate.ReaderDiagnostic) as cm):
            candidate._run(self.native, self.profile)
        self.assertEqual(cm.exception.args, ('fixture_store_open', 'access_denied'))
        exercise.assert_not_called()

    def test_product_refusal_on_reader_io_retains_bounded_first_evidence_and_never_retries(self):
        error = OSError('synthetic backup data/path')
        error.winerror = 32
        with patch.object(self.native, 'read_image', side_effect=error) as attempted:
            with self.assertRaises(candidate.ReaderDiagnostic) as cm:
                candidate._run(self.native, self.profile)
        self.assertEqual(cm.exception.args, ('reader_file_read', 'sharing_conflict'))
        attempted.assert_called_once()
        self.assertEqual(self.share_probes, [False])
        self.assertEqual(self.reader_probes, [])
        self.assertFalse(self.native.paths)

    def test_sqlite_decoding_failure_does_not_look_like_archive_fixture_failure(self):
        error = sqlite3.OperationalError('synthetic filename-like data')
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR | (5 << 8)
        with patch.object(candidate.reader, '_check_image', side_effect=error) as attempted:
            with self.assertRaises(candidate.ReaderDiagnostic) as cm:
                candidate._run(self.native, self.profile)
        self.assertEqual(cm.exception.args, ('reader_sqlite', 'sqlite_io'))
        attempted.assert_called_once()
        self.assertFalse(self.native.paths)

    def test_native_copy_fixture_refusal_is_not_attributed_to_the_reader(self):
        error = OSError('synthetic backup fixture path')
        error.winerror = 33
        with (patch.object(producer, '_snapshot_main', side_effect=error) as attempted,
              patch.object(candidate, '_exercise') as exercise, self.assertRaises(candidate.ReaderDiagnostic) as cm):
            candidate._run(self.native, self.profile)
        self.assertEqual(cm.exception.args, ('fixture_capture', 'byte_lock_conflict'))
        attempted.assert_called_once()
        exercise.assert_not_called()
        self.assertFalse(self.native.paths)

    def test_native_typed_token_is_closed_but_not_counted_as_a_selected_file(self):
        # Use actual _Native.user_sid() with synthetic token calls and the
        # real observer. Do not ask the host OS for a token or file identity.
        api = self.native
        token_value, pointer = 0xA11C, 0x5010
        real_close = api.close
        token_closes = []

        def open_token(_process, rights, handle):
            self.assertEqual(rights, 8)
            handle._obj.value = token_value
            return True

        def token_info(handle, info, buffer, size, length):
            self.assertEqual((type(handle), handle.value, info), (W.HANDLE, token_value, 1))
            length._obj.value = C.sizeof(C.c_void_p)
            if buffer is None:
                self.assertEqual(size, 0)
                return False
            C.cast(buffer, C.POINTER(C.c_void_p))[0] = pointer
            return True

        def canonical_sid(raw):
            self.assertEqual(raw, pointer)
            return self.sid

        def close(handle):
            if type(handle) is W.HANDLE:
                token_closes.append(handle.value)
                return True
            return real_close(handle)

        @contextmanager
        def anchor(native, path, **opts):
            self.assertEqual(_Native.user_sid(native), self.sid)
            with self._anchor(native, path, **opts) as facts:
                yield facts

        with (patch.object(api, '_process', return_value=17, create=True),
              patch.object(api, '_token', side_effect=open_token, create=True),
              patch.object(api, '_token_info', side_effect=token_info, create=True),
              patch.object(api, '_canonical_sid', side_effect=canonical_sid, create=True),
              patch.object(api, 'close', side_effect=close),
              patch.object(candidate.reader, '_held_creation_parent', anchor),
              patch.object(candidate.reader, '_held_vendor', anchor)):
            candidate._run(api, self.profile)
        self.assertEqual(token_closes, [token_value, token_value])
        self.assertEqual(self.share_probes, [False, True, False])
        self.assertFalse(api.paths)

    def test_observer_refuses_unreviewed_profile_before_native_folder_open(self):
        def wrong_profile(api, vendor, leaf):
            wrong = vendor.parent.parent / 'foreign-profile' / vendor.name / leaf
            api.open_directory(str(wrong), read_acl=True)

        with (patch.object(candidate.reader, '_selected', side_effect=wrong_profile),
              patch.object(self.native, 'open_directory', wraps=self.native.open_directory) as opened,
              self.assertRaisesRegex(candidate.ReaderEvidenceError, '^reader_scope$')):
            candidate._run(self.native, self.profile)
        self.assertTrue(all('foreign-profile' not in args[0] for args, _kw in opened.call_args_list))
        self.assertFalse(self.native.paths)

    def test_selected_reparse_or_different_file_identity_is_never_read(self):
        candidate._fixture(self.profile.vendor)
        exercise = candidate._exercise
        selected = self.profile.vendor / candidate._CHOSEN / candidate._APP
        info, identity = self.native.info, self.native.identity

        def attributes(handle):
            attrs, links = info(handle)
            return ((attrs | _REPARSE) if self.native.paths[handle] == selected else attrs, links)

        def different_identity(handle):
            volume, key = identity(handle)
            return (volume, key + 10000) if self.native.paths[handle] == selected else (volume, key)

        for method, behavior, error in (('info', attributes, candidate.ReaderDiagnostic),
                                         ('identity', different_identity, candidate.ReaderEvidenceError)):
            with (self.subTest(method=method), patch.object(self.native, method, side_effect=behavior),
                  patch.object(self.native, 'read_image', wraps=self.native.read_image) as contents,
                  self.assertRaises(error)):
                exercise(self.native, self.profile)
            contents.assert_not_called()
            self.assertFalse(self.native.paths)
