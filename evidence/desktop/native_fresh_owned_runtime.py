"""Dormant source acceptance for one genuine disposable Windows profile."""
from contextlib import ExitStack, closing
import ctypes
import json
import os
from pathlib import Path
import platform
from queue import Empty, Queue
import re
import sqlite3
import stat
import subprocess
import sys
from tempfile import gettempdir
from threading import Thread, current_thread, enumerate as threads
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(_ROOT))

from assistant_desktop import AssistantAPI
from evidence.desktop import windows_target_preflight as preflight
from mobile_windows_app_preflight import _AppNative
from mobile_windows_private_acl import _INVALID_HANDLE
from mobile_windows_private_workspace import _APP, _LEASE, _held_creation_parent
from ordinary_shutdown_ui import OrdinaryShutdownState as State
from windows.installed_fresh_workspace_acceptance import _confirm_fresh_facts, _facts, _lease_busy, _require_closed_files
from windows.native_profile_installer_baseline import _actual_profile, _require_unoccupied, _same_profile
import windows_ordinary_fresh_storage as storage
import windows_ordinary_owned_runtime as runtime


_PARENT = "bb8a69ba190b94ca9f4723ecb089bdf6f9805424"
_REPO = "timi233/dottttt"
_REF = "refs/heads/feat/dot-benchmark"
_JOB = "native_fresh_ordinary_runtime"
_SUBJECT = "Run genuine native fresh ordinary runtime once"
_WORKFLOW = ".github/workflows/native-fresh-owned-runtime-once-bb8a69b.yml"
_DELTA = {
    _WORKFLOW, "evidence/desktop/native_fresh_owned_runtime.py",
    "evidence/desktop/NATIVE_FRESH_ORDINARY_RUNTIME.md", "test_native_fresh_owned_runtime.py",
}
_STAGE = re.compile(r"\.ordinary-unpublished-[a-f0-9]{32}\Z")
_ID = re.compile(r"[a-f0-9]{32}\Z")
_COMMIT = re.compile(r"[a-f0-9]{40}\Z")
_NAMES = (_LEASE, _APP, _APP, _APP, _APP)
_ALERTS = "/api/assistant"
_TITLE = "Synthetic native fresh ordinary conversation"
_CODES = {"admission", "profile", "protected_parent", "first_sql_order", "preopen_custody",
          "startup", "live_lease", "receipt", "retirement", "protected_close", "closed_pair", "unexpected"}


class Refusal(ValueError):
    pass


def _need(value, code):
    if not value:
        raise Refusal(code)


def _matches_event(event, commit):
    if not isinstance(event, dict) or not _COMMIT.fullmatch(commit) or commit == _PARENT:
        return False
    if (event.get("ref"), event.get("before"), event.get("after")) != (_REF, _PARENT, commit):
        return False
    if any(event.get(field) is not False for field in ("created", "deleted", "forced")):
        return False
    repo, head, commits = (event.get(field) for field in ("repository", "head_commit", "commits"))
    if not (isinstance(repo, dict) and repo.get("full_name") == _REPO
            and isinstance(head, dict) and head.get("id") == commit
            and isinstance(commits, list) and len(commits) == 1 and isinstance(commits[0], dict)):
        return False
    message = head.get("message")
    return (type(message) is str and message.splitlines()[:1] == [_SUBJECT]
            and commits[0].get("id") == commit and commits[0].get("message") == message)


def _admit(commit):
    _need(os.name == "nt" and platform.machine().lower() in ("amd64", "x86_64")
          and not sys.flags.optimize and sys.flags.isolated and sys.flags.no_site
          and sys.dont_write_bytecode and bool(_COMMIT.fullmatch(commit)), "admission")
    required = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64", "GITHUB_REPOSITORY": _REPO,
                "GITHUB_REF": _REF, "GITHUB_SHA": commit, "GITHUB_JOB": _JOB,
                "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "push",
                "GITHUB_WORKFLOW_REF": f"{_REPO}/{_WORKFLOW}@{_REF}"}
    _need(all(os.environ.get(name) == value for name, value in required.items()), "admission")
    version = sys.getwindowsversion()
    _need(version.product_type == 3 and version.build == 26100
          and Path(os.environ.get("GITHUB_WORKSPACE", "")) == _ROOT, "admission")
    temp = preflight.fixed_windows_path(os.environ.get("RUNNER_TEMP", ""))
    event_path = preflight.fixed_windows_path(os.environ.get("GITHUB_EVENT_PATH", ""))
    _need(preflight.local_directory(temp) and Path(gettempdir()).resolve(strict=True) == temp.resolve(strict=True)
          and event_path.is_relative_to(temp), "admission")
    info = preflight.safe_paths(event_path)
    _need(stat.S_ISREG(info.st_mode) and 1 <= info.st_size <= 1024 * 1024, "admission")
    _need(_matches_event(json.loads(event_path.read_bytes()), commit), "admission")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=_ROOT, text=True,
                                       stderr=subprocess.DEVNULL, timeout=15).splitlines()

    _need(git("rev-list", "--parents", "-n", "1", "HEAD") == [f"{commit} {_PARENT}"]
          and git("show", "-s", "--format=%s", "HEAD") == [_SUBJECT]
          and set(git("diff", "--name-only", "--no-renames", _PARENT, commit)) == _DELTA
          and not git("status", "--porcelain=v1", "--untracked-files=normal"), "admission")


def _native_profile():
    native = _AppNative()
    try:
        profile = _actual_profile(native)
        _require_unoccupied(profile)
        _need(preflight.current_process_context() in ("elevated", "interactive_non_elevated"), "profile")
    except Exception:
        raise Refusal("profile") from None
    try:
        # Same unchanged create-parent policy as the product, no ACL edits.
        with _held_creation_parent(native, profile.local, checked_close=True, create_right=4):
            pass
    except Exception:
        raise Refusal("protected_parent") from None
    return native, profile


def _no_delete(native, paths, *, present):
    for path in paths:
        # A passive access request only. No rename/delete, and success still
        # performs no file operation other than closing this probe handle.
        handle = native._open(str(path), 0x10000, 7, None, 3, 0x02200000, None)
        if handle in (None, _INVALID_HANDLE):
            _need(present and ctypes.get_last_error() == 32, "preopen_custody" if present else "protected_close")
        else:
            _need(native.close(handle), "protected_close")
            _need(not present, "preopen_custody")


def _closed(connection):
    try:
        _ = connection.in_transaction
    except sqlite3.ProgrammingError:
        return True
    return False


class _Observation:
    def __init__(self, native, profile, owner):
        self.native, self.profile, self.owner = native, profile, owner
        self.vendor = profile.vendor
        self.data = self.vendor / "data"
        self.paths = (self.data, self.data / _LEASE, self.data / _APP)
        self.sid = native.user_sid()
        self.root_facts = _facts(native, profile.local, self.sid, directory=True)
        self.opened, self.closes = [], []
        self.slot = None
        self.staged = self.final = self.listener = None
        self.original_connect = sqlite3.connect
        self.original_close = storage._checked_close
        self.original_bind = runtime._FreshOrdinaryListener.__init__
        self.phase = "first_sql_order"

    def facts(self, slot):
        rows = tuple(_facts(self.native, path, self.sid, directory=index == 0)
                     for index, path in enumerate((slot, slot / _LEASE, slot / _APP)))
        _confirm_fresh_facts(self.root_facts, rows)
        return rows

    def bind(self, instance, *args, **kwargs):
        self.original_bind(instance, *args, **kwargs)
        self.listener = instance

    def connect(self, database, *args, **kwargs):
        if current_thread() is not self.owner:
            # The controller's exact lease probe is the only extra SQL.
            _need(current_thread() is self.controller and database == self.paths[1].as_uri() + "?mode=rw"
                  and kwargs.get("uri") is True and kwargs.get("timeout") == 0, "first_sql_order")
            return self.original_connect(database, *args, **kwargs)
        index = len(self.opened)
        path = Path(database)
        _need(index < 10 and path.name == _NAMES[index % 5], "first_sql_order")
        if index in (0, 5):
            self.phase = "preopen_custody"
            self._preopen(path.parent, index)
            self.phase = "first_sql_order"
        _need(path.parent == (self.slot if index < 5 else self.data), "first_sql_order")
        conn = self.original_connect(database, *args, **kwargs)
        self.opened.append(conn)
        return conn

    def _preopen(self, slot, index):
        listener = self.listener
        _need(listener is not None and listener.socket is listener._listening_socket
              and listener.socket.getsockname() == ("127.0.0.1", listener.server_port),
              "first_sql_order")
        if index == 0:
            _need(slot.parent == self.vendor and bool(_STAGE.fullmatch(slot.name))
                  and not preflight.is_present(self.data), "first_sql_order")
            _need((slot / _APP).stat().st_size == (slot / _LEASE).stat().st_size == 0, "preopen_custody")
            self.slot, self.staged = slot, self.facts(slot)
        else:
            _need(slot == self.data and all(_closed(conn) for conn in self.opened), "first_sql_order")
            _need((slot / _APP).stat().st_size > 0, "preopen_custody")
            self.final = self.facts(slot)
            _need(self.final == self.staged, "preopen_custody")
        # The observation's temporary ACL handles are closed before these
        # passive sharing checks and before the real SQLite connection.
        _no_delete(self.native, (slot, slot / _LEASE, slot / _APP), present=True)

    def close(self, api, handle):
        observed = None
        try:
            if self.final is not None:
                name = api.final(handle)
                for index, path in enumerate(self.paths):
                    if name == "\\\\?\\" + str(path):
                        active_close = (self.listener._shutdown.state() in (State.WAITING, State.CUSTODY_RETAINED)
                                        and self.listener.socket.fileno() >= 0)
                        observed = (index, len(self.opened) == 10 and all(_closed(c) for c in self.opened),
                                    api.identity(handle) == self.final[index].identity,
                                    current_thread() is self.owner, active_close)
                        break
        finally:
            self.original_close(api, handle)
        if observed is not None:
            self.closes.append(observed)

    def attach(self, stack):
        self.controller = current_thread()
        observer = self

        def bind(listener, *args, **kwargs):
            observer.bind(listener, *args, **kwargs)

        stack.enter_context(patch.object(runtime._FreshOrdinaryListener, "__init__", bind))
        stack.enter_context(patch.object(storage, "_checked_close", self.close))
        stack.enter_context(patch.object(sqlite3, "connect", self.connect))


def _receipt(port):
    api = AssistantAPI(port)
    config = api.request("/api/config")
    _need(config.get("mode") == "offline" and config.get("model") is None, "receipt")
    first = api.request(_ALERTS)
    _need(first.get("threads") == [] and first.get("model_enabled") is False, "receipt")
    sent = api.request(_ALERTS + "/threads", {"title": _TITLE})
    key, created = sent.get("id"), sent.get("created_at")
    _need(type(key) is str and bool(_ID.fullmatch(key)) and type(created) is str and bool(created)
          and sent == {"id": key, "title": _TITLE, "created_at": created}, "receipt")
    _need(api.request(_ALERTS).get("threads") == [sent]
          and api.request(_ALERTS + "/threads/" + key) == {"messages": []}, "receipt")
    return key, _TITLE, created


def _run(native, profile):
    agent = runtime.WindowsFreshOrdinaryRuntime(confirmed=True)
    seen = _Observation(native, profile, agent._thread)
    ready = Queue(maxsize=1)

    def start():
        try:
            ready.put_nowait(agent.start())
        except Exception:
            ready.put_nowait(None)

    starter = Thread(target=start, daemon=True)
    previous_threads = set(threads())
    _same_profile(profile, native)
    _require_unoccupied(profile)
    with ExitStack() as stack:
        seen.attach(stack)
        starter.start()
        try:
            try:
                port = ready.get(timeout=25)
            except Empty:
                raise Refusal(seen.phase) from None
            _need(type(port) is int and agent.signal is not None, seen.phase)
            _need(agent.signal._matches_loopback_port(port) and seen.listener.server_port == port
                  and len(seen.opened) == 10 and seen.final is not None, "startup")
            reminder = [t for t in threads() if t not in previous_threads
                        and t.name == "owned-fresh-ordinary-reminders"]
            worker = seen.listener.workbench.worker
            _need(len(reminder) == 1 and worker.is_alive() and worker not in previous_threads, "startup")
            _no_delete(native, seen.paths, present=True)
            _need(_lease_busy(seen.paths[1]), "live_lease")
            receipt = _receipt(port)
        finally:
            agent.request_close()
            starter.join(8)
            if agent._thread.ident is not None:
                agent._thread.join(15)
    _need(not starter.is_alive() and not agent._thread.is_alive() and not worker.is_alive()
          and not reminder[0].is_alive() and agent.signal.state() is State.CLOSED
          and seen.listener.socket.fileno() == -1, "retirement")
    _need(seen.closes == [(i, True, True, True, True) for i in (2, 1, 0)], "protected_close")
    _no_delete(native, seen.paths, present=False)
    _need(not _lease_busy(seen.paths[1]) and seen.facts(seen.data) == seen.final, "closed_pair")
    _require_closed_files(seen.data, seen.paths[2], seen.paths[1])
    with closing(sqlite3.connect(seen.paths[2].as_uri() + "?mode=ro", uri=True, timeout=0)) as read:
        _need(read.execute("SELECT id,title,created_at FROM assistant_threads LIMIT 2").fetchall() == [receipt]
              and read.execute("SELECT count(*) FROM assistant_messages").fetchone() == (0,), "receipt")


def main(argv=None):
    parser = preflight.PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--preflight-only", action="store_true")
    opts = parser.parse_args(argv)
    base = {"installed": False, "standard_user": False, "restart_custody": False,
            "phone": False, "release_ready": False}
    try:
        _admit(opts.commit)
        native, profile = _native_profile()
        if not opts.preflight_only:
            _run(native, profile)
    except Exception as exc:
        code = exc.args[0] if type(exc) is Refusal and len(exc.args) == 1 else "unexpected"
        print(json.dumps({"result": "blocked", "stage": code if type(code) is str and code in _CODES else "unexpected",
                          "same_call_workspace_custody": False, **base}), flush=True)
        return 2
    print(json.dumps({"result": "preflight_only" if opts.preflight_only else "native_fresh_source_pass",
                      "same_call_workspace_custody": not opts.preflight_only, **base}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
