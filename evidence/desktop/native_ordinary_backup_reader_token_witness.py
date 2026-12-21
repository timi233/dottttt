"""First-run-only Windows selected backup proof after correcting token observation."""
import json
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parents[2]
if __name__ == '__main__':
    sys.path.insert(0, str(_ROOT))

from evidence.desktop import native_ordinary_backup_reader as evidence

_PARENT = '845db50d30a25493c44aaa8d391a99b921667ae4'
_SUBJECT = 'Verify native Windows backup reader after fixing token observation'
_JOB = 'native_selected_backup_reader_token_witness'
_WORKFLOW = '.github/workflows/native-selected-backup-reader-token-witness-once-845db50.yml'
_DELTA = frozenset({
    _WORKFLOW, 'evidence/desktop/native_ordinary_backup_reader_token_witness.py',
    'evidence/desktop/native_ordinary_backup_reader.py', 'test_native_ordinary_backup_reader.py',
    'evidence/desktop/NATIVE_ORDINARY_BACKUP_READER_WITNESS.md', 'test_thread_reminder_alerts.py',
    'evidence/browser/test_conversation_draft_scope_browser.py',
})


def _match_event(event, commit):
    return evidence._matches_event(event, commit, parent=_PARENT, subject=_SUBJECT)


def _admit(commit):
    evidence._admit(commit, parent=_PARENT, subject=_SUBJECT, job=_JOB, workflow=_WORKFLOW, delta=_DELTA)


def main(argv=None):
    parser = evidence.prior.preflight.PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--commit', required=True)
    opts = parser.parse_args(argv)
    common = {'installed': False, 'standard_user': False, 'restart_custody': False,
              'restorable': False, 'phone': False, 'release_ready': False}
    prepared = False

    def fixture_ready():
        nonlocal prepared
        evidence._verify(not prepared, 'fixture')
        prepared = True
        # Preserve proof that the service-free fixture completed before a later
        # error/timeout. No backup, data, path, runtime state or authority leaves.
        print(json.dumps({'phase': 'fixture_ready', 'producer_fixture_prepared': True,
                          'selected_backup_reader': False}), flush=True)

    try:
        with evidence._diagnose('admission'):
            _admit(opts.commit)
        with evidence._diagnose('profile'):
            native, profile = evidence.prior._native_profile()
        evidence._run(native, profile, fixture_ready=fixture_ready)
        evidence._verify(prepared, 'fixture')
    except Exception as exc:
        print(json.dumps({'result': 'blocked', **evidence._failure_fields(exc),
                          'producer_fixture_prepared': prepared, 'selected_backup_reader': False, **common}),
              flush=True)
        return 2
    print(json.dumps({'result': 'native_selected_ordinary_backup_reader_pass',
                      'producer_fixture_prepared': True, 'selected_backup_reader': True, **common}), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
