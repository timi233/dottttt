"""Source acceptance controls proved independently of hosted Windows."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
import os
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evidence.desktop import native_ordinary_backup_reader as candidate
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
        self.assertEqual(json.loads(out.getvalue()), {'result': 'blocked', 'stage': 'unexpected',
                                                     'selected_backup_reader': False, 'installed': False,
                                                     'standard_user': False, 'restart_custody': False,
                                                     'restorable': False, 'phone': False, 'release_ready': False})
        self.assertNotIn('private failure', out.getvalue())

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
