"""Independent one-shot admission and genuinely distinct fixture/reader outcomes."""
from contextlib import redirect_stdout
import json
import os
import sqlite3
from threading import Thread
import unittest
from unittest.mock import patch

from evidence.desktop import native_ordinary_backup_reader_witness as witness
from test_native_ordinary_backup_reader import PortableReader as _PortableControls
import windows_ordinary_backup as producer


class NewAdmission(unittest.TestCase):
    def test_new_exact_context_admits_no_archived_parent_subject_or_workflow(self):
        sha = 'a' * 40
        head = {'id': sha, 'message': witness._SUBJECT}
        event = {'ref': witness.evidence._REF, 'before': witness._PARENT, 'after': sha,
                 'created': False, 'deleted': False, 'forced': False,
                 'repository': {'full_name': witness.evidence._REPO, 'private': False},
                 'head_commit': head, 'commits': [dict(head)]}
        self.assertTrue(witness._match_event(event, sha))
        self.assertFalse(witness.evidence._matches_event(event, sha))
        self.assertFalse(witness._match_event(dict(event, before=witness.evidence._PARENT), sha))
        self.assertFalse(witness._match_event(dict(event, head_commit={'id': sha, 'message': witness.evidence._SUBJECT}), sha))
        self.assertNotEqual(witness._WORKFLOW, witness.evidence._WORKFLOW)
        self.assertNotEqual(witness._JOB, witness.evidence._JOB)
        with patch.object(witness.evidence, '_admit') as admit:
            witness._admit(sha)
        admit.assert_called_once_with(sha, parent=witness._PARENT, subject=witness._SUBJECT,
                                      job=witness._JOB, workflow=witness._WORKFLOW, delta=witness._DELTA)

    def test_admission_refusal_reports_neither_fixture_nor_reader(self):
        from io import StringIO
        out = StringIO()
        with (patch.object(witness, '_admit', side_effect=PermissionError('synthetic do not log')),
              patch.object(witness.evidence.prior, '_native_profile') as profile, redirect_stdout(out)):
            self.assertEqual(witness.main(['--commit', 'b' * 40]), 2)
        profile.assert_not_called()
        row = json.loads(out.getvalue())
        self.assertEqual((row['stage'], row['category']), ('admission', 'filesystem'))
        self.assertIs(row['producer_fixture_prepared'], False)
        self.assertIs(row['selected_backup_reader'], False)
        self.assertNotIn('do not log', out.getvalue())


@unittest.skipUnless(os.name == 'posix', 'Portable tests do not attest Windows')
class DistinctResults(unittest.TestCase):
    setup = _PortableControls.setup
    _anchor, sid = _PortableControls._anchor, _PortableControls.sid
    native_factory, unoccupied, held = _PortableControls.native_factory, _PortableControls.unoccupied, _PortableControls.held
    facts = staticmethod(_PortableControls.facts)
    writer_probe = _PortableControls.writer_probe

    def setUp(self):
        from io import StringIO
        _PortableControls.setUp(self)
        self.out = StringIO()
        self.enterContext(redirect_stdout(self.out))
        self.enterContext(patch.object(witness, '_admit'))
        self.enterContext(patch.object(witness.evidence.prior, '_native_profile', return_value=(self.native, self.profile)))
        self.enterContext(patch.object(Thread, 'start', side_effect=AssertionError('synthetic fixture may not start worker')))

    def rows(self):
        return [json.loads(line) for line in self.out.getvalue().splitlines()]

    def test_real_production_closure_precedes_reader_and_success_is_separate(self):
        exercise = witness.evidence._exercise
        captured = []

        def observe(native, profile):
            self.assertFalse(self.native.paths)  # The portable stand-in has released producer handles.
            self.assertEqual(self.rows(), [{'phase': 'fixture_ready', 'producer_fixture_prepared': True,
                                            'selected_backup_reader': False}])
            self.assertEqual([p.name for p in (profile.vendor / witness.evidence._CHOSEN).iterdir()],
                             [witness.evidence._APP])
            captured.append(True)
            return exercise(native, profile)

        with patch.object(witness.evidence, '_exercise', side_effect=observe):
            self.assertEqual(witness.main(['--commit', 'a' * 40]), 0)
        self.assertEqual(captured, [True])
        self.assertEqual(self.share_probes, [False, True, False])
        self.assertEqual(len(self.rows()), 2)
        self.assertIs(self.rows()[-1]['producer_fixture_prepared'], True)
        self.assertIs(self.rows()[-1]['selected_backup_reader'], True)
        self.assertIs(self.rows()[-1]['installed'], False)
        self.assertNotIn('Synthetic', self.out.getvalue())

    def test_failed_fixture_never_starts_reader_and_emits_no_milestone(self):
        error = OSError('synthetic withheld message')
        error.winerror = 33
        with (patch.object(producer, '_snapshot_main', side_effect=error) as fixture,
              patch.object(witness.evidence, '_exercise') as reader):
            self.assertEqual(witness.main(['--commit', 'a' * 40]), 2)
        reader.assert_not_called()
        fixture.assert_called_once()
        self.assertEqual(len(self.rows()), 1)
        final = self.rows()[0]
        self.assertEqual((final['stage'], final['category']), ('fixture_capture', 'byte_lock_conflict'))
        self.assertIs(final['producer_fixture_prepared'], False)
        self.assertIs(final['selected_backup_reader'], False)
        self.assertFalse(self.native.paths)

    def test_prepared_fixture_does_not_mask_reader_refusal_or_retry(self):
        error = sqlite3.OperationalError('synthetic do not emit sqlite message')
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR
        with patch.object(witness.evidence.reader, '_check_image', side_effect=error) as reader:
            self.assertEqual(witness.main(['--commit', 'a' * 40]), 2)
        reader.assert_called_once()
        self.assertEqual(len(self.rows()), 2)
        milestone, final = self.rows()
        self.assertEqual(milestone, {'phase': 'fixture_ready', 'producer_fixture_prepared': True,
                                     'selected_backup_reader': False})
        self.assertEqual((final['stage'], final['category']), ('reader_sqlite', 'sqlite_io'))
        self.assertIs(final['producer_fixture_prepared'], True)
        self.assertIs(final['selected_backup_reader'], False)
        self.assertNotIn('do not emit', self.out.getvalue())
        self.assertEqual(self.share_probes, [False, True])
        self.assertFalse(self.native.paths)
