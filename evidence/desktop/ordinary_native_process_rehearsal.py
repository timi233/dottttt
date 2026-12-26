"""Disposable isolated Linux rehearsal: only a fixed synthetic peer; no models or downloads.

The parent owns the fake HTTP witness. Each launcher lifetime is an independent
OS child with its own process group, so a fatal Tcl callback cannot erase the
parent's evidence or leave the next task running in an abandoned interpreter.
"""
from contextlib import closing
import ctypes
import errno
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time

from attachment_model_transport import LocalModelConfig, prepare_grouped_request
from native_attachment_review import isolated
from ordinary_native_case_child import NAME, save, slate

ROOT = Path(__file__).resolve().parents[2]
CHILD = Path(__file__).with_name('ordinary_native_case_child.py')


def tcp_closed(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as peer:
        peer.settimeout(1)
        return peer.connect_ex(('127.0.0.1', port)) == errno.ECONNREFUSED


def run_child(folder, phase, n, port, nsfd):
    name = (folder / (phase + '.log'))
    env = {k: os.environ[k] for k in ('PATH', 'LC_ALL', 'LANG', 'DISPLAY', 'XAUTHORITY') if k in os.environ}
    env.update(HOME=str(folder), DOT_TEST_REVIEW_PARENT_NETNS_FD=str(nsfd), PYTHONPATH=str(ROOT))
    timed_out = False
    adopted = []
    with name.open('xb') as log:
        p = subprocess.Popen([sys.executable, '-B', '-X', 'faulthandler', str(CHILD), str(folder),
                              phase, str(n), str(port)], stdout=log, stderr=subprocess.STDOUT,
                             env=env, cwd=ROOT, stdin=subprocess.DEVNULL, pass_fds=(nsfd,),
                             start_new_session=True)
        try:
            assert os.getpgid(p.pid) == p.pid and os.getsid(p.pid) == p.pid
            assert os.path.samefile(f'/proc/{p.pid}/ns/net', '/proc/self/ns/net')
            deadline = time.monotonic() + 15
            while os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                time.sleep(.025)
        finally:
            # Keep the direct child (even a zombie) unreaped until signalling
            # its owned process group. A recycled PID can never receive a signal.
            os.killpg(p.pid, signal.SIGKILL)
            rc = p.wait(timeout=3)
            # The dedicated supervisor is the subreaper so an orphan cannot
            # escape reaping merely because its GUI parent died first.
            end = time.monotonic() + 3
            while True:
                try:
                    got, status = os.waitpid(-p.pid, os.WNOHANG)
                except ChildProcessError:
                    break
                if got:
                    adopted.append([got, os.waitstatus_to_exitcode(status)])
                elif time.monotonic() < end:
                    time.sleep(.01)
                else:
                    raise AssertionError('owned descendant failed to exit')
            try:
                os.killpg(p.pid, 0)
            except ProcessLookupError:
                pass
            else:
                raise AssertionError('owned process group still exists after disposal')
            receipt = {'phase': phase, 'pid': p.pid, 'returncode': rc, 'timeout': timed_out,
                       'netns': os.readlink('/proc/self/ns/net'),
                       'group_gone': True, 'reaped_descendants': adopted}
            save(folder, phase + '-supervisor.json', receipt)
    assert not timed_out, name.read_text()[-3000:]
    return receipt


class Peer:
    def __init__(self, folder, number, fatal):
        self.folder = folder
        self.calls = 0
        self.requests = 0
        self.release = threading.Event()
        self.errors = []
        self.lock = threading.Lock()
        question, files, value = slate(number)
        sources = tuple((name, data.encode(), sha256(data.encode()).hexdigest()) for name, data in files)
        self.files = tuple((n, h) for n, _, h in sources)
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                try:
                    with parent.lock:
                        parent.requests += 1
                        assert parent.requests == 1, 'unexpected additional HTTP request'
                    size = int(self.headers['Content-Length'])
                    assert self.path == '/v1/chat/completions' and 0 < size <= 256 * 1024
                    body = self.rfile.read(size)
                    assert len(body) == size and sha256(body).hexdigest() == parent.pin
                    with parent.lock:
                        consent = json.loads((folder / 'consent.json').read_text())
                        assert consent['question_sha256'] == sha256(question.encode()).hexdigest()
                        assert consent['manifest'] == [list(row) for row in parent.files]
                        parent.calls += 1
                        assert parent.calls == 1, 'unexpected additional post'
                        save(folder, 'post.json', {'question_sha256': sha256(question.encode()).hexdigest(),
                                                   'request_sha256': parent.pin, 'ordinal': parent.calls})
                    if fatal:
                        # GUI aborts after this durable observation, before any
                        # response. No prompt or result is ever regenerated.
                        assert parent.release.wait(10)
                        return
                    raw = json.dumps({'status': 'answer', 'claims': [{'value': value,
                                      'citations': [{'slot': 2, 'line': 2}]}]}, separators=(',', ':'))
                    response = json.dumps({'model': NAME, 'choices': [{'finish_reason': 'stop',
                                          'message': {'role': 'assistant', 'content': raw}}]}).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(response)))
                    self.end_headers()
                    self.wfile.write(response)
                except Exception as e:
                    parent.errors.append(str(e) or type(e).__name__)
                    self.close_connection = True

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        # Closing the artificial witness joins in-flight handlers for both
        # success and abort, rather than disposing them in a later case.
        self.server.daemon_threads = False
        self.port = self.server.server_port
        self.pin = prepare_grouped_request(LocalModelConfig(NAME, self.port, True),
                                   question, sources, sealed_manifest=self.files).intent.request_sha256
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .02})
        self.worker.start()

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=2)
        assert not self.worker.is_alive() and tcp_closed(self.port) and not self.errors


def freeze_case(number):
    """Freeze a new grouped-contract plan for this synthetic rehearsal only.

    Never rewrite stored request digests or treat older benchmark requests as
    this version. No model, socket, real benchmark or score is used here.
    """
    question, files, _ = slate(number)
    sources = tuple((name, data.encode(), sha256(data.encode()).hexdigest()) for name, data in files)
    manifest = tuple((name, digest) for name, _, digest in sources)
    # A port is required to build the request, but is not included in its
    # body digest; no connection is made here. The actual peer must match.
    pin = prepare_grouped_request(LocalModelConfig(NAME, 18080, True), question, sources,
                          sealed_manifest=manifest).intent.request_sha256
    return {'case': number, 'question_sha256': sha256(question.encode()).hexdigest(),
            'manifest': [list(row) for row in manifest], 'request_sha256': pin}


def rehearse(out, mode):
    nsfd = int(os.environ['DOT_TEST_REVIEW_PARENT_NETNS_FD'])
    assert sys.platform == 'linux' and isolated(nsfd) and os.environ.get('DISPLAY')
    assert len(Path('/proc/net/route').read_text().splitlines()) == 1
    assert out.is_dir() and not any(out.iterdir()) and not (out.stat().st_mode & 0o077)
    assert mode in ('eight', 'fatal', 'eighteen', 'stop-before-consent', 'stop-after-post')
    # This is a dedicated child of the test runner, never the test process or product.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0):  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), 'could not enable orphan collection')
    numbers = (9,) if mode == 'fatal' else range(1, 9 if mode == 'eight' else 19)
    plan = [freeze_case(n) for n in numbers]
    assert len({row['request_sha256'] for row in plan}) == len(plan)
    # Commit the full denominator before running any native interpreter.
    save(out, 'parent-plan.json', {'scope': 'public synthetic ART tickets only',
                                  'model_calls': 0, 'cases': plan})
    cases, errors, stopped = [], [], False
    for planned in plan:
        n = planned['case']
        if stopped:
            cases.append({**planned, 'status': 'not_attempted_after_stop',
                          'calls': 0, 'requests': 0, 'sent': False, 'complete': False,
                          'settings': None, 'run': None, 'restart': None, 'attempt': None,
                          'peer_closed': None})
            continue
        before = mode == 'stop-before-consent' and n == 6
        after = mode == 'fatal' or mode == 'stop-after-post' and n == 6
        phase = 'fatal-before-consent' if before else 'fatal' if after else 'exercise'
        work = out / f'new-case-{n}'
        cfg = job = again = attempt = fake = None
        status, complete, peer_closed = 'gate_failed', False, False
        try:
            work.mkdir(mode=0o700)
            for name, data in slate(n)[1]:
                (work / name).write_text(data)
            fake = Peer(work, n, after)
            assert fake.pin == planned['request_sha256'] and [list(row) for row in fake.files] == planned['manifest']
            cfg = run_child(work, 'settings', n, fake.port, nsfd)
            assert cfg['returncode'] == 0 and fake.calls == fake.requests == 0, (work / 'settings.log').read_text()[-2000:]
            job = run_child(work, phase, n, fake.port, nsfd)
            assert job['pid'] != cfg['pid']
            if before or after:
                assert job['returncode'] == -signal.SIGABRT
                marker = json.loads((work / 'fatal.json').read_text())
                assert marker['pid'] == marker['pgid'] == job['pid']
                assert [marker['descendant'], -signal.SIGKILL] in job['reaped_descendants']
                assert not (work / 'visible.json').exists()
                if before:
                    assert marker['phase'] == 'before-consent'
                    assert marker['question_sha256'] == planned['question_sha256'] and marker['manifest'] == planned['manifest']
                    assert fake.calls == fake.requests == 0
                    assert not (work / 'consent.json').exists() and not (work / 'post.json').exists()
                else:
                    assert marker['phase'] == 'after-post' and fake.calls == fake.requests == 1
            else:
                assert job['returncode'] == 0 and fake.calls == fake.requests == 1, (work / (phase + '.log')).read_text()[-2000:]
                again = run_child(work, 'reopen', n, fake.port, nsfd)
                assert again['returncode'] == 0 and again['pid'] not in (cfg['pid'], job['pid'])
                assert fake.calls == fake.requests == 1 and (work / 'reopened.json').exists()
            with closing(sqlite3.connect(f'file:{work / "workbench.sqlite"}?mode=ro', uri=True)) as db:
                # The first attempt table is lazy-created. Before consent
                # there can be no table at all, or an existing empty table;
                # any non-table object or occupied slot is not a proof.
                table = db.execute("SELECT type FROM sqlite_schema WHERE name='native_attachment_model_attempt_v1'").fetchone()
                assert table in (None, ('table',))
                if table is None:
                    assert before
                    slot = []
                else:
                    slot = db.execute('SELECT task,status FROM native_attachment_model_attempt_v1').fetchall()
                assert db.execute('SELECT filename,digest FROM files ORDER BY seq').fetchall() == list(fake.files)
                if before:
                    assert slot == []
                    status = 'aborted_before_consent'
                else:
                    assert len(slot) == 1 and slot[0][1] == ('attempted' if after else 'received')
                    attempt = slot[0][1]
                    consent = json.loads((work / 'consent.json').read_text())
                    post = json.loads((work / 'post.json').read_text())
                    assert slot[0][0] == consent['task']
                    assert consent['pid'] == job['pid'] and consent['question_sha256'] == planned['question_sha256']
                    assert consent['manifest'] == planned['manifest']
                    assert post == {'question_sha256': planned['question_sha256'],
                                    'request_sha256': planned['request_sha256'], 'ordinal': 1}
                    if after:
                        status = 'aborted_after_post'
                    else:
                        visible = json.loads((work / 'visible.json').read_text())
                        assert visible['pid'] == job['pid'] and visible['thread'] == consent['thread']
                        assert visible['task'] == consent['task']
                        assert '附件 2 第 2 行' in visible['view'] and slate(n)[2] in visible['view']
                        assert visible['view'].endswith('本次已结束，不会自动重发。')
                        status, complete = 'observed', True
        except Exception as exc:
            # Preserve the denominator even when an unexpected owned child
            # exits. This is a failed rehearsal, not a successful null score.
            errors.append(f'case {n}: {type(exc).__name__}: {exc}')
            status, complete = 'gate_failed', False
        finally:
            if fake is not None:
                try:
                    fake.close()
                    peer_closed = True
                except Exception as exc:
                    errors.append(f'case {n} peer cleanup: {type(exc).__name__}: {exc}')
                    status, complete = 'gate_failed', False
        # A confirmed external POST is sent even if the child died. Never
        # class an unexpected no-receipt failure as definitely unsent.
        requests, calls = (fake.requests, fake.calls) if fake is not None else (0, 0)
        sent = True if requests else False if status == 'aborted_before_consent' else None
        case = {**planned, 'status': status, 'calls': calls, 'requests': requests,
                'sent': sent, 'complete': complete, 'settings': cfg, 'run': job,
                'restart': again, 'attempt': attempt, 'peer_closed': peer_closed}
        save(out, f'case-{n}-receipt.json', case)
        cases.append(case)
        if status != 'observed':
            stopped = True
    save(out, 'parent-final.json', {'fatal_control': mode == 'fatal', 'mode': mode,
         'cases': cases, 'model_calls': 0, 'synthetic_posts': sum(row['requests'] for row in cases),
         'visible_receipts': sum(row['complete'] for row in cases)})
    if errors:
        raise AssertionError('synthetic rehearsal stopped unexpectedly: ' + '\n'.join(errors))


if __name__ == '__main__':
    rehearse(Path(sys.argv[2]), sys.argv[1])
