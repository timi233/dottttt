"""Real Tk, private read-only originals, synthetic loopback only; no models or network."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from native_attachment_review import isolated


@unittest.skipUnless(sys.platform == 'linux' and os.getenv('DISPLAY')
                     and os.getenv('DOT_TEST_REVIEW_PARENT_NETNS_FD'),
                     'requires private Linux X11 and a distinct loopback-only network')
class OrdinaryNativeProcessRehearsal(unittest.TestCase):
    def check(self, mode):
        fd = int(os.environ['DOT_TEST_REVIEW_PARENT_NETNS_FD'])
        self.assertTrue(isolated(fd))
        script = Path(__file__).with_name('ordinary_native_process_rehearsal.py')
        with tempfile.TemporaryDirectory(prefix='native-process-witness-') as temp:
            r = subprocess.run([sys.executable, '-B', str(script), mode, temp], check=False,
                               pass_fds=(fd,), capture_output=True, timeout=240 if mode == 'eighteen' else 150,
                               env={**os.environ, 'PYTHONPATH': str(script.resolve().parents[2])})
            self.assertEqual(r.returncode, 0, (r.stdout + r.stderr).decode(errors='replace')[-4000:])
            folder = Path(temp)
            result = json.loads((folder / 'parent-final.json').read_text())
            plan = json.loads((folder / 'parent-plan.json').read_text())
            self.assertEqual(plan['scope'], 'public synthetic ART tickets only')
            self.assertEqual(plan['model_calls'], result['model_calls'])
            self.assertEqual(result['model_calls'], 0)
            count = 1 if mode == 'fatal' else 8 if mode == 'eight' else 18
            self.assertEqual(len(result['cases']), count)
            self.assertEqual(len(plan['cases']), count)
            self.assertEqual(len({row['request_sha256'] for row in plan['cases']}), count)
            self.assertEqual([c['case'] for c in plan['cases']],
                             [9] if mode == 'fatal' else list(range(1, count+1)))
            launches, processed = [], []
            for case, frozen in zip(result['cases'], plan['cases']):
                self.assertEqual({k: case[k] for k in frozen}, frozen)
                n = case['case']
                if case['status'] == 'not_attempted_after_stop':
                    self.assertIsNone(case['settings'])
                    self.assertIsNone(case['run'])
                    self.assertIsNone(case['restart'])
                    self.assertFalse(case['sent'])
                    self.assertFalse(case['complete'])
                    self.assertEqual((case['calls'], case['requests']), (0, 0))
                    self.assertFalse((folder / f'new-case-{n}').exists())
                    self.assertFalse((folder / f'case-{n}-receipt.json').exists())
                    continue
                processed.append(n)
                self.assertEqual(json.loads((folder / f'case-{n}-receipt.json').read_text()), case)
                self.assertTrue(case['peer_closed'])
                self.assertEqual(case['calls'], case['requests'])
                self.assertEqual(case['calls'], 0 if case['status'] == 'aborted_before_consent' else 1)
                self.assertEqual(case['sent'], case['calls'] == 1)
                self.assertEqual(case['complete'], case['status'] == 'observed')
                for field in ('settings', 'run', 'restart'):
                    if row := case[field]:
                        self.assertTrue(row['group_gone'])
                        self.assertFalse(row['timeout'])
                        launches.append(row['pid'])
            self.assertEqual(len(set(launches)), len(launches))
            self.assertEqual(sorted(p.name for p in folder.glob('new-case-*')),
                             sorted(f'new-case-{n}' for n in processed))
            return result

    def test_eight_independent_ordinary_desktops_and_true_restarts_send_once_each(self):
        result = self.check('eight')
        self.assertEqual([c['status'] for c in result['cases']], ['observed']*8)
        self.assertEqual((result['synthetic_posts'], result['visible_receipts']), (8, 8))

    def test_fatal_gui_after_post_reaped_with_its_descendant_and_no_new_request(self):
        case, = self.check('fatal')['cases']
        self.assertEqual(case['attempt'], 'attempted')
        self.assertEqual(case['status'], 'aborted_after_post')
        self.assertIsNone(case['restart'])

    def test_eighteen_fresh_cases_have_exactly_one_consent_post_and_visible_receipt_each(self):
        result = self.check('eighteen')
        self.assertEqual([c['status'] for c in result['cases']], ['observed']*18)
        self.assertEqual((result['synthetic_posts'], result['visible_receipts']), (18, 18))
        self.assertTrue(all(c['attempt'] == 'received' and c['restart'] for c in result['cases']))

    def check_stop(self, mode, expected, posts):
        result = self.check(mode)
        self.assertEqual([c['status'] for c in result['cases']],
                         ['observed']*5 + [expected] + ['not_attempted_after_stop']*12)
        self.assertEqual((result['synthetic_posts'], result['visible_receipts']), (posts, 5))
        self.assertEqual(sum(c['sent'] is False for c in result['cases']), 18-posts)
        self.assertIsNone(result['cases'][5]['restart'])
        return result['cases'][5]

    def test_sixth_fatal_before_consent_preserves_thirteen_unsent_in_denominator(self):
        case = self.check_stop('stop-before-consent', 'aborted_before_consent', 5)
        self.assertIsNone(case['attempt'])

    def test_sixth_fatal_after_post_preserves_attempt_and_twelve_unsent_without_retry(self):
        case = self.check_stop('stop-after-post', 'aborted_after_post', 6)
        self.assertEqual(case['attempt'], 'attempted')


if __name__ == '__main__':
    unittest.main()
