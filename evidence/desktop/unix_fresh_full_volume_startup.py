"""Fresh-only actual launcher witness: no stranded lock on exactly full storage.

Run in a deadline-bounded process inside a new isolated mount and loopback
network namespace, private /tmp tmpfs and real private X11/Tk fixture. Never on
a user volume. No previous workspace or sidecar is used.
"""
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch


def main():
    workspace = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(workspace))
    from evidence.desktop.unix_full_volume_startup import private_tmp, require
    private_tmp()
    from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
    from test_unix_frozen_dialogs import NativeLaunchDialog
    import unix_frozen_dialogs as dialogs
    import unix_frozen_entry as entry
    import unix_launcher
    import server

    loopback_only_linux()
    require(os.environ.get("DISPLAY"), "private real Tk display required")
    os.umask(0o077)
    with TemporaryDirectory(dir="/tmp", prefix="pa-fresh-full-") as folder:
        root = Path(folder)
        subprocess.run(["/usr/bin/mount", "-t", "tmpfs", "-o",
                        "size=1024k,mode=0700,nosuid,nodev,noexec", "tmpfs", str(root)],
                       check=True, timeout=5)
        try:
            space = os.statvfs(root)
            require(space.f_frsize * space.f_blocks == 1024 * 1024, "exact bounded private volume required")
            db = root / ".local/share/dottttt/assistant.sqlite"
            db.parent.mkdir(parents=True, mode=0o700)
            require(not list(db.parent.iterdir()), "fresh fixture must contain no data or lock")
            filler = root / "synthetic-filler"
            space = os.statvfs(root)
            with open(filler, "xb", buffering=0) as file:
                for _ in range(space.f_bavail):
                    require(file.write(b"x" * space.f_frsize) == space.f_frsize, "incomplete fixture fill")
            require(os.statvfs(root).f_bavail == 0, "real volume exhaustion required")

            with closing(socket.socket()) as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]

            confirms, errors, opened, serve_codes, callback_errors = [], [], [], [], []
            actual_window = unix_launcher._window
            actual_serve = server.serve
            qa = NativeLaunchDialog()

            def confirm(path):
                require(path == db, "unexpected default workspace")
                def choose(window, widgets):
                    by_name = {w.winfo_name(): w for w in widgets}
                    reader = by_name.get("workspace_path") or by_name["launch_details"]
                    require(str(db) in reader.get("1.0", "end-1c"), "complete path not shown")
                    confirms.append("visible exact path")
                    create = by_name["create"]
                    create.focus_force()
                    window.event_generate("<Return>")
                return qa.drive(lambda: dialogs.confirm_new_workspace(path), choose)

            def alert(kind, **options):
                def dismiss(window, widgets):
                    require(window.title().startswith(dialogs._ERROR_TEXT[kind][0]), "wrong launch error")
                    errors.append(kind)
                    next(w for w in widgets if w.winfo_name() == "cancel").invoke()
                return qa.drive(lambda: dialogs.show_startup_error(kind, **options), dismiss)

            def serve(*args, **kwargs):
                try:
                    return actual_serve(*args, **kwargs)
                except sqlite3.Error as exc:
                    serve_codes.append(exc.sqlite_errorcode)
                    raise

            def window(real, *args, **kwargs):
                app = actual_window(real, *args, **kwargs)
                deadline = monotonic() + 3.0
                def visible(again):
                    try:
                        if not real.winfo_viewable() and monotonic() < deadline:
                            real.after(20, again, again)
                            return
                        require(real.winfo_viewable() and db.is_file(), "new native workspace did not become visible")
                        opened.append(True)
                        real.tk.call(real.protocol("WM_DELETE_WINDOW"))
                    except BaseException as exc:
                        callback_errors.append(exc)
                        real.quit()
                real.after(20, visible, visible)
                return app

            with patch.dict(os.environ, {"HOME": str(root)}), \
                    patch.object(entry, "_DEFAULT_PORT", port), \
                    patch.object(entry, "confirm_new_workspace", side_effect=confirm), \
                    patch.object(entry, "show_startup_error", side_effect=alert), \
                    patch.object(server, "serve", side_effect=serve), \
                    patch.object(unix_launcher, "_window", side_effect=window):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    blocked = entry.main([])
                first = tuple(sorted(p.name for p in db.parent.iterdir()))
                with closing(socket.socket()) as after:
                    after.bind(("127.0.0.1", port))
                filler.unlink()  # Only our private synthetic filler, never a lock or DB.
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    recovered = entry.main([])
            if callback_errors:
                raise callback_errors[0]
            print(f"fresh FULL: first rc={blocked}; entries={first}; retry rc={recovered}; errors={errors}; actual visible app={len(opened)}; SQLite codes={serve_codes}")
            require(blocked == 1 and not first and serve_codes == [],
                    "exact-full preflight was too late; fresh workspace or lease created")
            require(recovered == 0 and confirms == ["visible exact path"] * 2 and
                    errors == ["storage"] and opened == [True],
                    "same ordinary first-run UI could not create after space restored")
            require(db.is_file() and db.stat().st_size > 0, "no new valid workspace")
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                require(conn.execute("PRAGMA integrity_check").fetchone() == ("ok",),
                        "fresh workspace failed integrity check")
            with closing(socket.socket()) as probe:
                require(probe.connect_ex(("127.0.0.1", port)) != 0, "ordinary close left listener")
            print("Fresh actual UI: exact full refused before SQLite, no sidecar, same path explicitly created after only space restored.")
        finally:
            subprocess.run(["/usr/bin/umount", str(root)], check=True, timeout=5)


if __name__ == "__main__":
    main()
