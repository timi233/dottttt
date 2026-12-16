"""Disposable SQLite fencing evidence. No product import, endpoint or workspace.

--require-native is a strict CPython/Windows gate. --portable only exercises
the SQLite protocol, not Windows file sharing or a product authority path.
"""
import argparse
from contextlib import closing, contextmanager
from multiprocessing import get_context
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def denied(code, operation):
    try:
        operation()
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode == code:
            return
        raise
    raise AssertionError("expected SQLite error %d" % code)


def expect(pipe, token):
    check(pipe.poll(10) and pipe.recv_bytes(32) == token, "unexpected or missing phase")


def writer(pipe, app):
    # Workbench ownership is a separate cooperating-service lock. It is
    # not a lock against arbitrary SQLite clients opening the App itself.
    with pipe, closing(sqlite3.connect(str(app) + ".service-lock", timeout=0)) as owner:
        owner.execute("BEGIN IMMEDIATE")
        with closing(sqlite3.connect(app, timeout=0, isolation_level=None)) as db:
            check(db.execute("PRAGMA journal_mode").fetchone() == ("delete",), "not rollback DELETE")
            db.execute("CREATE TABLE assistant_threads(id TEXT PRIMARY KEY,"
                       " title TEXT NOT NULL,created_at TEXT NOT NULL)")
            db.execute("INSERT INTO assistant_threads VALUES (?, 'before', 'seed')", ("a"*32,))
            pipe.send_bytes(b"ready")
            expect(pipe, b"write")
            db.execute("BEGIN IMMEDIATE")
            check(db.execute("UPDATE assistant_threads SET title='after' WHERE id=?",
                             ("a"*32,)).rowcount == 1, "not exactly one write")
            denied(sqlite3.SQLITE_BUSY, db.commit)
            check(db.in_transaction, "lost transaction")
            pipe.send_bytes(b"blocked")
            expect(pipe, b"released")
            db.commit()  # Same synthetic transaction; do not re-execute the UPDATE.
            check(db.total_changes == 2, "unexpected changes")
    # Report success only through the process exit after closing both files.


def share_probe(app, share, blocked):
    """Probe only the held opens of the disposable main DB, not past I/O."""
    import ctypes as c
    from ctypes import wintypes as w

    dll = c.WinDLL("kernel32", use_last_error=True)
    create = dll.CreateFileW
    create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    create.restype = w.HANDLE
    close = dll.CloseHandle
    close.argtypes = (w.HANDLE,)
    close.restype = w.BOOL
    # GENERIC_READ, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL. Never open for write.
    handle = create(str(app), 0x80000000, share, None, 3, 0x80, None)
    if handle == w.HANDLE(-1).value:
        error = c.get_last_error()
        if blocked and error == 32:  # ERROR_SHARING_VIOLATION, not access denied
            return
        raise c.WinError(error)
    if not close(handle):
        raise c.WinError(c.get_last_error())
    check(not blocked, "missing expected share conflict")


@contextmanager
def coordinator(paths):
    # mobile_enrolled_pairing._tx SQL shape; fresh connection per reservation.
    with closing(sqlite3.connect(paths["main"].as_uri() + "?mode=rw", uri=True,
                                 timeout=0, isolation_level=None)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        for name in ("handset", "desktop", "app"):
            mode = "ro" if name == "app" else "rw"
            db.execute("ATTACH DATABASE ? AS " + name, (paths[name].as_uri() + "?mode=" + mode,))
        check({n: p for _, n, p in db.execute("PRAGMA database_list")} ==
              {n: str(p) for n, p in paths.items()}, "changed database identity")
        check(db.execute("PRAGMA app.journal_mode").fetchone() == ("delete",), "unexpected journal")
        db.execute("BEGIN IMMEDIATE")
        yield db


def selected(db, title):
    rows = db.execute("""SELECT rowid, created_at, title FROM app.assistant_threads
                        WHERE id=? AND length(title) BETWEEN 1 AND 256
                        AND length(created_at) BETWEEN 1 AND 64""", ("a"*32,)).fetchall()
    check(rows == [(1, "seed", title)], "unexpected selected row")


def run(root, native):
    app = root / "App # %23 \u6d4b.sqlite"
    paths = {name: root / (name + ".sqlite") for name in ("main", "handset", "desktop")}
    for path in paths.values():
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE receipt(v INTEGER)")
    paths["app"] = app
    service = Path(str(app) + ".service-lock")
    journal = Path(str(app) + "-journal")
    files = set(paths.values()) | {service}
    ctx = get_context("spawn")
    parent, child = ctx.Pipe()
    worker = ctx.Process(target=writer, args=(child, app))
    with parent, child:
        worker.start()
        child.close()
        try:
            expect(parent, b"ready")
            # A brand-new, empty service-lock database may itself acquire a
            # rollback journal at BEGIN. It is not an App database sidecar.
            live = set(root.iterdir())
            check(live == files or live == files | {Path(str(service) + "-journal")},
                  "unexpected startup files")
            if native:
                share_probe(app, 1, True)  # FILE_SHARE_READ conflicts with live writer.
            with closing(sqlite3.connect(service, timeout=0)) as rival:
                denied(sqlite3.SQLITE_BUSY, lambda: rival.execute("BEGIN IMMEDIATE"))
            before = app.read_bytes()
            with coordinator(paths) as db:
                check(db.execute("PRAGMA query_only").fetchone() == (0,), "wrong phase")
                selected(db, "before")
                denied(sqlite3.SQLITE_READONLY,
                       lambda: db.execute("UPDATE app.assistant_threads SET title='forbidden'"))
                db.execute("INSERT INTO main.receipt VALUES (1)")
                check(db.in_transaction and db.total_changes == 1, "unexpected parent changes")
                db.commit()
            check(app.read_bytes() == before and set(root.iterdir()) == live, "parent residue")
            with coordinator(paths) as db:
                db.execute("PRAGMA query_only=ON")
                check(db.execute("PRAGMA query_only").fetchone() == (1,), "no release fence")
                denied(sqlite3.SQLITE_READONLY, lambda: db.execute("INSERT INTO main.receipt VALUES (2)"))
                check(db.execute("SELECT v FROM main.receipt").fetchall() == [(1,)], "main changed")
                selected(db, "before")
                parent.send_bytes(b"write")
                expect(parent, b"blocked")
                check(set(root.iterdir()) == live | {journal} and journal.stat().st_size > 0,
                      "expected only writer rollback journal")
                selected(db, "before")
                check(db.in_transaction and not db.total_changes, "lost read fence")
                db.rollback()
                parent.send_bytes(b"released")
                worker.join(10)
                check(worker.exitcode == 0, "writer did not commit cleanly")
                # The same held attachment must not cache a stale immutable view.
                db.execute("BEGIN")
                selected(db, "after")
                if native:
                    share_probe(app, 0, True)   # The reader really holds the file.
                    share_probe(app, 1, False)  # No conflicting writer remains.
                db.rollback()
        finally:
            parent.close()
            worker.join(1)  # Let an unsuccessful writer report the failing check.
            if worker.is_alive():
                worker.kill()
                worker.join(5)
            worker.close()
    if native:
        share_probe(app, 0, False)  # Exclusive open restored after reader close.
    with closing(sqlite3.connect(service, timeout=0)) as rival:
        rival.execute("BEGIN IMMEDIATE")
        rival.rollback()
    with coordinator(paths) as db:
        selected(db, "after")
        db.rollback()
    check(set(root.iterdir()) == files, "unexpected sidecar after close")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--require-native", action="store_true")
    mode.add_argument("--portable", action="store_true")
    args = cli.parse_args()
    if args.require_native and not (sys.platform == "win32" and os.name == "nt"
                                   and sys.implementation.name == "cpython"):
        cli.error("native Windows CPython required; no portable fallback")
    with TemporaryDirectory(prefix="pa-sqlite-") as directory:
        run(Path(directory).resolve(strict=True), args.require_native)
    print("PASS", "Windows share probes +" if args.require_native else "portable only:",
          "SQLite", sqlite3.sqlite_version, "DELETE, service lock, ro attachment, busy, release")
