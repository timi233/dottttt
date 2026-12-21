"""One dedicated native source review of a data-only ordinary Windows copy."""
from contextlib import ExitStack, closing, contextmanager
import errno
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

from assistant_api import OFFLINE
from assistant_desktop import AssistantAPI
from evidence.desktop import native_fresh_owned_runtime as prior
from mobile_windows_private_workspace import _APP, _LEASE
from ordinary_shutdown_ui import OrdinaryShutdownState as State
import windows_ordinary_backup as backup


_PARENT = "9020e650a17988be28006438f96468474847f8c1"
_REPO = "timi233/dottttt"
_REF = "refs/heads/feat/dot-benchmark"
_JOB = "native_ordinary_backup"
_SUBJECT = "Run genuine native ordinary backup once"
_WORKFLOW = ".github/workflows/native-ordinary-backup-once-9020e65.yml"
_DELTA = {_WORKFLOW, "evidence/desktop/native_ordinary_backup.py",
          "evidence/desktop/NATIVE_ORDINARY_BACKUP.md", "test_native_ordinary_backup.py"}
_COMMIT = re.compile(r"[a-f0-9]{40}\Z")
_STAGE = re.compile(r"\.ordinary-backup-unpublished-[a-f0-9]{32}\Z")
_TITLE = "Two synthetic ordinary conversations with the same title"
_COPY = "backup-native-source"
_PAYLOADS = ("Synthetic selected original O", "Synthetic same-title decoy D")
_CODES = {"admission", "profile", "protected_parent", "first_sql_order", "preopen_custody",
          "startup", "live_lease", "receipt", "selected_backup", "copy_connections",
          "copy_native_facts", "copy_not_proved", "retirement", "protected_close",
          "closed_pair", "copy_schema", "copy_history", "nonreplace", "unexpected"}


def _need(value, code):
    prior._need(value, code)


def _matches_event(event, commit):
    if not isinstance(event, dict) or not _COMMIT.fullmatch(commit) or commit == _PARENT:
        return False
    if (event.get("ref"), event.get("before"), event.get("after")) != (_REF, _PARENT, commit):
        return False
    if any(event.get(key) is not False for key in ("created", "deleted", "forced")):
        return False
    repo, head, commits = (event.get(key) for key in ("repository", "head_commit", "commits"))
    if not (type(repo) is dict and repo.get("full_name") == _REPO and type(head) is dict
            and head.get("id") == commit and type(commits) is list and len(commits) == 1
            and type(commits[0]) is dict):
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
    host = sys.getwindowsversion()
    _need(host.product_type == 3 and host.build == 26100
          and Path(os.environ.get("GITHUB_WORKSPACE", "")) == _ROOT, "admission")
    temp = prior.preflight.fixed_windows_path(os.environ.get("RUNNER_TEMP", ""))
    event = prior.preflight.fixed_windows_path(os.environ.get("GITHUB_EVENT_PATH", ""))
    _need(prior.preflight.local_directory(temp) and Path(gettempdir()).resolve(strict=True) == temp.resolve(strict=True)
          and event.is_relative_to(temp), "admission")
    info = prior.preflight.safe_paths(event)
    _need(stat.S_ISREG(info.st_mode) and 1 <= info.st_size <= 1024 * 1024, "admission")
    _need(_matches_event(json.loads(event.read_bytes()), commit), "admission")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=_ROOT, text=True,
                                       stderr=subprocess.DEVNULL, timeout=15).splitlines()

    _need(git("rev-list", "--parents", "-n", "1", "HEAD") == [f"{commit} {_PARENT}"]
          and git("show", "-s", "--format=%s", "HEAD") == [_SUBJECT]
          and set(git("diff", "--name-only", "--no-renames", _PARENT, commit)) == _DELTA
          and not git("status", "--porcelain=v1", "--untracked-files=normal"), "admission")


class _BackupObservation(prior._Observation):
    def __init__(self, native, profile, owner):
        super().__init__(native, profile, owner)
        self.backup = self.vendor / _COPY
        self.copy_connections = []
        self.copy_facts = []
        self.stage = None
        self.reminder = None

    def connect(self, database, *args, **kwargs):
        if current_thread() is not self.owner or len(self.opened) < 10:
            return super().connect(database, *args, **kwargs)
        expected = [self.paths[2].as_uri() + "?mode=ro"]
        if self.stage is not None:
            expected.append((self.stage / _APP).as_uri() + "?mode=rw")
        index = len(self.copy_connections)
        _need(index < len(expected) and database == expected[index] and not args
              and kwargs == {"uri": True, "timeout": 0, "isolation_level": None}, "copy_connections")
        connection = self.original_connect(database, *args, **kwargs)
        self.copy_connections.append(connection)
        return connection

    def observe_copy(self, api, folder, expected):
        _need(current_thread() is self.owner and self.reminder is not None
              and not self.reminder.is_alive() and not self.listener.workbench.worker.is_alive()
              and self.listener.workbench.owner.in_transaction, "retirement")
        drain = self.listener._request_drain
        _need(drain._sealed and drain._borrowed == 0
              and self.listener._shutdown.state() in (State.WAITING, State.CUSTODY_RETAINED), "retirement")
        facts = tuple(prior._facts(api, path, self.sid, directory=i == 0)
                      for i, path in enumerate((folder, folder / _APP)))
        _need(all(item.private and item.identity[0] == self.root_facts.identity[0] for item in facts)
              and len({item.identity for item in (*self.final, *facts)}) == 5, "copy_native_facts")
        if expected is None:
            _need(self.stage is None and not self.copy_facts and folder.parent == self.vendor
                  and bool(_STAGE.fullmatch(folder.name)) and not self.backup.exists()
                  and len(self.copy_connections) == 1 and not prior._closed(self.copy_connections[0]),
                  "copy_native_facts")
            self.stage = folder
        else:
            _need(folder == self.backup and not self.stage.exists() and self.copy_facts == [facts]
                  and len(self.copy_connections) == 2 and all(prior._closed(c) for c in self.copy_connections),
                  "copy_native_facts")
        self.copy_facts.append(facts)

    def attach(self, stack):
        super().attach(stack)
        real = backup._one_private_file

        @contextmanager
        def check(api, folder, owner, *, expected=None):
            with real(api, folder, owner, expected=expected) as observed:
                self.observe_copy(api, folder, expected)
                yield observed

        stack.enter_context(patch.object(backup, "_one_private_file", check))


def _conversation_receipts(port):
    api = AssistantAPI(port)
    config = api.request("/api/config")
    _need(config.get("mode") == "offline" and config.get("model") is None, "receipt")
    first = api.request(prior._ALERTS)
    _need(first.get("threads") == [] and first.get("model_enabled") is False, "receipt")
    receipts, histories = [], {}
    for text in _PAYLOADS:
        base = prior._ALERTS + "/threads"
        receipt = api.request(base, {"title": _TITLE})
        key, created = receipt.get("id"), receipt.get("created_at")
        _need(type(key) is str and bool(prior._ID.fullmatch(key)) and type(created) is str
              and receipt == {"id": key, "title": _TITLE, "created_at": created}, "receipt")
        path = base + "/" + key
        response = api.request(path, {"text": text})
        history = api.request(path).get("messages")
        _need(type(history) is list and len(history) == 2
              and [item["role"] for item in history] == ["user", "assistant"]
              and history[0]["text"] == text and history[1]["text"] == OFFLINE
              and all(item["thread_id"] == key and type(item["id"]) is str and prior._ID.fullmatch(item["id"])
                      and type(item["created_at"]) is str and item["created_at"] for item in history)
              and response.get("messages") == history, "receipt")
        histories[key] = [(item["id"], item["role"], item["text"], item["created_at"]) for item in history]
        receipts.append((key, _TITLE, created))
    _need(len(histories) == 2, "receipt")
    return sorted(receipts), histories


def _bytes_unchanged(paths):
    facts = []
    for path in paths:
        before = path.stat()
        _need(before.st_size <= 1024 * 1024, "closed_pair")
        body = path.read_bytes()
        after = path.stat()
        stamp = lambda item: (item.st_size, item.st_mtime_ns)
        _need(stamp(before) == stamp(after) and len(body) == after.st_size, "closed_pair")
        # Across owner close Windows may finalize a previously delayed
        # last-write timestamp. Compare bytes/size across the close; the
        # separate file-id/DACL checks prove identity and permissions.
        facts.append((after.st_size, body))
    return facts


def _verify_contents(path, receipts):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as read:
        _need({row[0] for row in read.execute("SELECT name FROM sqlite_schema WHERE type='table'")} == backup._TABLES
              and all(read.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None
                      for table in backup._MUST_BE_EMPTY), "copy_schema")
        _need(read.execute("SELECT id,title,created_at FROM assistant_threads ORDER BY id LIMIT 3").fetchall() == receipts[0]
              and read.execute("SELECT count(*) FROM assistant_messages").fetchone() == (4,), "copy_history")
        for ident, history in receipts[1].items():
            _need(read.execute("SELECT id,role,text,created_at FROM assistant_messages WHERE thread_id=? "
                               "ORDER BY rowid LIMIT 3", (ident,)).fetchall() == history, "copy_history")


def _nonreplace(native, profile):
    # Separate empty synthetic siblings, not the verified backup or app store.
    candidate, occupied = (profile.vendor / name for name in ("backup-control-source", "backup-control-occupied"))
    api = prior.storage._NativeCreation()
    with prior.storage._ordinary_vendor(api, profile.vendor, create_missing=False) as owner:
        sid, _, review = owner
        for path in (candidate, occupied):
            review()
            api.create_directory(str(path), sid)
        facts = lambda: tuple(prior._facts(native, path, sid, directory=True) for path in (candidate, occupied))
        expected = facts()
        _need(all(row.private for row in expected) and expected[0].identity != expected[1].identity,
              "nonreplace")
        try:
            # Use the production native no-replace move, never deleting from a path.
            api.publish(str(candidate), str(occupied))
        except OSError as error:
            # Ordinary access or sharing denial cannot establish a name
            # collision. Portable controls are never admitted to the native job.
            collision = (getattr(error, "winerror", None) in (80, 183) if os.name == "nt"
                         else error.errno == errno.EEXIST or isinstance(error, FileExistsError))
            _need(collision, "nonreplace")
        else:
            raise prior.Refusal("nonreplace")
        _need(facts() == expected and not any(candidate.iterdir()) and not any(occupied.iterdir()), "nonreplace")
        review()


def _run(native, profile):
    agent = prior.runtime.WindowsFreshOrdinaryRuntime(confirmed=True, enable_backup=True)
    seen = _BackupObservation(native, profile, agent._thread)
    ready = Queue(maxsize=1)

    def start():
        try:
            ready.put_nowait(agent.start())
        except Exception:
            ready.put_nowait(None)

    starter = Thread(target=start, daemon=True)
    previous_threads = set(threads())
    prior._same_profile(profile, native)
    prior._require_unoccupied(profile)
    with ExitStack() as stack:
        seen.attach(stack)
        starter.start()
        try:
            try:
                port = ready.get(timeout=25)
            except Empty:
                raise prior.Refusal(seen.phase) from None
            _need(type(port) is int and agent.signal is not None, seen.phase)
            _need(agent.signal._matches_loopback_port(port) and seen.listener.server_port == port
                  and len(seen.opened) == 10 and seen.final is not None, "startup")
            reminders = [t for t in threads() if t not in previous_threads
                         and t.name == "owned-fresh-ordinary-reminders"]
            worker = seen.listener.workbench.worker
            _need(len(reminders) == 1 and worker.is_alive() and worker not in previous_threads, "startup")
            seen.reminder = reminders[0]
            prior._no_delete(native, seen.paths, present=True)
            _need(prior._lease_busy(seen.paths[1]), "live_lease")
            receipts = _conversation_receipts(port)
            snapshot = _bytes_unchanged(seen.paths[1:])
            _need(agent.request_backup_and_close(_COPY, confirmed=True)
                  and not agent.request_backup_and_close("backup-not-requested", confirmed=True), "selected_backup")
        finally:
            agent.request_close()
            starter.join(8)
            if agent._thread.ident is not None:
                agent._thread.join(15)
    _need(not starter.is_alive() and not agent._thread.is_alive() and not worker.is_alive()
          and not seen.reminder.is_alive() and agent.signal.state() is State.CLOSED
          and seen.listener.socket.fileno() == -1, "retirement")
    # Provider reports a data copy only when all custody and final checks completed.
    _need(agent.backup_state is prior.runtime.OrdinaryBackupState.COPIED and len(seen.copy_facts) == 2,
          "copy_not_proved")
    # The backup first opens and closes exactly one additional fixed-size
    # source-header handle. Do not confuse it with the protected pair release.
    _need(seen.closes == [(2, False, True, True, True)] +
          [(i, True, True, True, True) for i in (2, 1, 0)], "protected_close")
    prior._no_delete(native, seen.paths, present=False)
    _need(seen.facts(seen.data) == seen.final and not prior._lease_busy(seen.paths[1])
          and _bytes_unchanged(seen.paths[1:]) == snapshot, "closed_pair")
    prior._require_closed_files(seen.data, seen.paths[2], seen.paths[1])
    _need({p.name for p in seen.vendor.iterdir()} == {"data", _COPY}
          and set(seen.backup.iterdir()) == {seen.backup / _APP}, "copy_native_facts")
    _verify_contents(seen.paths[2], receipts)
    _verify_contents(seen.backup / _APP, receipts)
    _nonreplace(native, profile)
    prior._same_profile(profile, native)


def main(argv=None):
    parser = prior.preflight.PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True)
    opts = parser.parse_args(argv)
    base = {"installed": False, "standard_user": False, "restart_custody": False,
            "restorable": False, "phone": False, "release_ready": False}
    try:
        _admit(opts.commit)
        _run(*prior._native_profile())
    except Exception as exc:
        stage = exc.args[0] if type(exc) is prior.Refusal and len(exc.args) == 1 else "unexpected"
        print(json.dumps({"result": "blocked", "stage": stage if type(stage) is str and stage in _CODES else "unexpected",
                          "source_backup_copy": False, **base}), flush=True)
        return 2
    print(json.dumps({"result": "native_ordinary_backup_source_pass", "source_backup_copy": True, **base}),
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
