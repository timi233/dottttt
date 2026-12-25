"""Current ordinary startup, cross-process storage-boundary evidence only.

Run opt-in inside a fresh private Linux network and mount namespace (see
evidence/mobile/run_webkit_relay_draft.sh). No supplied path, old registered
candidate, changed pin, native NTFS claim, model, or real user workspace.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import current_thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import AssistantAPI
from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
from windows_launcher import Backend, StartupFailure, _check_ordinary_database_companions
import server

ROOT = Path(__file__).resolve().parents[2]
CATALOG = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
OPEN = sqlite3.connect
STAGES = ("lease", "inbox", "workbench", "assistant", "actions")
LATE = {
    1: {"batches", "outbox", "COMMIT"},
    2: {"workbench_tasks", "workbench_terminal_alert", "COMMIT"},
    3: {"assistant_threads", "assistant_native_turn_origins", "assistant_drafts", "COMMIT"},
    4: {"local_markdown_actions"},
}
# A distinct fresh interpreter executes the CURRENT product rival Workbench
# constructor, not a mock return code. If admission unexpectedly succeeds,
# forbid touching the app in this adversarial control before its first open.
RIVAL = r"""
import json, pathlib, sqlite3, sys
from contextlib import closing
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from server import Workbench
app,lease = map(pathlib.Path,sys.argv[2:4])
connect = sqlite3.connect
seen=[]
if sys.argv[4] in ('held','held-writer'):
    def exclusive(path,*args,**kwargs):
        if pathlib.Path(path)!=lease or seen:
            raise AssertionError("competing Workbench reached App open")
        seen.append('lease')
        return connect(path,*args,**kwargs)
    with patch.object(sqlite3,'connect',new=exclusive):
        try:
            Workbench(app,_defer_worker=True)
        except ValueError as exc:
            if exc.args!=("该数据库正被另一服务占用，或无法加锁。",) or seen!=['lease']:
                raise
        else:
            raise AssertionError("second Workbench acquired active lease")
    if sys.argv[4]=='held-writer':
        with closing(connect(app.as_uri()+'?mode=rw',uri=True,timeout=0,isolation_level=None)) as c:
            try:
                c.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise
            else:
                c.rollback()
                raise AssertionError("late schema had no actual writer reservation")
else:
    with closing(connect(lease.as_uri()+'?mode=rw',uri=True,timeout=0,isolation_level=None)) as c:
        c.execute('BEGIN IMMEDIATE');c.rollback()
with closing(connect(app.as_uri()+'?mode=ro',uri=True,timeout=0,isolation_level=None)) as c:
    rows=c.execute(sys.argv[5]).fetchall()
print(json.dumps(rows,ensure_ascii=True))
"""


def require(ok, reason):
    if not ok:
        raise AssertionError(reason)


def identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino


def closed(connection):
    try:
        _ = connection.in_transaction
    except sqlite3.ProgrammingError:
        return True
    return False


def catalog(app, *, recovery=False):
    with closing(OPEN(app.as_uri() + ("?mode=rw" if recovery else "?mode=ro"),
                      uri=True, timeout=0, isolation_level=None)) as reader:
        require(reader.execute("PRAGMA journal_mode").fetchone() == ("delete",),
                "ordinary rollback journal mode changed")
        return tuple(reader.execute(CATALOG))


def external(app, lease, held, *, writer=False):
    phase = "held-writer" if held and writer else "held" if held else "released"
    performed = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", RIVAL, str(ROOT),
                                str(app), str(lease), phase, CATALOG],
                               check=True, capture_output=True, text=True, timeout=8)
    return tuple(tuple(row) for row in json.loads(performed.stdout))


def digest(rows):
    return sha256(json.dumps(rows, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


class ObservedConnection(sqlite3.Connection):
    def close(self):
        super().close()  # Real close first; no GC can satisfy the assertion.
        self.audit.closed(self.index)


class Audit:
    def __init__(self, profile, mode, *, crash_receipt=None):
        self.profile = profile
        self.app = profile / "Dottttt" / "data" / "assistant.sqlite"
        self.lease = self.app.with_name(self.app.name + ".service-lock")
        self.mode, self.crash_receipt = mode, crash_receipt
        self.connections, self.closes, self.events, self.failures = [], [], {}, []
        self.lease_sql, self.ids = [], {}
        self.finished = set()
        self.owner_thread = None

    def exact_owner(self):
        require(self.owner_thread is current_thread(), "owner thread changed")

    def verify_files(self):
        for path, expected in self.ids.items():
            require(identity(path) == expected, "disposable file identity changed")

    def connect(self, path, *args, **kwargs):
        i = len(self.connections)
        require(i < len(STAGES), "unexpected startup connection")
        expected = self.lease if i == 0 else self.app
        require(Path(path) == expected, "connection outside exact scratch pair")
        if i == 0:
            self.owner_thread = current_thread()
            require(not self.app.exists() and not self.lease.exists(),
                    "actual first startup pair was pre-created")
        else:
            self.exact_owner()
            require(self.connections[0].in_transaction, "owner not held before App open")
            if i == 1:
                require(not self.app.exists(), "ordinary App first open was not empty")
        connection = OPEN(path, *args, **kwargs, factory=ObservedConnection)
        self.connections.append(connection)
        connection.audit, connection.index = self, i
        if expected not in self.ids:
            require(expected.stat().st_size == 0, "first file was preformatted")
            self.ids[expected] = identity(expected)
        self.verify_files()
        if i == 0:
            connection.set_trace_callback(self.lease_sql.append)
        else:
            connection.set_authorizer(lambda action, name, col, schema, trigger:
                                      self.authorize(i, action, name, col, schema, trigger))
        return connection

    def authorize(self, i, action, name, _column, schema, trigger):
        if i in self.finished:
            return sqlite3.SQLITE_OK
        ddl = action in (sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_TRIGGER)
        commit = action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT"
        if not (ddl or commit) or name not in LATE[i]:
            return sqlite3.SQLITE_OK
        try:
            self.exact_owner()
            require(not ddl or (schema == "main" and trigger is None), "non-main schema event")
            require(self.connections[0].in_transaction, "owner not held during initializer")
            require(i == 4 or self.connections[i].in_transaction,
                    "schema write no longer in its real transaction")
            self.verify_files()
            # At a late boundary prove real SQLite writer exclusion as well
            # as the separate owner lease. A deferred first DDL authorization
            # need not have acquired the main writer yet.
            writer = name in ("outbox", "workbench_terminal_alert", "assistant_drafts", "COMMIT")
            if writer:
                require(Path(str(self.app) + "-journal").is_file(), "late rollback journal absent")
            rows = external(self.app, self.lease, held=True, writer=writer)
            key = (STAGES[i], name)
            require(key not in self.events, "unexpected second initializer event")
            self.events[key] = rows
            if i == 3 and name == "COMMIT" and self.mode == "crash":
                # Abruptly terminate THIS disposable actor only. Parent never
                # treats this as a normal close or requests a second send.
                require(self.crash_receipt is not None, "missing crash witness")
                with self.crash_receipt.open("x", encoding="utf8") as out:
                    json.dump({"prefix": rows, "events": [list(k) for k in self.events],
                               "lease_sql": self.lease_sql}, out, ensure_ascii=True)
                    out.flush()
                    os.fsync(out.fileno())
                os._exit(73)
            if ((i == 3 and name == "COMMIT" and self.mode == "deny-assistant")
                    or (i == 4 and self.mode == "deny-actions")):
                return sqlite3.SQLITE_DENY
            if commit or i == 4:
                self.finished.add(i)
            return sqlite3.SQLITE_OK
        except BaseException as exc:
            self.failures.append(exc)
            return sqlite3.SQLITE_DENY

    def closed(self, i):
        try:
            self.exact_owner()
            require(i not in self.closes and closed(self.connections[i]), "not exact closed connection")
            self.closes.append(i)
            self.verify_files()
            if i == 0:
                require(all(closed(c) for c in self.connections), "owner released before store close")
                external(self.app, self.lease, held=False)
            else:
                require(self.connections[0].in_transaction, "owner released during store close")
                external(self.app, self.lease, held=True)
        except BaseException as exc:
            self.failures.append(exc)
            raise

    def run(self):
        backend = Backend(self.app, 0, _first_ordinary_data=True)
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.profile)}), \
                patch.object(sqlite3, "connect", new=self.connect), \
                patch.object(server, "ask_model", side_effect=AssertionError("unexpected model")):
            if self.mode in ("success", "crash"):
                port = backend.start()
                try:
                    api = AssistantAPI(port)
                    require(not api.request("/api/assistant")["model_enabled"], "model enabled")
                    ident = api.request("/api/assistant/threads", {"title": "Synthetic current startup"})["id"]
                    route = "/api/assistant/threads/" + ident
                    outcome = api.request(route+"/turns", {"id": str(uuid4()), "text": "Synthetic first offline turn"})
                    require(outcome["turn"]["state"] == "complete", "actual offline turn failed")
                    history = api.request(route)["messages"]
                    require([row["role"] for row in history] == ["user", "assistant"], "wrong actual history")
                finally:
                    backend.close()
            else:
                try:
                    backend.start()
                except StartupFailure:
                    pass  # Startup did not expose a usable owner.
                else:
                    backend.close()
                    raise AssertionError("denied startup returned ready")
                ident = history = None
        if self.failures:
            raise AssertionError("boundary witness error") from self.failures[0]
        require(self.lease_sql == ["BEGIN IMMEDIATE"], "owner lease released/reacquired or preformatted")
        require(self.closes[-1] == 0 and sorted(self.closes) == list(range(len(self.connections))),
                "not all real connections closed before lease")
        require(all(closed(c) for c in self.connections), "constructor escaped its owner")
        self.verify_files()
        rows = external(self.app, self.lease, held=False)
        require(set(self.app.parent.iterdir()) == {self.app, self.lease}, "sidecar leaked after close")
        require(rows == catalog(self.app), "inconsistent committed catalog")
        return rows, ident, history

    def explicit_restart(self, expected, ident=None, history=None):
        # This is separately invoked by the test only, never an automatic
        # re-open, file deletion, repair or retry of an uncertain operation.
        _check_ordinary_database_companions(self.app.parent)
        before = identity(self.app), identity(self.lease)
        backend = Backend(self.app, 0)
        with patch.object(server, "ask_model", side_effect=AssertionError("unexpected model")):
            port = backend.start()
            try:
                api = AssistantAPI(port)
                snapshot = api.request("/api/assistant")
                require(not snapshot["model_enabled"], "restart unexpectedly enabled model")
                if ident is not None:
                    require([r["id"] for r in snapshot["threads"]] == [ident], "thread identity changed")
                    require(api.request("/api/assistant/threads/"+ident)["messages"] == history,
                            "ordinary restart replayed or changed saved turn")
                else:
                    require(snapshot["threads"] == [], "failed initialization became a personal row")
            finally:
                backend.close()
        require((identity(self.app), identity(self.lease)) == before, "restart replaced exact scratch pair")
        require(external(self.app, self.lease, held=False) == expected, "current schema not restored")
        require(set(self.app.parent.iterdir()) == {self.app, self.lease}, "restart sidecar residue")


def private_scratch():
    loopback_only_linux()
    parent = os.environ.get("DOT_TEST_PARENT_MNTNS", "")
    require(re.fullmatch(r"mnt:\[\d+\]", parent) and parent != os.readlink("/proc/self/ns/mnt"),
            "requires fresh disposable mount namespace")
    fd = os.open("/tmp", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        match = re.search(r"^mnt_id:\s*(\d+)$", Path(f"/proc/self/fdinfo/{fd}").read_text(), re.M)
        require(match is not None, "private scratch mount not verified")
        entries = (line.partition(" - ") for line in Path("/proc/self/mountinfo").read_text().splitlines())
        require(any(sep and left.split()[0] == match[1] and left.split()[4] == "/tmp"
                    and right.split()[0] == "tmpfs" for left, sep, right in entries),
                "requires private /tmp tmpfs")
    finally:
        os.close(fd)


class CurrentOrdinaryBoundary(unittest.TestCase):
    def test_current_normal_initializers_and_failed_or_crashed_late_boundary(self):
        private_scratch()
        with TemporaryDirectory(prefix="current-ordinary-boundary-", dir="/tmp") as tmp:
            root = Path(tmp)
            def profile(label):
                path = root / label
                path.mkdir(mode=0o700)
                return path

            ok = Audit(profile("success"), "success")
            complete, ident, history = ok.run()
            for stage in sorted(LATE):
                stamps = [v for (name, _), v in ok.events.items() if name == STAGES[stage]]
                self.assertEqual({name for label, name in ok.events if label == STAGES[stage]}, LATE[stage])
                self.assertTrue(stamps and all(s == stamps[0] for s in stamps))
            prefix = {label: next(rows for (name,_),rows in ok.events.items() if name == label)
                      for label in STAGES[1:]}
            self.assertEqual(prefix["inbox"], ())
            self.assertIn("workbench_terminal_alert", {r[1] for r in prefix["assistant"]})
            self.assertNotIn("assistant_native_turn_origins", {r[1] for r in prefix["assistant"]})
            self.assertIn("assistant_native_turn_origins", {r[1] for r in prefix["actions"]})
            self.assertIn("local_markdown_actions", {r[1] for r in complete})
            for a,b in zip((*prefix.values(),complete), (*list(prefix.values())[1:],complete)):
                self.assertLess(set(a),set(b))
            ok.explicit_restart(complete, ident, history)
            print("CURRENT ordinary full catalog:", len(complete), digest(complete),
                  "exact startup boundaries", len(ok.events), "close order", ok.closes, flush=True)

            for mode,stage in (("deny-assistant","assistant"),("deny-actions","actions")):
                denied = Audit(profile(mode), mode)
                failed,_,_ = denied.run()
                self.assertEqual(failed,prefix[stage])
                for event, rows in denied.events.items():
                    self.assertEqual(rows,ok.events[event])
                denied.explicit_restart(complete)
                print("CURRENT",mode,"committed prefix",len(failed),"lease released after exact close",denied.closes,
                      "explicit restart equal",flush=True)

            crash_profile = profile("crash")
            receipt = root / "crash-proof.json"
            crash = Audit(crash_profile, "crash", crash_receipt=receipt)
            pid = os.fork()
            if pid == 0:
                try:
                    crash.run()
                except BaseException as exc:
                    print("CRASH fixture unexpectedly failed:",type(exc).__name__,flush=True)
                os._exit(1)
            observed,status=os.waitpid(pid,0)
            self.assertEqual(observed,pid)
            self.assertTrue(os.WIFEXITED(status))
            self.assertEqual(os.WEXITSTATUS(status),73)
            proof=json.loads(receipt.read_text())
            self.assertEqual(tuple(tuple(r) for r in proof["prefix"]),prefix["assistant"])
            self.assertEqual(proof["events"][-1],["assistant","COMMIT"])
            self.assertEqual(proof["lease_sql"],["BEGIN IMMEDIATE"])
            # After actual abrupt process death, a new owned scratch SQLite
            # connection performs ordinary hot journal recovery.
            self.assertEqual(catalog(crash.app,recovery=True),prefix["assistant"])
            self.assertEqual(external(crash.app,crash.lease,held=False),prefix["assistant"])
            crash.explicit_restart(complete)
            print("CURRENT crash after late Assistant DDL before COMMIT: actual process death; exact committed prefix,"
                  " lease available only after death, explicit restart equal; no native custody claim",flush=True)


if __name__ == "__main__":
    if sys.platform != "linux" or len(sys.argv) != 1:
        raise SystemExit("NOT RUN: private Linux source-only evidence, no arguments")
    unittest.main()
