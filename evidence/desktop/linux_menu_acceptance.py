"""Launch the installed .desktop via Gio, as an unprivileged isolated Linux user.

The existing profile is seeded by the actual packaged binary, not by editing
SQLite. This checks application-ID resolution and zero-argument startup, not
a desktop shell's menu rendering, first-run consent, or a target device.
"""
from contextlib import closing, contextmanager
import ctypes as c
from http.client import HTTPException
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
from tempfile import TemporaryDirectory

# The hosted job mounts these two helpers read-only without the checkout.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frozen_unix_acceptance as qa


EXE = Path("/opt/dottttt/Dottttt")
ENTRY = Path("/usr/share/applications/dottttt.desktop")
PORT = 8765


@contextmanager
def menu_process():
    # Use the application-manager API to retain the exact child PID. A plain
    # "gio launch" success proves neither the actual process nor its window.
    gio = c.CDLL("libgio-2.0.so.0")
    ptr, string, integer = c.c_void_p, c.c_char_p, c.c_int
    callback = c.CFUNCTYPE(None, ptr, integer, ptr)

    def api(name, result, *args):
        fn = getattr(gio, name)
        fn.restype, fn.argtypes = result, args
        return fn

    launch = api("g_desktop_app_info_launch_uris_as_manager", integer,
                 ptr, ptr, ptr, integer, ptr, ptr, callback, ptr, ptr)
    info = api("g_desktop_app_info_new", ptr, string)(os.fsencode(ENTRY.name))
    qa.require(info, "Gio cannot resolve the installed application ID")
    children = []
    try:
        qa.require(api("g_desktop_app_info_get_filename", string, ptr)(info) == os.fsencode(ENTRY)
                   and api("g_app_info_should_show", integer, ptr)(info)
                   and api("g_app_info_get_commandline", string, ptr)(info) == os.fsencode(EXE),
                   "wrong, hidden or overridden desktop entry")
        remember = callback(lambda app, pid, data: children.append(pid))
        # G_SPAWN_DO_NOT_REAP_CHILD: waitpid owns cleanup, even on a failed check.
        ok = launch(info, None, None, 2, None, None, remember, None, None)
        qa.require(ok and len(children) == 1 and children[0] > 1, "expected one Gio child")
        yield children[0]
    finally:
        api("g_object_unref", None, ptr)(info)
        for pid in children:
            if pid > 1 and os.waitpid(pid, os.WNOHANG)[0] == 0:
                os.kill(pid, signal.SIGTERM)

                def stopped():
                    child, status = os.waitpid(pid, os.WNOHANG)
                    return (child, status) if child else None

                try:
                    _, status = qa.await_condition(stopped, "Gio child to exit", 10)
                except RuntimeError:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                    raise
                qa.require(os.waitstatus_to_exitcode(status) in (0, 128 + signal.SIGTERM),
                           "menu process did not stop cleanly")


def exercise(root):
    env = qa.display(qa.isolated_environment(root))
    home = Path(env["HOME"])
    db = home / ".local/share/dottttt/assistant.sqlite"
    db.parent.mkdir(mode=0o700, parents=True)
    qa.require(qa.no_listener(PORT), "default port already taken")
    port = qa.free_port()
    with qa.application(EXE, root, env, db, port, "seed"):
        thread = qa.request(port, qa.BASE + "/threads", {"title": qa.TITLE})["id"]
        route = qa.BASE + "/threads/" + thread
        qa.request(port, route, {"text": qa.FIRST})
        messages = qa.request(port, route)["messages"]
        qa.require(qa.user_text(port, route) == [qa.FIRST], "seed conversation missing")

    # A fresh private HOME and no inherited desktop session or credentials.
    # Do not let a missing session bus start a desktop-wide bus via X11.
    unavailable = "unix:path=" + env["XDG_RUNTIME_DIR"] + "/no-bus"
    env.update(XDG_DATA_DIRS="/usr/share", GIO_USE_VFS="local",
               DBUS_SESSION_BUS_ADDRESS=unavailable, DBUS_SYSTEM_BUS_ADDRESS=unavailable)
    os.environ.clear()
    os.environ.update(env)
    identity = db.stat()
    with menu_process() as pid:
        proc = Path("/proc") / str(pid)

        def ready():
            qa.require(not os.waitid(os.P_PID, pid, os.WNOHANG | os.WEXITED | os.WNOWAIT),
                       "Gio child exited before readiness")
            if not qa.x11_visible(env, pid):
                return False
            qa.require(proc.stat().st_uid == os.geteuid() and (proc / "exe").samefile(EXE)
                       and (proc / "cmdline").read_bytes() == os.fsencode(EXE) + b"\0",
                       "wrong executable, owner or launch arguments")
            launch_env = set((proc / "environ").read_bytes().split(b"\0"))
            qa.require({os.fsencode(f"HOME={home}"), os.fsencode(f"GIO_LAUNCHED_DESKTOP_FILE={ENTRY}"),
                        f"GIO_LAUNCHED_DESKTOP_FILE_PID={pid}".encode()} <= launch_env,
                       "Gio launch identity missing")
            listeners = qa.listeners(pid, env, allow_empty=True)
            if not listeners:
                return False
            qa.require(listeners == [f"127.0.0.1:{PORT}"], "unexpected menu TCP listener")
            try:
                return qa.request(PORT, qa.BASE)
            except (OSError, HTTPException):
                return False

        state = qa.await_condition(ready, "offline desktop entry with visible X11 and default port", 42)
        qa.require(state.get("model_enabled") is False
                   and [item["id"] for item in state["threads"]] == [thread]
                   and qa.request(PORT, route)["messages"] == messages, "wrong model or workspace")
        qa.request(PORT, route, {"text": qa.SECOND})
        qa.require(qa.user_text(PORT, route) == [qa.FIRST, qa.SECOND], "menu continuation failed")

    qa.require(qa.no_listener(PORT) and os.path.samestat(identity, db.stat()),
               "menu left a listener or replaced the database")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as verify:
        rows = verify.execute("SELECT text FROM assistant_messages WHERE thread_id=? "
                              "AND role='user' ORDER BY rowid", (thread,)).fetchall()
        qa.require(rows == [(qa.FIRST,), (qa.SECOND,)]
                   and verify.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                   "menu continuation was not durable")


if __name__ == "__main__":
    qa.require(sys.platform == "linux" and os.geteuid() != 0, "unprivileged Linux fixture required")
    qa.loopback_only_linux()
    with TemporaryDirectory(prefix="dottttt-menu-", dir=Path.home().resolve(strict=True)) as folder:
        exercise(Path(folder))
    print(json.dumps({"desktop_id": ENTRY.name, "launcher": "Gio", "arguments": 0,
                      "default_workspace_messages": 2, "model": False, "window": "visible private X11"}))
