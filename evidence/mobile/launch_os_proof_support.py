"""Bounded OS observations for native-launch negatives (evidence only)."""
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection
import os
from pathlib import Path
import select
from time import monotonic, sleep
from subprocess import DEVNULL, PIPE, Popen

from evidence.mobile.test_outbound_owner_process_ipc import _isolated


_HEARTBEAT = b"fixture-untouched\n"
_SENTINEL = r'''
from http.server import BaseHTTPRequestHandler, HTTPServer
class Answer(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass
    def do_GET(self):
        text = b"fixture-untouched\n"
        if self.path != "/ready":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)
with HTTPServer(("127.0.0.1", 0), Answer) as server:
    print(server.server_port, flush=True)
    server.serve_forever(0.03)
'''


def need(condition, reason):
    if not condition:
        raise AssertionError(reason)


def confined():
    return (_isolated() and bool(os.environ.get("DOT_TEST_PARENT_PIDNS"))
            and os.environ["DOT_TEST_PARENT_PIDNS"] != os.readlink("/proc/self/ns/pid"))


def identity(pid):
    try:
        tail = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(tail[1]), int(tail[19])  # ppid, kernel start ticks; never read the command line.
    except (OSError, ValueError, IndexError):
        return None


def children():
    found = set()
    for entry in Path("/proc/self/task").iterdir():
        try:
            found.update(int(item) for item in (entry / "children").read_text().split())
        except FileNotFoundError:
            continue
    return found


def descriptors(pid):
    table = {}
    for item in Path(f"/proc/{pid}/fd").iterdir():
        try:
            stat = item.stat()
            table[int(item.name)] = (stat.st_dev, stat.st_ino)
        except (OSError, ValueError):
            continue
    return table


def fd_identity(fd):
    probe = os.fstat(fd)
    return probe.st_dev, probe.st_ino


def listeners():
    observed = set()
    for protocol in ("tcp", "tcp6"):
        rows = (Path("/proc/self/net") / protocol).read_text().splitlines()[1:]
        for row in rows:
            fields = row.split()
            if fields[3] == "0A":
                observed.add((protocol, fields[1]))
    return observed


def tree_fingerprint(root):
    """Only a freshly created synthetic workspace; bounded bytes and metadata."""
    observed = []
    for path in sorted(root.iterdir()):
        need(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2 * 1024 * 1024,
             "unexpected fixture workspace entry")
        observed.append((path.name, path.stat().st_mode, sha256(path.read_bytes()).digest()))
    return tuple(observed)


def wait_for(predicate, why, seconds=3.0):
    until = monotonic() + seconds
    while monotonic() < until:
        if predicate():
            return
        sleep(.025)
    raise AssertionError(why)


class Unrelated:
    def __init__(self, proc, port):
        self.proc, self.port, self.kernel_identity = proc, port, identity(proc.pid)

    def unchanged(self):
        need(self.proc.poll() is None and self.kernel_identity is not None
             and identity(self.proc.pid) == self.kernel_identity, "unrelated owned test sentinel PID was changed")
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=1)) as client:
            client.request("GET", "/ready")
            with closing(client.getresponse()) as response:
                need(response.status == 200 and response.read(64) == _HEARTBEAT,
                     "unrelated occupied loopback listener was altered")


@contextmanager
def unrelated_sentinel():
    need(confined(), "fresh sealed PID and network namespaces required")
    proc = Popen(["/usr/bin/python3", "-I", "-B", "-c", _SENTINEL], stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL,
                 close_fds=True)
    with closing(proc.stdout):
        try:
            need(bool(select.select((proc.stdout,), (), (), 3)[0]), "unrelated sentinel did not start")
            raw = proc.stdout.readline(12)
            need(raw.endswith(b"\n") and raw[:-1].isdigit(), "invalid sentinel readiness signal")
            marker = Unrelated(proc, int(raw))
            marker.unchanged()
            yield marker
        finally:
            if proc.poll() is None:
                proc.terminate()  # exact Popen handle, never a PID group or system search
                proc.wait(timeout=3)


@contextmanager
def ephemeral_fd_probe(directory):
    """An intentionally inheritable unrelated fd that a trusted spawn must not copy."""
    path = directory / "sentinel-unrelated-fd"
    with path.open("x+b") as marker:
        marker.write(_HEARTBEAT)
        marker.flush()
        os.set_inheritable(marker.fileno(), True)
        yield marker.fileno(), fd_identity(marker.fileno())
        need(not marker.closed, "supervisor closed the caller's unrelated FD")
        marker.seek(0)
        need(marker.read() == _HEARTBEAT, "supervisor modified unrelated caller state")
