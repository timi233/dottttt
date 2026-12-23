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
                               pass_fds=(fd,), capture_output=True, timeout=150)
            self.assertEqual(r.returncode, 0, (r.stdout + r.stderr).decode(errors='replace')[-4000:])
            result = json.loads((Path(temp) / 'parent-final.json').read_text())
            self.assertEqual(result['model_calls'], 0)
            self.assertEqual(len(result['cases']), 1 if mode == 'fatal' else 8)
            launches = []
            for case in result['cases']:
                self.assertEqual(case['calls'], 1)
                self.assertTrue(case['peer_closed'])
                for field in ('settings', 'run', 'restart'):
                    if row := case[field]:
                        self.assertTrue(row['group_gone'])
                        launches.append(row['pid'])
            self.assertEqual(len(set(launches)), len(launches))
            return result

    def test_eight_independent_ordinary_desktops_and_true_restarts_send_once_each(self):
        self.check('eight')

    def test_fatal_gui_after_post_reaped_with_its_descendant_and_no_new_request(self):
        case, = self.check('fatal')['cases']
        self.assertEqual(case['attempt'], 'attempted')
        self.assertIsNone(case['restart'])


if __name__ == '__main__':
    unittest.main()
