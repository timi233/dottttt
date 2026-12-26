"""Source-only acceptance: disposable profile, real runtime, HTTP and SQLite."""
from contextlib import closing, contextmanager
import os
import sqlite3
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
import test_fresh_ordinary_shutdown_review as handoff_fixture
from ordinary_shutdown_ui import OrdinaryShutdownState as Shutdown
import windows_ordinary_backup as backup
import windows_ordinary_fresh_storage as storage
import windows_ordinary_owned_runtime as runtime
from mobile_windows_private_workspace import _APP, _LEASE


class OrdinaryBackupAcceptance(unittest.TestCase):
    def setUp(self):
        handoff_fixture.FreshOrdinaryShutdownHandoff.setUp(self)
        if os.name != "nt":
            self.enterContext(patch.object(backup, "_local_shape"))
    _portable_anchor = handoff_fixture.FreshOrdinaryShutdownHandoff._portable_anchor
    leaf = "backup-operator"
    endpoint = "/api/assistant/threads"
    title = "同名合成会话"

    @contextmanager
    def running(self, *, enabled=True, before_reply=None):
        class Listener(runtime._FreshOrdinaryListener):
            def __init__(server, port, signal):
                super().__init__(port, signal)
                original = server.RequestHandlerClass

                class Observed(original):
                    def reply(handler, status, body, *args, **kwargs):
                        if before_reply is not None:
                            before_reply(handler, status)
                        return super().reply(status, body, *args, **kwargs)

                server.RequestHandlerClass = Observed

        @contextmanager
        def fixture_storage(**options):
            self.assertEqual(storage._local_vendor(), self.vendor)
            with storage._open_new_ordinary_storage(**options) as stores:
                self.stores = stores
                yield stores

        with patch.object(runtime, "os", SimpleNamespace(name="nt")), \
                patch.object(runtime, "_FreshOrdinaryListener", Listener), \
                patch.object(runtime, "_open_new_ordinary_storage", fixture_storage):
            app = runtime.WindowsFreshOrdinaryRuntime(confirmed=True, enable_backup=enabled)
            try:
                yield app, AssistantAPI(app.start())
            finally:
                app.request_close()
                self.join(app)

    def join(self, app):
        app._thread.join(8)
        self.assertFalse(app._thread.is_alive())
        self.assertIs(app.signal.state(), Shutdown.CLOSED)

    def database(self, path, *, mode="ro"):
        return closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True,
                                       isolation_level=None, timeout=0))

    def original_snapshot(self):
        return tuple((p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
                     for p in (self.data / _APP, self.data / _LEASE))

    def create_pair(self, client):
        original, decoy = (client.request(self.endpoint, {"title": self.title})["id"] for _ in range(2))
        self.assertNotEqual(original, decoy)
        for ident, line in ((original, "正文来自原会话 O"), (decoy, "正文只属于同名对照 D")):
            path = self.endpoint + "/" + ident
            client.request(path, {"text": line})
            self.assertEqual(client.request(path)["messages"][0]["text"], line)
        return original, decoy

    def test_same_name_exact_ids_survive_read_only_snapshot_while_lease_still_owned(self):
        publish = self.actual.publish
        snapshots = []

        def at_publish(stage, final):
            if str(final).endswith(self.leaf):
                self.assertFalse(self.stores[0].worker.is_alive())
                self.assertTrue(self.stores[0].owner.in_transaction)
                self.assertEqual(self.original_snapshot(), snapshots[0])
                with self.database(self.data / _LEASE, mode="rw") as rival:
                    with self.assertRaises(sqlite3.OperationalError) as busy:
                        rival.execute("BEGIN IMMEDIATE")
                    self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                entries = {p.name for p in self.data.iterdir()}
                self.assertTrue({_APP, _LEASE} <= entries <= {_APP, _LEASE, _LEASE + "-journal"})
                self.assertFalse((self.vendor / self.leaf).exists())
                snapshots.append(self.original_snapshot())
            return publish(stage, final)

        self.api.publish.side_effect = at_publish
        with self.running() as (app, client):
            ident, decoy = self.create_pair(client)
            snapshots.append(self.original_snapshot())
            self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
            self.assertFalse(app.request_backup_and_close("backup-other", confirmed=True))
            self.assertFalse(app.request_close())
            self.join(app)
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.COPIED)
        self.assertEqual(snapshots, [self.original_snapshot()] * 2)
        out = self.vendor / self.leaf
        self.assertEqual({p.name for p in out.iterdir()}, {_APP})
        self.assertFalse((self.vendor / "backup-other").exists())
        with self.database(out / _APP) as copied, self.database(self.data / _APP) as original:
            for db in (copied, original):
                self.assertEqual(db.execute("SELECT id,title FROM assistant_threads ORDER BY id").fetchall(),
                                 sorted([(ident, self.title), (decoy, self.title)]))
                for key, text in ((ident, "正文来自原会话 O"), (decoy, "正文只属于同名对照 D")):
                    self.assertEqual(db.execute(
                        "SELECT text FROM assistant_messages WHERE thread_id=? AND role='user'", (key,)
                    ).fetchall(), [(text,)])
                self.assertEqual(db.execute("SELECT 1 FROM assistant_mobile_turn_origins").fetchall(), [])
            self.assertEqual(copied.execute("SELECT id,thread_id,text FROM assistant_messages ORDER BY id").fetchall(),
                             original.execute("SELECT id,thread_id,text FROM assistant_messages ORDER BY id").fetchall())
            self.assertEqual({row[0] for row in copied.execute("SELECT name FROM sqlite_schema WHERE type='table'")},
                             backup._TABLES)
            self.assertTrue(all(copied.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None
                                for table in backup._MUST_BE_EMPTY))

    def test_explicit_lazy_recurring_template_backup_contains_no_dispatch_grant(self):
        from assistant_store import AssistantStore
        from windows_ordinary_backup_schema import V4
        path = "/api/assistant/recurring"
        with self.running() as (app, client):
            epoch = client.request(path)["epoch"]
            rule = client.request(path, {"op":"create", "epoch":epoch, "id":"a"*32,
                                         "text":"local weekly", "zone":"UTC", "minute":"09:00",
                                         "weekday":0})["rule"]
            self.assertTrue(rule["active"])
            self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.COPIED)
        raw = self.vendor / self.leaf / _APP
        with self.database(raw) as copied:
            self.assertEqual(backup._schema(copied), V4)
            self.assertEqual(copied.execute("SELECT text FROM assistant_recurring_rules").fetchall(),
                             [("local weekly",)])
        # Reopen a disposable independent copy; the protected backup stays read-only.
        from pathlib import Path
        from tempfile import TemporaryDirectory
        dest = Path(self.enterContext(TemporaryDirectory())) / "standalone-test-copy.sqlite"
        dest.write_bytes(raw.read_bytes())
        with closing(AssistantStore(dest)) as restored:
            state = restored.recurring_rules()
            self.assertNotEqual(state["epoch"], epoch)
            self.assertFalse(state["rules"][0]["active"])
            self.assertEqual(restored.tick("2099-03-03T10:00:00+00:00"), [])
            self.assertEqual(restored.alerts(), [])

    def test_accepted_http_write_waits_without_copy_until_response_finishes(self):
        entered, release = Event(), Event()
        failures, accepted = [], []

        def before_reply(handler, status):
            if handler.path == self.endpoint and status == 200:
                entered.set()
                if not release.wait(4):
                    raise AssertionError("synthetic reply barrier not released")

        with self.running(before_reply=before_reply) as (app, client):
            def request():
                try:
                    accepted.append(client.request(self.endpoint, {"title": self.title})["id"])
                except Exception as exc:
                    failures.append(exc)

            call = Thread(target=request)
            call.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
                self.assertIs(app.backup_state, runtime.OrdinaryBackupState.WAITING)
                self.assertFalse((self.vendor / self.leaf).exists())
                self.assertTrue(app._thread.is_alive())
            finally:
                release.set()
                call.join(5)
        self.assertFalse(call.is_alive())
        self.assertEqual(failures, [])
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.COPIED)
        with self.database(self.vendor / self.leaf / _APP) as copied:
            self.assertEqual(copied.execute("SELECT id FROM assistant_threads").fetchall(),
                             [(ident,) for ident in accepted])
        self.assertEqual(len(accepted), 1)

    def test_existing_destination_is_not_changed(self):
        with self.running() as (app, client):
            self.create_pair(client)
            snapshot = self.original_snapshot()
            (self.vendor / self.leaf).mkdir()
            sentinel = self.vendor / self.leaf / "do-not-touch"
            sentinel.write_bytes(b"existing synthetic destination")
            self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_CONFIRMED)
        self.assertEqual(list(sentinel.parent.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"existing synthetic destination")
        self.assertEqual(self.original_snapshot(), snapshot)

    def test_new_target_created_before_publish_is_never_replaced(self):
        publish = self.actual.publish
        collisions = []

        def at_publish(staged, final):
            if str(final).endswith(self.leaf):
                original_dir = self.vendor / self.leaf
                original_dir.mkdir()
                (original_dir / "operator-choice").write_bytes(b"original bytes")
                collisions.append(original_dir)
            return publish(staged, final)

        self.api.publish.side_effect = at_publish
        with self.running() as (app, client):
            self.create_pair(client)
            snapshot = self.original_snapshot()
            self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_CONFIRMED)
        (existing,) = collisions
        self.assertEqual([p.name for p in existing.iterdir()], ["operator-choice"])
        self.assertEqual((existing / "operator-choice").read_bytes(), b"original bytes")
        self.assertEqual(self.original_snapshot(), snapshot)

    def test_budget_exhaustion_leaves_only_private_unpublished_stage(self):
        def clock():
            # Advance only after creation of the disposable stage starts.
            return (backup._COPY_SECONDS + 1 if any(
                p.name.startswith(".ordinary-backup-unpublished-") for p in self.vendor.iterdir()
            ) else 0)

        with patch.object(backup, "monotonic", side_effect=clock), self.running() as (app, client):
            self.create_pair(client)
            snapshot = self.original_snapshot()
            self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_CONFIRMED)
        self.assertFalse((self.vendor / self.leaf).exists())
        self.assertEqual(self.original_snapshot(), snapshot)
        self.assertEqual(self.api.publish.call_count, 1)  # Source creation only.

    def test_pending_local_action_records_are_not_copied(self):
        with self.running() as (app, client):
            client.request("/api/assistant/actions", {"title": "合成预览", "text": "不批准、不执行"})
            snapshot = self.original_snapshot()
            self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_CONFIRMED)
        self.assertEqual(list(self.vendor.iterdir()), [self.data])
        self.assertEqual(self.original_snapshot(), snapshot)

    def test_drained_native_once_chat_refuses_before_stage_and_keeps_original(self):
        # Real offline runtime/SQLite. Synthetic reply enters the store only;
        # not a model call or a Windows desktop activation of native turns.
        from uuid import uuid4
        with self.running() as (app, client):
            original, decoy = self.create_pair(client)
            store = self.stores[1]
            op, scope = str(uuid4()), b'N' * 32
            self.assertTrue(store.begin_native_model_turn(original, op, "一次性合成问题",
                                                          origin_binding=scope)["created"])
            claim = store.claim_native_model_turn(original, op, origin_binding=scope)
            ack = store.complete_native_model_turn(original, op, claim["attempt_id"], "一次性合成回复",
                                                   origin_binding=scope)
            self.assertEqual(ack, {"state": "complete", "attempts": 1, "retryable": False})
            self.assertEqual([m["text"] for m in store.history(original)][-2:],
                             ["一次性合成问题", "一次性合成回复"])
            self.assertFalse(any("一次性" in m["text"] for m in store.model_history(original)))
            self.assertFalse(any("一次性" in m["text"] for m in store.history(decoy)))
            snapshot = self.original_snapshot()
            with patch.object(backup, "_one_private_file", wraps=backup._one_private_file) as stage:
                self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
                self.join(app)
                stage.assert_not_called()
        self.assertTrue(app.closed_and_stopped())
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_CONFIRMED)
        self.assertEqual(list(self.vendor.iterdir()), [self.data])
        self.assertEqual(self.original_snapshot(), snapshot)
        self.assertEqual(self.api.publish.call_count, 1)  # Fresh source only; no backup published.
        with self.database(self.data / _APP) as db:
            self.assertEqual(db.execute("SELECT operation_id FROM assistant_native_turn_origins").fetchall(),
                             [(op,)])

    def test_publish_can_leave_final_but_post_publish_open_failure_never_receipts_success(self):
        open_directory = self.api.open_directory.side_effect

        def fail_final(path, **kwargs):
            if path == str(self.vendor / self.leaf):
                raise OSError("synthetic post-publication confirmation unavailable")
            return open_directory(path, **kwargs)

        self.api.open_directory.side_effect = fail_final
        with self.running() as (app, client):
            ident, decoy = self.create_pair(client)
            snapshot = self.original_snapshot()
            self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_CONFIRMED)
        self.assertEqual(self.original_snapshot(), snapshot)
        final = self.vendor / self.leaf
        self.assertEqual([p.name for p in final.iterdir()], [_APP])
        # Only the test inspects the uncertain copy. Product never claims it
        # is verified, erases it, adopts it, or re-runs the snapshot.
        with self.database(final / _APP) as candidate:
            self.assertEqual(candidate.execute("SELECT id FROM assistant_threads ORDER BY id").fetchall(),
                             sorted([(ident,), (decoy,)]))

    def test_busy_source_never_publishes_or_changes_originals(self):
        with self.running() as (app, client):
            self.create_pair(client)
            snapshot = self.original_snapshot()
            with self.database(self.data / _APP, mode="rw") as writer:
                # Hold a normal SQLite exclusive transaction without DML.
                writer.execute("BEGIN EXCLUSIVE")
                self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
                self.join(app)
                writer.rollback()
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_CONFIRMED)
        self.assertEqual(list(self.vendor.iterdir()), [self.data])
        self.assertEqual(self.original_snapshot(), snapshot)

    def test_uncatalogued_schema_is_not_copied(self):
        with self.running() as (app, client):
            self.create_pair(client)
            with self.database(self.data / _APP, mode="rw") as db:
                db.execute("CREATE TABLE unreviewed_local_table(one INTEGER)")
            snapshot = self.original_snapshot()
            self.assertTrue(app.request_backup_and_close(self.leaf, confirmed=True))
        self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_CONFIRMED)
        self.assertEqual(list(self.vendor.iterdir()), [self.data])
        self.assertEqual(self.original_snapshot(), snapshot)

    def test_disabled_unconfirmed_or_nonlocal_name_never_starts_backup(self):
        for invalid in ("data", "../backup-parent", "C:/backup-other", "backup-设备", "backup-"):
            with self.assertRaises(ValueError):
                backup._backup_leaf(invalid)
        with self.running(enabled=False) as (app, _):
            with self.assertRaises(ValueError):
                app.request_backup_and_close(self.leaf, confirmed=True)
            self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_REQUESTED)
            self.assertIs(app.signal.state(), Shutdown.RUNNING)
        self.assertEqual(list(self.vendor.iterdir()), [self.data])

    def test_not_confirmed_does_not_change_a_live_enabled_session(self):
        with self.running() as (app, _):
            with self.assertRaises(ValueError):
                app.request_backup_and_close(self.leaf, confirmed=1)
            self.assertIs(app.backup_state, runtime.OrdinaryBackupState.NOT_REQUESTED)
            self.assertIs(app.signal.state(), Shutdown.RUNNING)
        self.assertEqual(list(self.vendor.iterdir()), [self.data])
