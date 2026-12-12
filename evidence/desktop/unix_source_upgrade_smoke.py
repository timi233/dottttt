"""Clean Unix source archives: standalone desktop launch, stop, upgrade, restore.

Linux/X11 acceptance with an isolated display. Requires Python 3.12+ (tarfile's
safe data filter), Tk, and xwininfo. Give it two trusted local git archive files.
No system install, dependencies downloaded, model, or non-loopback connection.
"""
import argparse
from contextlib import closing, contextmanager
from hashlib import file_digest
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from time import monotonic, sleep
from uuid import uuid4


API = "/api/assistant"
TITLE = "独立源码快照切换合成会话"
OLD = "合成旧版本保存的原话。"
NEW = "合成新版继续同一个会话。"
FOLLOW = {"text": "合成待跟进事项", "next_step": "保留这个独立的记录"}
READY = re.compile(rb"^Local Assistant: http://127\.0\.0\.1:([0-9]+)/  \[offline\]\r?$", re.M)
WINDOW = re.compile(r'^\s+(0x[0-9a-f]+) "Dottttt[^"]*":', re.M)


def end_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


@contextmanager
def process(argv, *, cwd, env, log):
    with log.open("wb") as output:
        child = subprocess.Popen(argv, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            yield child
        finally:
            end_process(child)


def until(read, context, seconds=20):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        value = read()
        if value is not None:
            return value
        sleep(.025)
    raise AssertionError(context)


def call(port, route=API, payload=None):
    # HTTPConnection to literal loopback: no proxies, DNS, redirect handling.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET" if payload is None else "POST", route,
                     None if payload is None else json.dumps(payload).encode("utf-8"),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status == 200, f"unexpected HTTP status {response.status}"
        return json.loads(response.read())
    finally:
        conn.close()


def app_command(source, script, *arguments):
    # This is the exact interpreter and entry file the documented commands use,
    # not imports from the checkout running the smoke script.
    return [sys.executable, "-B", "-u", str(source / script), *arguments]


@contextmanager
def backend(source, db, fixture, generation, env):
    argv = app_command(source, "server.py", "--db", str(db), "--port", "0")
    log = fixture / f"server-{generation}.log"
    with process(argv, cwd=fixture, env=env, log=log) as child:
        def ready():
            assert child.poll() is None, "server CLI exited before readiness"
            found = READY.search(log.read_bytes())
            return int(found[1]) if found else None

        port = until(ready, "server CLI did not become ready")
        assert call(port)["model_enabled"] is False
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as web:
            web.request("GET", "/assistant")
            response = web.getresponse()
            assert response.status == 200 and response.read() == (source / "assistant_web.html").read_bytes()
        try:
            yield port
        finally:
            assert child.poll() is None, "server ended before its explicit stop"
            child.send_signal(signal.SIGINT)  # Same exit path as foreground Ctrl+C.
            assert child.wait(timeout=10) == 0, "foreground server did not shut down cleanly"
            try:
                call(port)
            except ConnectionRefusedError:
                pass
            else:
                raise AssertionError("the retired service still answered its exact port")


def drawn_windows():
    result = subprocess.run(["xwininfo", "-root", "-tree"], check=True, timeout=3,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return frozenset(WINDOW.findall(result.stdout))


def check_desktop_cli(source, port, fixture, generation, env):
    before = drawn_windows()
    assert not before, "use a private display without an existing assistant window"
    argv = app_command(source, "assistant_desktop.py", "--port", str(port))
    with process(argv, cwd=fixture, env=env, log=fixture / f"desktop-{generation}.log") as child:
        def mapped():
            assert child.poll() is None, "standalone desktop CLI exited before a window mapped"
            new = drawn_windows() - before
            if len(new) != 1:
                return None
            result = subprocess.run(["xwininfo", "-id", next(iter(new))], check=True, timeout=3,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            return True if "Map State: IsViewable" in result.stdout else None

        assert until(mapped, "standalone desktop CLI did not map a native X11 window")
        # End this specific child only. The harness does not click a desktop
        # UI, send X events or depend on a window manager in bare Xvfb.
        end_process(child)
        until(lambda: True if drawn_windows() == before else None, "desktop window was not removed")
    assert call(port)["model_enabled"] is False, "stopping the separate desktop also stopped the service"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def extract(archive, destination):
    destination.mkdir()
    with tarfile.open(archive, "r:*") as source:
        source.extractall(destination, filter="data")
    assert (destination / "server.py").is_file() and (destination / "assistant_desktop.py").is_file()
    assert not (destination / ".git").exists(), "not a clean source distribution"
    assert not tuple(destination.rglob("*.sqlite")), "source archive contains a database"


def history(port, thread):
    return [row["text"] for row in call(port, API + "/threads/" + thread)["messages"] if row["role"] == "user"]


def turn(port, thread, text):
    result = call(port, API + "/threads/" + thread + "/turns", {"id": str(uuid4()), "text": text})
    assert result["turn"]["state"] == "complete"


def verify(old_archive, new_archive, fixture):
    old, new = fixture / "Earlier source", fixture / "Candidate source"
    state, backup = fixture / "独立的数据目录", fixture / "恢复副本"
    extract(old_archive, old)
    extract(new_archive, new)
    state.mkdir(mode=0o700)
    fake_home = fixture / "Home fixture"
    fake_home.mkdir()
    env = dict(os.environ, HOME=str(fake_home), XDG_DATA_HOME=str(fake_home / "share"),
               XDG_CONFIG_HOME=str(fake_home / "config"), PYTHONNOUSERSITE="1", PYTHONUTF8="1")
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        env.pop(key, None)
    db = state / "assistant.sqlite"
    owner_file = state / "Unrelated owner fixture.txt"
    owner_bytes = b"Synthetic owner data; do not change.\n"
    owner_file.write_bytes(owner_bytes)

    with backend(old, db, fixture, 1, env) as port:
        check_desktop_cli(old, port, fixture, 1, env)
        assert call(port)["threads"] == []
        thread = call(port, API + "/threads", {"title": TITLE})["id"]
        turn(port, thread, OLD)
        item = call(port, API + "/followups", FOLLOW)
        assert history(port, thread) == [OLD]
        # A competing version must not disturb the running owner's DB.
        blocked = subprocess.run(app_command(new, "server.py", "--db", str(db), "--port", "0"),
                                 cwd=fixture, env=env, capture_output=True, text=True, timeout=6)
        assert blocked.returncode == 1 and "该数据库正被另一服务占用" in blocked.stderr
        assert history(port, thread) == [OLD]

    before = digest(db)
    shutil.copytree(state, backup)
    assert digest(backup / db.name) == before and (backup / owner_file.name).read_bytes() == owner_bytes
    old.rename(fixture / "Retired source")
    assert not old.exists() and db.is_file()

    with backend(new, db, fixture, 2, env) as port:
        check_desktop_cli(new, port, fixture, 2, env)
        view = call(port)
        assert [row["id"] for row in view["threads"]] == [thread]
        assert view["followups"] == [item] and history(port, thread) == [OLD]
        turn(port, thread, NEW)
        assert history(port, thread) == [OLD, NEW]

    assert digest(backup / db.name) == before, "upgrade unexpectedly changed the detached backup"
    with backend(new, backup / db.name, fixture, 3, env) as port:
        assert history(port, thread) == [OLD] and call(port)["followups"] == [item]

    # Read-only integrity after both stops; no fixture opens a live app DB.
    for path in (db, backup / db.name):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as check:
            assert check.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert owner_file.read_bytes() == (backup / owner_file.name).read_bytes() == owner_bytes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("earlier", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    args.earlier = args.earlier.resolve(strict=True)
    args.candidate = args.candidate.resolve(strict=True)
    assert sys.platform == "linux" and os.environ.get("DISPLAY") and shutil.which("xwininfo"), (
        "Run on Linux under a disposable X11 display with xwininfo"
    )
    old_hash, new_hash = digest(args.earlier), digest(args.candidate)
    assert old_hash != new_hash, "need two different clean source snapshots"
    with tempfile.TemporaryDirectory(prefix="dot-unix-source-upgrade-") as tmp:
        verify(args.earlier, args.candidate, Path(tmp).resolve())
    print(f"PASS: real Linux X11 Desktop CLI twice; foreground stop; stable data path; "
          f"owner collision refused; upgrade and detached backup restored. "
          f"Archives SHA-256: {old_hash} -> {new_hash}.")
