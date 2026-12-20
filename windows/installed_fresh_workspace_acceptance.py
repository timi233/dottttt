"""Dormant installed-EXE gate for future ordinary first-launch custody.

No CLI or workflow calls this module. Invoke only after the chosen installer
and its normal launch path are independently staged and the feature is wired.
This test never provisions the fresh app's directory or files for it.
"""
from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import platform
import socket
import sqlite3
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from windows import windows_smoke as installed


@dataclass(frozen=True, repr=False)
class _Facts:
    identity: tuple
    acl: tuple
    private: bool


def _admit_host():
    if (sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or platform.machine().lower() not in ("amd64", "x86_64")
            or sys.getwindowsversion().build < 26100):
        raise RuntimeError("this unopened gate requires a supported disposable Windows x64 runner")


def _facts(native, path, sid, *, directory):
    from mobile_windows_app_preflight import _reviewed_path
    from mobile_windows_private_acl import _private_sddl
    handle = native.open(str(path), read_acl=True)
    try:
        _reviewed_path(native, handle, str(path), directory=directory)
        parts = native._security_parts(handle, max_aces=24)
        if parts is None or not parts[2]:
            raise AssertionError("cannot compare the fixture's native owner and DACL")
        owner, control, entries = parts
        return _Facts(native.identity(handle), (owner, control, tuple(entries)),
                      _private_sddl(native.sddl(handle), sid, directory=directory))
    finally:
        if not native.close(handle):
            raise AssertionError("native fixture observation retained a handle")


def _require_fresh_start(profile):
    if any(profile.iterdir()):
        raise AssertionError("first-launch proof requires genuinely empty LOCALAPPDATA; no precreated vendor or files")


def _confirm_fresh_facts(profile, facts):
    if (len(facts) != 3 or not all(row.private for row in facts)
            or len({row.identity for row in facts}) != 3
            or profile.identity in {row.identity for row in facts}
            or any(row.identity[0] != profile.identity[0] for row in facts)):
        raise AssertionError("ordinary EXE did not create distinct current-user directory, primary and lease")


def _lease_busy(path):
    # Open existing synthetic lease only. Never issue an application-table
    # statement, create a lock file, or retry after SQLITE_BUSY.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            return True
        db.rollback()
        return False


def _require_closed_files(data, db, lease):
    if set(data.iterdir()) != {db, lease}:
        raise AssertionError("closed fixture does not contain exactly its primary and service lease")


def _seed_legacy(data, title):
    """Make a real historic fixture; no listener, worked task, or ACL edit."""
    from assistant_store import AssistantStore
    from server import MarkdownActions, Workbench
    data.mkdir(parents=True)
    db = data / "assistant.sqlite"
    with closing(Workbench(db, _defer_worker=True)), closing(AssistantStore(db)) as store, \
         closing(MarkdownActions(db)):
        item = store.new_thread(title)
        store.append(item["id"], "user", "Synthetic original legacy message")
        return item["id"], store.history(item["id"])


def _one_fixture(app, env, root, native, sid, *, legacy):
    from assistant_desktop import AssistantAPI

    title = "Synthetic preexisting workspace" if legacy else "Synthetic first ordinary launch"
    text = "Synthetic offline message created through the installed application"
    with TemporaryDirectory(prefix="dottttt-installed-first-" if not legacy else "dottttt-installed-old-",
                            dir=root) as name:
        slot = Path(name)
        profile = slot / "Local profile"
        profile.mkdir()
        profile_facts = _facts(native, profile, sid, directory=True)
        data = profile / "Dottttt" / "data"
        db, lease = data / "assistant.sqlite", data / "assistant.sqlite.service-lock"

        def current():
            return (_facts(native, data, sid, directory=True), _facts(native, db, sid, directory=False),
                    _facts(native, lease, sid, directory=False))

        if legacy:
            identifier, history = _seed_legacy(data, title)
            _require_closed_files(data, db, lease)
            prior = current()
            if prior[0].private:
                raise AssertionError("inherited legacy control cannot distinguish a non-private directory here")
        else:
            _require_fresh_start(profile)
        local = {key: env[key] for key in ("SystemRoot", "WINDIR", "SystemDrive") if key in env}
        local.update(LOCALAPPDATA=str(profile), TEMP=str(slot), TMP=str(slot),
                     PATH=os.path.join(env["SystemRoot"], "System32"))
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        client = AssistantAPI(port)

        def stop(proc):
            installed.close_owned_window(proc.pid, "Dottttt · 个人助手")
            installed.close_owned_window(proc.pid, "Dottttt · 本机服务")
            if proc.wait(timeout=20) != 0:
                raise AssertionError("installed process did not stop cleanly")

        def same_conversation():
            state = client.request("/api/assistant")
            if (state["model_enabled"] is not False
                    or [(row["id"], row["title"]) for row in state["threads"]] != [(identifier, title)]
                    or client.request("/api/assistant/threads/" + identifier)["messages"] != history):
                raise AssertionError("installed application changed the synthetic conversation or history")

        if not legacy:
            _require_fresh_start(profile)
            with installed.installed_desktop(app, port, local, slot) as first:
                installed.verify_only_ordinary_listener(first.pid, port)
                prior = current()
                _confirm_fresh_facts(profile_facts, prior)
                if not _lease_busy(lease):
                    raise AssertionError("ordinary lease was not held while serving")
                state = client.request("/api/assistant")
                if state["model_enabled"] is not False or state["threads"] != []:
                    raise AssertionError("ordinary first launch did not begin with an empty offline workspace")
                identifier = client.request("/api/assistant/threads", {"title": title})["id"]
                thread = "/api/assistant/threads/" + identifier
                turn = client.request(thread + "/turns", {"id": str(uuid4()), "text": text})
                history = client.request(thread)["messages"]
                if (turn["turn"]["state"] != "complete" or [m["role"] for m in history] != ["user", "assistant"]
                        or history[0]["text"] != text):
                    raise AssertionError("ordinary installed application did not commit the offline conversation")
                stop(first)
            if current() != prior or _lease_busy(lease):
                raise AssertionError("fresh ordinary close did not retain identities and release the lease")
            _require_closed_files(data, db, lease)

        with installed.installed_desktop(app, port, local, slot) as reopened:
            installed.verify_only_ordinary_listener(reopened.pid, port)
            if current() != prior or not _lease_busy(lease):
                raise AssertionError("ordinary reopen changed native facts or did not hold the lease")
            same_conversation()
            # Reuse the exact visible UI and finite clipboard control. Never
            # use injected frozen callbacks or accept an unavailable result.
            seen = installed.exercise_installed_phone_panel(reopened, selected=True, report=False,
                                                             retry_prerequisite=True)
            expected = "directory_not_proved" if legacy else "local_scope_only"
            if seen != expected:
                raise AssertionError("installed readiness did not produce the exact expected control result")
            same_conversation()
            stop(reopened)
        _require_closed_files(data, db, lease)
        # A normal old-profile startup may legitimately migrate its schema.
        # Compare native identities, permissions and exact original history,
        # not the raw SQLite bytes across that lifecycle.
        if current() != prior or _lease_busy(lease):
            raise AssertionError("ordinary reopen altered preexisting identities/DACL or retained the lease")


def run_fresh_workspace_acceptance(app, env):
    """Integration entry only; no option or environment switch enables it."""
    _admit_host()
    from mobile_windows_private_workspace import _NativeCreation

    installed.verify_phone_package(app)
    native = _NativeCreation()
    root = installed._private_fixture_root(native)
    sid = native.user_sid()
    _one_fixture(app, env, root, native, sid, legacy=True)
    _one_fixture(app, env, root, native, sid, legacy=False)
    print("Ordinary installed current-user workspace: created, leased, locally checked and reopened; "
          "preexisting negative control unchanged. Guard lifetime before service-ready is separate evidence.")
