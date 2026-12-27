"""Conditional native Win11 standard-user *source-only* first-write witness.

Never attach to a user's profile. No installer, listener, model, pairing,
credentials, recovery or release. This checks the separate dormant current
source seam, not the old frozen first-write candidate or its historical pins.
"""
from contextlib import ExitStack, closing
import ctypes
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from threading import Thread, current_thread
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(_ROOT))

from assistant_api import AssistantAPI
from assistant_store import OFFLINE
from evidence.desktop import windows_standard_profile_gate as standard, windows_target_preflight as preflight
from mobile_windows_app_preflight import _AppNative, _reviewed_path
from mobile_windows_private_acl import _INVALID_HANDLE, _private_sddl
from mobile_windows_private_workspace import _APP, _LEASE, _NativeCreation, _held_creation_parent
from windows.installed_fresh_workspace_acceptance import _confirm_fresh_facts, _facts, _require_closed_files
from windows.native_profile_installer_baseline import _actual_profile, _require_unoccupied
import windows_ordinary_fresh_storage as storage


_STAGE = re.compile(r"\.ordinary-unpublished-[a-f0-9]{32}\Z")
_COMMIT = re.compile(r"[a-f0-9]{40}\Z")
_NAMES = (_LEASE, _APP, _APP, _APP, _APP)
_TITLE = "合成 Win11 标准账户首写"
_TEXT = "仅本机离线的合成文字"
_CODES = frozenset(("admission", "source_pin", "standard_profile", "clean_profile", "protected_parent",
                   "scope_identity", "native_custody", "sql_order", "first_ddl", "lease", "close_order",
                   "denial", "publication", "receipt", "credential_absence", "unexpected"))


class Refusal(ValueError):
    pass


def need(value, code):
    if not value:
        raise Refusal(code)


def stable_profile(sample):
    first, before = sample()
    # Refusal must precede even a second profile observation, much less
    # examination of the default application directory.
    need(first == standard.MATCH and before is not None, "standard_profile")
    second, after = sample()
    need(second == standard.MATCH and before == after, "standard_profile")
    return before


def admit(commit):
    need(os.name == "nt" and sys.flags.isolated and sys.flags.no_site and not sys.flags.optimize
         and sys.dont_write_bytecode and os.environ.get("DOT_TEST_WIN11_STANDARD_CUSTODY") == "1"
         and type(commit) is str and _COMMIT.fullmatch(commit), "admission")

    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=_ROOT,
                                       stderr=subprocess.DEVNULL, timeout=10)
    # Exact SHA supplied independently by the approved QA operator. Never
    # derive a new expected pin, fetch, activate a workflow or run the older
    # registered_first_write experiment.
    need(git("rev-parse", "HEAD").strip().decode("ascii") == commit and
         not git("--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=all"),
         "source_pin")


def closed(conn):
    try:
        _ = conn.in_transaction
    except sqlite3.ProgrammingError:
        return True
    return False


@dataclass
class Phase:
    path: Path
    handles: tuple = ()
    connections: list = field(default_factory=list, repr=False)
    ddls: list = field(default_factory=list)
    released: list = field(default_factory=list)
    facts: tuple = ()

    def record(self, opened):
        incoming = tuple(opened)
        need(1 <= len(incoming) <= 3 and not self.released
             and incoming[:len(self.handles)] == self.handles, "scope_identity")
        paths = (self.path, self.path / _LEASE, self.path / _APP)
        need(tuple(row[0] for row in incoming) == paths[:len(incoming)] and
             len({row[1] for row in incoming}) == len(incoming) and
             len({row[2] for row in incoming}) == len(incoming), "scope_identity")
        self.handles = incoming

    def next_release(self, index):
        need(len(self.handles) == 3 and index == 2 - len(self.released)
             and all(closed(conn) for conn in self.connections), "close_order")

    def complete(self, expected):
        need(len(self.handles) == 3 and len(self.connections) == expected
             and all(closed(conn) for conn in self.connections) and self.released == [2, 1, 0],
             "close_order")


class Witness:
    def __init__(self, native, profile, token_check, *, denial):
        self.native, self.profile, self.token_check, self.denial = native, profile, token_check, denial
        self.vendor, self.final = profile.vendor, profile.vendor / "data"
        self.sid = native.user_sid()
        self.root_facts = _facts(native, profile.local, self.sid, directory=True)
        self.owner = current_thread()
        self.phases, self.faults = [], []
        self.staged = None
        self.published = False
        self.real_review = storage._native_slot_entries
        self.real_close = storage._checked_close
        self.real_publish = _NativeCreation.publish
        self.real_connect = sqlite3.connect

    def observation(self, slot):
        rows = (_facts(self.native, slot, self.sid, directory=True),
                _facts(self.native, slot / _LEASE, self.sid, directory=False),
                _facts(self.native, slot / _APP, self.sid, directory=False))
        _confirm_fresh_facts(self.root_facts, rows)
        return rows

    def delete_access(self, paths, *, withheld):
        # Granted DELETE access is never used. A sharing violation, not
        # generic access-denied, is the positive no-delete witness.
        for path in paths:
            h = self.native._open(str(path), 0x10000, 7, None, 3, 0x02200000, None)
            if h in (None, _INVALID_HANDLE):
                need(withheld and ctypes.get_last_error() == 32, "native_custody")
            else:
                need(self.native.close(h) and not withheld, "native_custody")

    def phase(self, slot):
        need(current_thread() is self.owner and slot.parent == self.vendor, "scope_identity")
        if not self.phases or self.phases[-1].path != slot:
            if not self.phases:
                need(_STAGE.fullmatch(slot.name) and not self.published, "scope_identity")
            else:
                need(not self.denial and self.published and len(self.phases) == 1
                     and slot == self.final, "scope_identity")
                self.phases[0].complete(5)
            self.phases.append(Phase(slot))
        return self.phases[-1]

    def inspect(self, api, slot, opened, sid, volume, parent_recheck, **kwargs):
        self.real_review(api, slot, opened, sid, volume, parent_recheck, **kwargs)
        item = self.phase(slot)
        need(sid == self.sid and volume == self.root_facts.identity[0], "scope_identity")
        item.record(opened)

    def held(self, item):
        self.token_check()
        need(current_thread() is self.owner and len(item.handles) == 3 and not item.released, "native_custody")
        for index, (path, handle, identity) in enumerate(item.handles):
            _reviewed_path(self.native, handle, str(path), directory=index == 0)
            need(self.native.identity(handle) == identity
                 and _private_sddl(self.native.sddl(handle), self.sid, directory=index == 0), "native_custody")
        facts = self.observation(item.path)
        need(tuple(fact.identity for fact in facts) == tuple(row[2] for row in item.handles), "native_custody")
        if item.facts:
            need(item.facts == facts, "native_custody")
        else:
            item.facts = facts
        # Observer has closed its own probe handles before asking the
        # kernel about sharing of the actual retained product handles.
        self.delete_access((self.vendor, *(p for p, _, _ in item.handles)), withheld=True)

    def busy(self, path):
        with closing(self.real_connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                need(exc.sqlite_errorcode == sqlite3.SQLITE_BUSY, "lease")
                return True
            db.rollback()
        return False

    def connect(self, database, *args, **kwargs):
        need(bool(self.phases), "sql_order")
        item = self.phases[-1]
        index = len(item.connections)
        need(index < len(_NAMES) and os.fspath(database) == str(item.path / _NAMES[index]), "sql_order")
        self.held(item)
        if index == 0:
            need(set(item.path.iterdir()) == {item.path / _APP, item.path / _LEASE}, "credential_absence")
            if item.path != self.final:
                need(all((item.path / name).stat().st_size == 0 for name in (_APP, _LEASE))
                     and not preflight.is_present(self.final), "first_ddl")
            else:
                need(self.published and self.staged == item.facts and (item.path / _APP).stat().st_size > 0,
                     "publication")
        else:
            need(item.connections[0].in_transaction, "lease")
        db = self.real_connect(database, *args, **kwargs)
        try:
            def authorize(action, table, _column, schema, trigger):
                if action == sqlite3.SQLITE_CREATE_TABLE:
                    try:
                        self.held(item)
                        need(schema == "main" and trigger is None and item.connections[0].in_transaction, "first_ddl")
                        item.ddls.append((index, table))
                        if len(item.ddls) == 1 and item.path != self.final:
                            need((index, table) == (1, "batches") and self.busy(item.path / _LEASE), "first_ddl")
                            if self.denial:
                                return sqlite3.SQLITE_DENY
                    except BaseException as exc:
                        self.faults.append(exc)
                        return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
        except BaseException:
            db.close()
            raise
        item.connections.append(db)
        return db

    def native_close(self, api, handle):
        found = []
        for item in self.phases:
            for index, (path, h, identity) in enumerate(item.handles):
                if index not in item.released and h == handle:
                    found.append((item, index, path, identity))
        try:
            if found:
                need(len(found) == 1 and current_thread() is self.owner, "close_order")
                item, index, path, identity = found[0]
                item.next_release(index)
                _reviewed_path(api, handle, str(path), directory=index == 0)
                need(api.identity(handle) == identity, "close_order")
        finally:
            self.real_close(api, handle)
        if found:
            item.released.append(index)

    def publish(self, api, staged, final):
        need(not self.denial and not self.published and len(self.phases) == 1, "publication")
        item = self.phases[0]
        need(str(item.path) == staged and str(self.final) == final and not preflight.is_present(self.final), "publication")
        item.complete(5)
        self.delete_access((self.vendor,), withheld=True)
        self.delete_access((p for p, _, _ in item.handles), withheld=False)
        need(self.observation(item.path) == item.facts and item.ddls and item.ddls[0] == (1, "batches"), "publication")
        self.staged = item.facts
        self.real_publish(api, staged, final)
        self.published = True

    def attach(self, stack):
        # Only observed production calls and an exact first-DDL synthetic
        # denial. No modified VFS, ACL, path, create flag or storage seams.
        witness = self

        def publish(api, staged, final):
            witness.publish(api, staged, final)

        stack.enter_context(patch.object(storage, "_native_slot_entries", self.inspect))
        stack.enter_context(patch.object(storage, "_checked_close", self.native_close))
        stack.enter_context(patch.object(_NativeCreation, "publish", publish))
        stack.enter_context(patch.object(sqlite3, "connect", self.connect))
        stack.enter_context(patch.object(Thread, "start", side_effect=Refusal("credential_absence")))
        for member in ("socket.socket", "socket.create_connection", "socket.getaddrinfo",
                       "server.serve", "server.ask_model"):
            stack.enter_context(patch(member, side_effect=Refusal("credential_absence")))

    def after(self, expected):
        need(len(self.phases) == (1 if self.denial else 2), "close_order")
        for phase in self.phases:
            phase.complete(expected)
        item = self.phases[-1]
        need(self.observation(item.path) == item.facts, "scope_identity")
        self.delete_access((item.path, item.path / _LEASE, item.path / _APP), withheld=False)
        need(not self.busy(item.path / _LEASE), "lease")
        _require_closed_files(item.path, item.path / _APP, item.path / _LEASE)
        return item


def run_candidate(profile, native, token_check):
    token_check()
    _require_unoccupied(profile)  # No existing app, registry, vendor or shortcut.
    # Keep the exact native parent read-only. No descriptor repair is allowed.
    with _held_creation_parent(native, profile.local, checked_close=True, create_right=4):
        pass

    negative = Witness(native, profile, token_check, denial=True)
    with ExitStack() as active:
        negative.attach(active)
        try:
            with storage._open_new_ordinary_storage(confirmed=True):
                raise Refusal("denial")  # Exact first DDL must fail, never yield.
        except sqlite3.DatabaseError as exc:
            need(not negative.faults and exc.sqlite_errorcode == sqlite3.SQLITE_AUTH, "denial")
    denied = negative.after(2)
    denied_bytes = tuple((denied.path / name).read_bytes() for name in (_APP, _LEASE))
    need(denied.ddls == [(1, "batches")] and denied_bytes == (b"", b"")
         and not negative.published and set(profile.vendor.iterdir()) == {denied.path}, "denial")
    token_check()

    positive = Witness(native, profile, token_check, denial=False)
    with ExitStack() as active:
        positive.attach(active)
        with storage._open_new_ordinary_storage(confirmed=True) as (work, assistant, actions):
            on_disk = positive.phases[-1]
            need(len(positive.phases) == 2 and on_disk.path == positive.final and work.worker.ident is None
                 and on_disk.connections == [work.owner, work.core._db, work.db, assistant._db, actions.db],
                 "sql_order")
            positive.held(on_disk)
            need(positive.busy(on_disk.path / _LEASE), "lease")
            api = AssistantAPI(assistant)
            created = api.handle("POST", "/api/assistant/threads", {"title": _TITLE})
            sent = api.handle("POST", "/api/assistant/threads/" + created["id"] + "/turns",
                                   {"id": "f11b9462-9564-48f6-92f7-91a891c47301", "text": _TEXT})
            need(sent["turn"]["state"] == "complete", "receipt")
            need([(m["role"], m["text"]) for m in assistant.history(created["id"])] ==
                 [("user", _TEXT), ("assistant", OFFLINE)], "receipt")
            positive.held(on_disk)
    final = positive.after(5)
    need(positive.published and positive.staged == final.facts
         and set(profile.vendor.iterdir()) == {denied.path, final.path}
         and tuple((denied.path / name).read_bytes() for name in (_APP, _LEASE)) == denied_bytes
         and negative.observation(denied.path) == denied.facts, "credential_absence")
    # The offline source entry has no mobile credential authority. This
    # proves absence only; do not pre-create or test a synthetic session dir.
    need(not preflight.is_present(profile.installed) and not preflight.is_present(profile.group)
         and not preflight.any_registration(), "credential_absence")
    with closing(sqlite3.connect((final.path / _APP).as_uri() + "?mode=ro", uri=True, timeout=0)) as read:
        need(read.execute("SELECT id,title FROM assistant_threads LIMIT 2").fetchall() == [(created["id"], _TITLE)]
             and read.execute("SELECT role,text FROM assistant_messages ORDER BY rowid LIMIT 3").fetchall()
             == [("user", _TEXT), ("assistant", OFFLINE)], "receipt")
    token_check()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # No path, user/token, privilege elevation, installer or remote target arguments.
    if len(argv) not in (2, 3) or argv[0] != "--commit" or len(argv) == 3 and argv[2] != "--preflight-only":
        print(json.dumps({"result": "blocked", "gate": "admission"}))
        return 2
    try:
        admit(argv[1])
        api = standard._Windows()
        def sample():
            return standard._snapshot(api)
        bound = stable_profile(sample)
        native = _AppNative()
        profile = _actual_profile(native)

        def check():
            verdict, now = sample()
            need(verdict == standard.MATCH and now == bound and _actual_profile(native) == profile, "standard_profile")

        check()
        try:
            _require_unoccupied(profile)
        except Exception:
            raise Refusal("clean_profile") from None
        try:
            with _held_creation_parent(native, profile.local, checked_close=True, create_right=4):
                pass
        except Exception:
            raise Refusal("protected_parent") from None
        if len(argv) == 3:
            print(json.dumps({"result": "matched_preflight_only", "source_commit": argv[1],
                              "installed_proved": False, "credential_placement_proved": False}))
            return 0
        run_candidate(profile, native, check)
    except Exception as exc:
        code = exc.args[0] if isinstance(exc, Refusal) and len(exc.args) == 1 else "unexpected"
        print(json.dumps({"result": "blocked", "gate": code if type(code) is str and code in _CODES else "unexpected"}))
        return 2
    print(json.dumps({"result": "native_standard_source_candidate_only", "source_commit": argv[1],
                      "denied_first_ddl": True, "reviewed_three_native_handles_per_phase": True,
                      "credential_files_absent": True, "installed_proved": False,
                      "credential_placement_proved": False, "release_approved": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
