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

from attachment_model_transport import LocalModelConfig, prepare_request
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
                    size = int(self.headers['Content-Length'])
                    assert self.path == '/v1/chat/completions' and 0 < size <= 256 * 1024
                    body = self.rfile.read(size)
                    assert len(body) == size and sha256(body).hexdigest() == parent.pin
                    with parent.lock:
                        assert (folder / 'consent.json').is_file()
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
        self.pin = prepare_request(LocalModelConfig(NAME, self.port, True),
                                   question, sources, sealed_manifest=self.files).intent.request_sha256
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .02})
        self.worker.start()

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=2)
        assert not self.worker.is_alive() and tcp_closed(self.port) and not self.errors


def rehearse(out, fatal):
    nsfd = int(os.environ['DOT_TEST_REVIEW_PARENT_NETNS_FD'])
    assert sys.platform == 'linux' and isolated(nsfd) and os.environ.get('DISPLAY')
    assert len(Path('/proc/net/route').read_text().splitlines()) == 1
    assert out.is_dir() and not any(out.iterdir()) and not (out.stat().st_mode & 0o077)
    # This is a dedicated child of the test runner, never the test process or product.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0):  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), 'could not enable orphan collection')
    cases = []
    for n in range(1, 9) if not fatal else (9,):
        work = out / f'new-case-{n}'
        work.mkdir(mode=0o700)
        for name, data in slate(n)[1]:
            (work / name).write_text(data)
        fake = Peer(work, n, fatal)
        try:
            cfg = run_child(work, 'settings', n, fake.port, nsfd)
            assert cfg['returncode'] == 0 and fake.calls == 0, (work / 'settings.log').read_text()[-2000:]
            mode = 'fatal' if fatal else 'exercise'
            job = run_child(work, mode, n, fake.port, nsfd)
            assert fake.calls == 1 and job['pid'] != cfg['pid'], (work / (mode + '.log')).read_text()[-2000:]
            if fatal:
                assert job['returncode'] == -signal.SIGABRT
                marker = json.loads((work / 'fatal.json').read_text())
                assert marker['pid'] == marker['pgid'] == job['pid']
                assert [marker['descendant'], -signal.SIGKILL] in job['reaped_descendants']
                assert not (work / 'visible.json').exists()
                again = None
            else:
                assert job['returncode'] == 0
                again = run_child(work, 'reopen', n, fake.port, nsfd)
                assert again['returncode'] == 0 and again['pid'] not in (cfg['pid'], job['pid'])
                assert fake.calls == 1 and (work / 'reopened.json').exists()
            with closing(sqlite3.connect(f'file:{work / "workbench.sqlite"}?mode=ro', uri=True)) as db:
                slot = db.execute('SELECT task,status FROM native_attachment_model_attempt_v1').fetchall()
                assert len(slot) == 1 and slot[0][1] == ('attempted' if fatal else 'received')
                assert db.execute('SELECT filename,digest FROM files ORDER BY seq').fetchall() == list(fake.files)
                consent = json.loads((work / 'consent.json').read_text())
                assert slot[0][0] == consent['task']
        finally:
            fake.close()
        cases.append({'case': n, 'calls': fake.calls, 'settings': cfg, 'run': job, 'restart': again,
                      'attempt': slot[0][1], 'peer_closed': True})
    save(out, 'parent-final.json', {'fatal_control': fatal, 'cases': cases, 'model_calls': 0})


if __name__ == '__main__':
    assert sys.argv[1] in ('eight', 'fatal')
    rehearse(Path(sys.argv[2]), sys.argv[1] == 'fatal')
