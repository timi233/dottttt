"""One native source acceptance of the selected-backup reader, never a restore."""
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
import ctypes
import json
import os
from pathlib import Path
import platform
import re
import sqlite3
import stat
import subprocess
import sys
from tempfile import gettempdir
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if __name__ == '__main__':
    sys.path.insert(0, str(_ROOT))

from evidence.desktop import native_fresh_owned_runtime as prior
from evidence.desktop.native_ordinary_backup import _bytes_unchanged
from mobile_windows_private_acl import _INVALID_HANDLE
from mobile_windows_private_workspace import _APP, _LEASE
import windows_ordinary_backup_preflight as reader

_PARENT = 'a0308514db7f5a82a8a91c041583fe0dd29521d0'
_REPO = 'timi233/dottttt'
_REF = 'refs/heads/feat/dot-benchmark'
_JOB = 'native_ordinary_backup_reader'
_SUBJECT = 'Verify genuine selected Windows backup reader once'
_WORKFLOW = '.github/workflows/native-ordinary-backup-reader-once-a030851.yml'
_DELTA = {_WORKFLOW, 'evidence/desktop/native_ordinary_backup_reader.py',
          'evidence/desktop/NATIVE_ORDINARY_BACKUP_READER.md', 'test_native_ordinary_backup_reader.py'}
_SHA = re.compile(r'[0-9a-f]{40}\Z')
_CHOSEN = 'backup-native-reader'
_SOURCE_TITLE = 'Same-title synthetic offline conversation'
_PROMPTS = ('Synthetic original for selected backup', 'Synthetic same-title decoy for selected backup')
_STAGES = {'admission', 'profile', 'protected_parent', 'sqlite_image_capability', 'fixture', 'closed_pair',
           'confirmation', 'reader_scope', 'sharing', 'memory_only', 'summary', 'unchanged', 'unexpected',
           'profile_recheck_before', 'fixture_guard', 'fixture_store_open', 'fixture_seed', 'fixture_capture',
           'fixture_store_close', 'original_layout', 'snapshot_before', 'snapshot_after',
           'writer_probe_before', 'writer_probe_held', 'writer_probe_after', 'reader_call', 'reader_factory',
           'reader_profile', 'reader_native_scope', 'reader_open_folder', 'reader_open_selected',
           'reader_file_read', 'reader_sqlite', 'reader_native_close', 'profile_recheck_after'}
_need = prior._need


class ReaderEvidenceError(RuntimeError):
    """A harness witness failure must not be caught as input refusal by the product."""


class ReaderDiagnostic(RuntimeError):
    """Fixed stage/category only. Never includes the underlying error or raw inputs."""


_WIN_ERRORS = {2: 'file_absent', 3: 'parent_absent', 5: 'access_denied', 32: 'sharing_conflict',
               33: 'byte_lock_conflict', 50: 'operation_unsupported', 87: 'bad_native_parameter',
               123: 'invalid_native_name', 1314: 'permission_unavailable'}
_SQL_ERRORS = {sqlite3.SQLITE_BUSY: 'sqlite_busy', sqlite3.SQLITE_LOCKED: 'sqlite_locked',
               sqlite3.SQLITE_READONLY: 'sqlite_read_only', sqlite3.SQLITE_CORRUPT: 'sqlite_integrity',
               sqlite3.SQLITE_CANTOPEN: 'sqlite_open', sqlite3.SQLITE_IOERR: 'sqlite_io',
               sqlite3.SQLITE_INTERRUPT: 'sqlite_interrupted', sqlite3.SQLITE_NOTADB: 'sqlite_format'}
_CATEGORIES = {'assertion', 'binding', 'expired', 'exception', 'filesystem', 'resource', 'sqlite_other',
               'unavailable', 'validation', *_WIN_ERRORS.values(), *_SQL_ERRORS.values()}


def _category(exc):
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, 'sqlite_errorcode', None)
        return _SQL_ERRORS.get(code & 255, 'sqlite_other') if type(code) is int else 'sqlite_other'
    if isinstance(exc, TimeoutError):
        return 'expired'
    if isinstance(exc, OSError):
        code = getattr(exc, 'winerror', None)
        return _WIN_ERRORS.get(code, 'filesystem') if type(code) is int else 'filesystem'
    if isinstance(exc, (TypeError, ctypes.ArgumentError, OverflowError)):
        return 'binding'
    if isinstance(exc, (AttributeError, NotImplementedError)):
        return 'unavailable'
    if isinstance(exc, (ValueError, sqlite3.Warning)):
        return 'validation'
    if isinstance(exc, MemoryError):
        return 'resource'
    if isinstance(exc, AssertionError):
        return 'assertion'
    return 'exception'


@contextmanager
def _diagnose(stage):
    try:
        yield
    except (prior.Refusal, ReaderEvidenceError, ReaderDiagnostic):
        raise
    except Exception as exc:
        raise ReaderDiagnostic(stage, _category(exc)) from None


def _matches_event(event, sha, *, parent=_PARENT, subject=_SUBJECT):
    if (type(event) is not dict or not _SHA.fullmatch(sha) or sha == parent
            or (event.get('ref'), event.get('before'), event.get('after')) != (_REF, parent, sha)
            or any(event.get(key) is not False for key in ('created', 'deleted', 'forced'))):
        return False
    repo, head, commits = (event.get(field) for field in ('repository', 'head_commit', 'commits'))
    if (type(repo) is not dict or repo.get('full_name') != _REPO or repo.get('private') is not False
            or type(head) is not dict or type(commits) is not list or len(commits) != 1
            or type(commits[0]) is not dict or head.get('id') != sha or commits[0].get('id') != sha):
        return False
    msg = head.get('message')
    return type(msg) is str and msg.splitlines()[:1] == [subject] and commits[0].get('message') == msg


def _admit(sha, *, parent=_PARENT, subject=_SUBJECT, job=_JOB, workflow=_WORKFLOW, delta=_DELTA):
    e = os.environ
    _need(os.name == 'nt' and platform.machine().lower() in ('amd64', 'x86_64')
          and not sys.flags.optimize and sys.flags.isolated and sys.flags.no_site
          and sys.dont_write_bytecode and bool(_SHA.fullmatch(sha)), 'admission')
    required = {'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'github-hosted', 'RUNNER_OS': 'Windows',
                'RUNNER_ARCH': 'X64', 'GITHUB_REPOSITORY': _REPO, 'GITHUB_REF': _REF, 'GITHUB_SHA': sha,
                'GITHUB_JOB': job, 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_EVENT_NAME': 'push',
                'GITHUB_WORKFLOW_REF': f'{_REPO}/{workflow}@{_REF}'}
    version = sys.getwindowsversion()
    _need(all(e.get(k) == v for k, v in required.items()) and version.product_type == 3
          and version.build == 26100 and Path(e.get('GITHUB_WORKSPACE', '')) == _ROOT, 'admission')
    temp = prior.preflight.fixed_windows_path(e.get('RUNNER_TEMP', ''))
    event = prior.preflight.fixed_windows_path(e.get('GITHUB_EVENT_PATH', ''))
    _need(prior.preflight.local_directory(temp) and Path(gettempdir()).resolve(strict=True) == temp.resolve(strict=True)
          and event.is_relative_to(temp), 'admission')
    info = prior.preflight.safe_paths(event)
    _need(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 1024 * 1024
          and _matches_event(json.loads(event.read_bytes()), sha, parent=parent, subject=subject), 'admission')

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=_ROOT, text=True,
                                       stderr=subprocess.DEVNULL, timeout=15).splitlines()

    _need(git('rev-list', '--parents', '-n', '1', 'HEAD') == [f'{sha} {parent}']
          and git('show', '-s', '--format=%s', 'HEAD') == [subject]
          and set(git('diff', '--name-only', '--no-renames', parent, sha)) == delta
          and not git('status', '--porcelain=v1', '--untracked-files=normal'), 'admission')
    _need(callable(getattr(sqlite3.Connection, 'deserialize', None)), 'sqlite_image_capability')


def _fixture(vendor):
    """Real ordinary source producer; no service, sockets, worker or model."""
    used = []

    def capture_after_drain(capture):
        with _diagnose('fixture_capture'):
            _need(len(used) == 1, 'fixture')
            capture(_CHOSEN)
            used.append(True)

    # The outer distinction includes provider close/unwind. In particular,
    # a raw exception from fixture creation is not evidence reader ran.
    with _diagnose('fixture_store_close'), ExitStack() as stack:
        with _diagnose('fixture_store_open'):
            stores = stack.enter_context(prior.storage._open_new_ordinary_storage(
                confirmed=True, _backup_after_drain=capture_after_drain))
        with _diagnose('fixture_seed'):
            work, assistant, _actions = stores
            keys = []
            for text in _PROMPTS:
                key = assistant.new_thread(_SOURCE_TITLE)['id']
                assistant.append(key, 'user', text)
                assistant.append(key, 'assistant', 'Synthetic offline reply for fixture')
                keys.append(key)
            _need(len(set(keys)) == 2 and len(assistant.threads()) == 2
                  and [len(assistant.history(key)) for key in keys] == [2, 2], 'fixture')
            work.stop.set()
            used.append(_bytes_unchanged((vendor / 'data' / _APP, vendor / 'data' / _LEASE)))
    with _diagnose('fixture'):
        _need(len(used) == 2 and used[1] is True
              and used[0] == _bytes_unchanged((vendor / 'data' / _APP, vendor / 'data' / _LEASE)), 'fixture')



def _verify(value, stage):
    if not value:
        raise ReaderEvidenceError(stage)


def _writer_probe(api, path, *, blocked):
    # Passive native access-only probe: FILE_WRITE_DATA, OPEN_EXISTING,
    # SHARE_READ|WRITE|DELETE. Never write, rename, change ACL or disposition.
    handle = api._open(str(path), 2, 7, None, 3, 0x00200000, None)
    if handle in (None, _INVALID_HANDLE):
        _verify(blocked and ctypes.get_last_error() == 32, 'sharing')  # ERROR_SHARING_VIOLATION
        return
    _verify(api.close(handle), 'sharing')
    _verify(not blocked, 'sharing')


def _exercise(native, profile):
    vendor = profile.vendor
    folder = vendor / _CHOSEN
    chosen = folder / _APP
    data = vendor / 'data'
    originals = (data / _APP, data / _LEASE)
    with _diagnose('original_layout'):
        sid = native.user_sid()
        prior._require_closed_files(data, *originals)

    def snapshot():
        expected_entries = ((vendor, {'data', _CHOSEN}), (data, {_APP, _LEASE}), (folder, {_APP}))
        _verify(all({p.name for p in path.iterdir()} == names for path, names in expected_entries), 'unchanged')
        paths = (data, *originals, folder, chosen)
        facts = tuple(prior._facts(native, p, sid, directory=i in (0, 3)) for i, p in enumerate(paths))
        _verify(all(f.private for f in facts) and len({f.identity for f in facts}) == len(paths)
              and len({f.identity[0] for f in facts}) == 1, 'reader_scope')
        return facts, _bytes_unchanged((*originals, chosen))

    with _diagnose('snapshot_before'):
        before = snapshot()
    with _diagnose('writer_probe_before'):
        _writer_probe(native, chosen, blocked=False)

    def unexpected(*_args, **_kwargs):
        raise ReaderEvidenceError('confirmation')

    # The path actually exists and is recognizable; unauthorized/no-confirm
    # and invalid leaf may not even resolve the product's user profile.
    with (_diagnose('confirmation'), patch.object(reader, '_local_vendor', side_effect=unexpected),
          patch.object(reader, '_BackupReader', side_effect=unexpected),
          patch.object(sqlite3, 'connect', side_effect=unexpected)):
        for leaf, confirmation in ((_CHOSEN, False), (_CHOSEN, 1), (None, True), ('data', True)):
            _verify(reader.inspect_selected_ordinary_backup(leaf, confirmed=confirmation) is None, 'confirmation')

    factory, real_vendor, real_selected = reader._BackupReader, reader._local_vendor, reader._selected
    real_check = reader._check_image
    real_sqlite = sqlite3.connect
    seen = {'open': [], 'read': [], 'sqlite': [], 'closed': [], 'dirs': []}
    active = set()
    first_failure = []

    def witness(stage, call, /, *args, **kwargs):
        try:
            return call(*args, **kwargs)
        except (prior.Refusal, ReaderEvidenceError, ReaderDiagnostic):
            raise
        except Exception as error:
            if not first_failure:
                first_failure.append((stage, _category(error)))
            # Preserve the real public API's refusal behavior exactly. Only
            # the test scope records a bounded witness and never retries.
            raise

    def observed_factory():
        real = witness('reader_factory', factory)
        open_selected, open_directory, read_image, close = real.open_selected, real.open_directory, real.read_image, real.close

        def opened(path):
            _verify(path == str(chosen) and not seen['open'], 'reader_scope')
            handle = witness('reader_open_selected', open_selected, path)
            seen['open'].append(handle)
            active.add(handle)
            return handle

        def directory(path, *, read_acl):
            _verify(path in {str(folder), str(vendor), *(str(p) for p in vendor.parents)}, 'reader_scope')
            handle = witness('reader_open_folder', open_directory, path, read_acl=read_acl)
            if path == str(folder):
                seen['dirs'].append(handle)
                active.add(handle)
            return handle

        def contents(handle, budget):
            _verify(seen['open'] == [handle] and set(seen['open'] + seen['dirs']) == active
                  and len(active) == 2 and not seen['read']
                  and real.identity(handle) == before[0][-1].identity
                  and real.identity(seen['dirs'][0]) == before[0][-2].identity, 'reader_scope')
            seen['read'].append(handle)
            return witness('reader_file_read', read_image, handle, budget)

        def closed(handle):
            success = witness('reader_native_close', close, handle)
            # CreateFileW's c_void_p result is an integer. user_sid() also
            # calls CloseHandle, with a typed, unhashable ctypes token HANDLE.
            # Forward both; count only the selected integer file handles.
            if success and type(handle) is int and handle in active:
                active.remove(handle)
                seen['closed'].append(handle)
            return success

        real.open_selected, real.open_directory, real.read_image, real.close = opened, directory, contents, closed
        return real

    def memory_only(path, *args, **kwargs):
        _verify(path == ':memory:' and not args and kwargs == {'isolation_level': None}
              and not seen['sqlite'] and len(active) == 2, 'memory_only')
        connection = real_sqlite(path, *args, **kwargs)
        seen['sqlite'].append(connection)
        return connection

    def check(image, budget):
        _verify(len(active) == 2 and image == before[1][-1][1], 'reader_scope')
        witness('writer_probe_held', _writer_probe, native, chosen, blocked=True)
        result = witness('reader_sqlite', real_check, image, budget)
        _verify(len(active) == 2 and len(seen['sqlite']) == 1 and prior._closed(seen['sqlite'][0]), 'memory_only')
        return result

    # The public entry catches expected OSError/SQLite failures and returns
    # None. Recover an allowlisted stage/category only inside this synthetic
    # harness. A refused API call stays a failed job regardless of diagnosis.
    def inspect_once():
        with (patch.object(reader, '_BackupReader', side_effect=observed_factory),
              patch.object(reader, '_local_vendor', side_effect=lambda: witness('reader_profile', real_vendor)),
              patch.object(reader, '_selected', side_effect=lambda *args: witness('reader_native_scope', real_selected, *args)),
              patch.object(reader, '_check_image', side_effect=check),
              patch.object(sqlite3, 'connect', side_effect=memory_only)):
            return reader.inspect_selected_ordinary_backup(_CHOSEN, confirmed=True)

    try:
        result = inspect_once()
    except (prior.Refusal, ReaderEvidenceError, ReaderDiagnostic):
        raise
    except Exception as exc:
        raise ReaderDiagnostic(*(first_failure[0] if first_failure else ('reader_call', _category(exc)))) from None
    if first_failure:
        raise ReaderDiagnostic(*first_failure[0])
    _verify(type(result) is reader.OrdinaryBackupSummary and asdict(result) == {'conversations': 2, 'messages': 4},
          'summary')
    _verify(not active and len(seen['open']) == len(seen['read']) == len(seen['dirs']) == 1
          and seen['closed'] == seen['open'] + seen['dirs'], 'reader_scope')
    with _diagnose('writer_probe_after'):
        _writer_probe(native, chosen, blocked=False)
    with _diagnose('snapshot_after'):
        _verify(snapshot() == before, 'unchanged')
    with _diagnose('profile_recheck_after'):
        prior._same_profile(profile, native)


def _run(native, profile, *, fixture_ready=None):
    with _diagnose('profile_recheck_before'):
        prior._same_profile(profile, native)
        prior._require_unoccupied(profile)

    def no_runtime(*_args, **_kwargs):
        raise prior.Refusal('fixture')

    with _diagnose('fixture_guard'), ExitStack() as stack:
        for target in ('socket.socket', 'socket.create_connection', 'socket.getaddrinfo',
                       'server.serve', 'server.ThreadingHTTPServer', 'server.ask_model'):
            stack.enter_context(patch(target, side_effect=no_runtime))
        _fixture(profile.vendor)
        if fixture_ready is not None:
            # The producer callback, original byte check and all its native/
            # SQLite closes already finished. Witness only the fixed layout.
            with _diagnose('fixture'):
                vendor = profile.vendor
                _need({p.name for p in vendor.iterdir()} == {'data', _CHOSEN}, 'fixture')
                prior._require_closed_files(vendor / 'data', vendor / 'data' / _APP, vendor / 'data' / _LEASE)
                _need({p.name for p in (vendor / _CHOSEN).iterdir()} == {_APP}, 'fixture')
                fixture_ready()
        with _diagnose('reader_call'):
            _exercise(native, profile)



def _failure_fields(exc):
    if type(exc) is ReaderDiagnostic and len(exc.args) == 2:
        stage, category = exc.args
    else:
        stage = exc.args[0] if type(exc) in (prior.Refusal, ReaderEvidenceError) and len(exc.args) == 1 else 'unexpected'
        category = _category(exc)
    return {'stage': stage if type(stage) is str and stage in _STAGES else 'unexpected',
            'category': category if type(category) is str and category in _CATEGORIES else 'exception'}



def main(argv=None):
    parser = prior.preflight.PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--commit', required=True)
    opts = parser.parse_args(argv)
    other = {'installed': False, 'standard_user': False, 'restart_custody': False,
             'restorable': False, 'phone': False, 'release_ready': False}
    try:
        with _diagnose('admission'):
            _admit(opts.commit)
        with _diagnose('profile'):
            native, profile = prior._native_profile()
        _run(native, profile)
    except Exception as exc:
        print(json.dumps({'result': 'blocked', **_failure_fields(exc), 'selected_backup_reader': False, **other}),
              flush=True)
        return 2
    print(json.dumps({'result': 'native_selected_ordinary_backup_reader_pass', 'selected_backup_reader': True,
                      **other}), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
