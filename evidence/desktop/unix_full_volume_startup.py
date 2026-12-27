"""Private Linux full-volume witness for the ordinary Unix/frozen launch path.

Only run inside a new isolated mount and loopback-only network namespace with
a private /tmp tmpfs and private graphical fixture. Never on a user volume.
Run in a separate deadline-bounded process; this script is not CI discovery,
a packaged entry point, a repair tool, or a way to free a real drive.
"""
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def private_tmp():
    parent = os.environ.get("DOT_TEST_PARENT_MNTNS", "")
    require(sys.platform == "linux" and re.fullmatch(r"mnt:\[\d+\]", parent)
            and parent != os.readlink("/proc/self/ns/mnt"), "new mount namespace required")
    fd = os.open("/tmp", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = Path(f"/proc/self/fdinfo/{fd}").read_text()
        match = re.search(r"^mnt_id:\s*(\d+)$", info, re.M)
        require(match, "private tmpfs mount identity required")
        for row in Path("/proc/self/mountinfo").read_text().splitlines():
            left, sep, right = row.partition(" - ")
            fields = left.split()
            if sep and fields[0] == match[1]:
                require(fields[4] == "/tmp" and right.split()[0] == "tmpfs"
                        and not any(x.startswith(("shared:", "master:")) for x in fields[6:]),
                        "private nonshared /tmp tmpfs required")
                return
        raise AssertionError("private /tmp mount not found")
    finally:
        os.close(fd)


def main():
    private_tmp()
    workspace = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(workspace))
    from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
    from assistant_store import AssistantStore
    import server
    import unix_frozen_entry
    import unix_launcher
    from unittest.mock import patch

    loopback_only_linux()
    require(os.environ.get("DISPLAY"), "private real Tk display required")
    os.umask(0o077)
    with TemporaryDirectory(dir="/tmp", prefix="pa-full-volume-") as folder:
        root = Path(folder)
        subprocess.run(["/usr/bin/mount", "-t", "tmpfs", "-o",
                        "size=1024k,mode=0700,nosuid,nodev,noexec", "tmpfs", str(root)],
                       check=True, timeout=5)
        try:
            space = os.statvfs(root)
            require(space.f_frsize * space.f_blocks == 1024 * 1024, "exact bounded synthetic volume required")
            db = root / "assistant.sqlite"
            with closing(AssistantStore(db)) as store:
                original_thread = store.new_thread("retained synthetic conversation")["id"]
            before = db.read_bytes()
            with closing(socket.socket()) as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            space = os.statvfs(root)
            filler = root / "synthetic-filler"
            with open(filler, "xb", buffering=0) as file:
                for _ in range(space.f_bavail):
                    require(file.write(b"x" * space.f_frsize) == space.f_frsize, "incomplete fixture fill")
            require(os.statvfs(root).f_bavail == 0, "real volume exhaustion required")
            observations = []
            actual_serve = server.serve

            def observe(*args, **kwargs):
                # Actual service/socket/SQLite, no injected failure. Capture
                # the primary native code even if the old lease masks it.
                try:
                    return actual_serve(*args, **kwargs)
                except BaseException as exc:
                    cause = exc if isinstance(exc, sqlite3.Error) else exc.__context__
                    observations.append((type(exc), getattr(cause, "sqlite_errorcode", None)))
                    raise

            out, err = StringIO(), StringIO()
            with patch.object(server, "serve", side_effect=observe), redirect_stdout(out), redirect_stderr(err):
                result = unix_frozen_entry.main(["--db", str(db), "--port", str(port)])
            require(result == 1 and observations and observations[0][1] == sqlite3.SQLITE_FULL,
                    "actual FULL and failed ordinary startup required")
            with closing(socket.socket()) as after:
                after.bind(("127.0.0.1", port))
            require(db.read_bytes() == before, "original database bytes changed")
            # Free only our synthetic filler, never the failed service-lock.
            filler.unlink()
            recovering = unix_launcher._OwnedService(db, port, actual_serve, server.LoopbackPortUnavailable)
            recovering.worker.start()
            require(recovering.available.wait(8) and recovering.server and not recovering.finished.is_set(),
                    "actual same-workspace ordinary restart did not become ready")
            try:
                rows = recovering.server.assistant.store.threads()
                require(any(row["id"] == original_thread for row in rows), "original thread not retained")
            finally:
                recovering.close()
            require(recovering.finished.is_set() and not recovering.worker.is_alive(),
                    "reopened service did not close")
            require(unix_launcher._WORKSPACE_STORAGE in err.getvalue() and
                    unix_launcher._WORKSPACE_LOCKED not in err.getvalue() and
                    str(root) not in err.getvalue(),
                    "actual full volume was misreported instead of safe storage guidance")
            require(observations == [(sqlite3.OperationalError, sqlite3.SQLITE_FULL)],
                    "lease masked the precise SQLite FULL error")
            print("Actual SQLite FULL: failed launch; no listener; exact prior DB; same-thread restart; storage advice.")
        finally:
            subprocess.run(["/usr/bin/umount", str(root)], check=True, timeout=5)


if __name__ == "__main__":
    main()
