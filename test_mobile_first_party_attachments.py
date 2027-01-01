"""Native first-party admission against actual private SQLite/Workbench, synthetic text only."""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from inbox import Inbox
from mobile_first_party_attachments import (
    MAX_ATTACHMENT_COUNT, MobileAttachmentReceipt,
    open_first_party_attachment_admission,
)
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_pairing_owner import PairedPhone
from mobile_readonly_protocol import TrustedMobileEndpoint
from server import FILE_LIMIT, Workbench


COMMAND = "查原文字段：编号、负责人、截止日期"
FILES = (
    ("第一份.txt", "编号：A001\n".encode()),
    ("附件2.log", "负责人：甲\r\n".encode()),
    ("第三份.txt", "截止日期：周五\n".encode()),
)


@contextmanager
def _observe_final_replay(intake):
    """Only time the synthetic replay's existing calls. Never record arguments or values."""
    phases = {}
    start = monotonic()

    def stamp(label, value):
        # One bounded entry per static phase, no SQL, file, session or clock values.
        phases[label] = ("unavailable" if value is None or value is False else "ok",
                         round((monotonic() - start) * 1000))

    def observed_context(original, label):
        @contextmanager
        def wrapped(*args, **kwargs):
            with original(*args, **kwargs) as value:
                stamp(label, value)
                yield value
        return wrapped

    def observed_call(original, label):
        def wrapped(*args, **kwargs):
            try:
                value = original(*args, **kwargs)
            except Exception:
                phases[label] = ("raised", round((monotonic() - start) * 1000))
                raise
            stamp(label, value)
            return value
        return wrapped

    with ExitStack() as hooks:
        for subject, name, label, wrap in (
            (intake, "_section", "mobile_writer", observed_context),
            (intake, "_grant_and_device", "current_grant", observed_call),
            (intake, "_app", "workbench_gate", observed_context),
            (intake, "_task", "current_task", observed_call),
            (intake._port, "_take", "writer_proof", observed_call),
            (intake, "_use_native", "native_check", observed_call),
        ):
            hooks.enter_context(patch.object(subject, name, new=wrap(getattr(subject, name), label)))
        yield phases
        phases["elapsed_ms"] = round((monotonic() - start) * 1000)


class NativeAttachmentAdmissionTest(TestCase):
    def setUp(self):
        self.room = Path(self.enterContext(TemporaryDirectory(prefix="dot-three-file-admission-")))
        self.db = self.room / "chat.sqlite"
        self.app = self.workbench = self.workspace = self.intake = None
        self.enterContext(patch("server.ask_model", side_effect=AssertionError("model traffic is forbidden")))
        self.addCleanup(self._stop)
        self._start()
        self.thread = self.app.new_thread("本机会话一")["id"]
        self.other_thread = self.app.new_thread("本机会话二")["id"]

    def _start(self):
        self.live = True
        self.app = AssistantStore(self.db)
        self.workbench = Workbench(self.db, model="synthetic-never-invoked", model_port=1)
        self.workspace = open_mobile_owner_workspace(
            enabled=True, assistant=self.app, workbench=self.workbench,
            private_transport_ready=lambda: self.live,
            verify_private_directory=lambda candidate: candidate.parent.samefile(self.room))

    def _stop(self):
        if self.intake is not None:
            self.intake.close()
            self.intake = None
        if self.workspace is not None:
            self.assertTrue(self.workspace.stop())
            self.workspace = None
        if self.workbench is not None:
            self.workbench.close()
            self.workbench = None
        if self.app is not None:
            self.app.close()
            self.app = None

    def _open(self):
        self.intake = open_first_party_attachment_admission(
            enabled=True, workspace=self.workspace, assistant=self.app, thread_id=self.thread)
        self.assertIsNotNone(self.intake)
        return self.intake

    def pair(self, *, thread=None, share=True):
        store = self.workspace._sessions
        pending = store.claim_invite(store.new_invite())
        self.assertTrue(store.approve_pair(store.pending_pair().pair_id, pending.comparison_code))
        secret = store.redeem_claim(pending.claim_secret)
        self.assertIsNotNone(secret)
        if share:
            self.assertTrue(self.workspace.replace_status_scope(
                secret.device_id, thread_ids=frozenset({thread or self.thread}), confirmed=True))
        return secret

    def task(self, count=3, *, instruction=COMMAND, thread=None, linked=True):
        made = self.workbench.new({"instruction": instruction, "expected": count})["batch_id"]
        if linked:
            self.workbench.link_chat_task(thread or self.thread, {"task_id": made})
        return made

    def grant(self, phone, task, *, expected=3, thread=None, confirmed=True):
        return self.intake.grant(PairedPhone(phone.device_id), task_id=task,
                                 thread_id=thread or self.thread, expected=expected, confirmed=confirmed)

    def send(self, phone, task, grant, event=None, doc=None, **overrides):
        filename, data = doc if doc is not None else FILES[0]
        args = {"thread_id": self.thread, "task_id": task, "expected": 3,
                "event_id": event or str(uuid4()), "filename": filename, "data": data,
                "session_secret": phone.session_secret, "csrf_secret": phone.csrf_secret,
                "grant_reference": grant.reference}
        return self.intake.receive(**(args | overrides))

    def finish(self, task):
        until = monotonic() + 4
        while monotonic() < until:
            data = self.workbench.status(task)
            if data["state"] in ("complete", "failed"):
                self.assertEqual(data["state"], "complete")
                return data
            sleep(.008)
        self.fail("literal task did not reach its terminal local outcome")

    def count(self, task):
        with self.workbench.lock:
            db = self.workbench.db
            return tuple(db.execute(f"SELECT count(*) FROM {table} WHERE {column}=?", (task,)).fetchone()[0]
                         for table, column in (("files", "batch_id"), ("outbox", "batch_id"),
                                               ("workbench_tasks", "id"), ("assistant_task_alerts", "task_id")))

    def test_default_off_is_inert_and_mismatched_workspaces_never_open(self):
        for disabled in (False, None, 1, "yes"):
            self.assertIsNone(open_first_party_attachment_admission(enabled=disabled,
                                                                    workspace=object(), assistant=object()))
        with self.workspace._sessions._tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master WHERE "
                                        "name LIKE 'mobile_attachment_%'").fetchone()[0], 0)
        outside = AssistantStore(self.room / "different.sqlite")
        try:
            self.assertIsNone(open_first_party_attachment_admission(enabled=True, workspace=self.workspace,
                                                                    assistant=outside, thread_id=self.thread))
        finally:
            outside.close()
        self.assertIsNone(open_first_party_attachment_admission(enabled=True, workspace=self.workspace,
                                                                assistant=self.app, thread_id="f" * 32))

    def test_three_actual_uploads_make_one_outbox_result_and_notice_across_restart(self):
        self._open()
        phone = self.pair()
        task = self.task()
        grant = self.grant(phone, task)
        self.assertIsNotNone(grant)
        self.assertNotIn(grant.reference, repr(grant))
        events = [str(uuid4()) for _ in range(3)]
        with patch("server.ask_model", side_effect=AssertionError("model traffic not allowed")) as provider:
            for index, doc in enumerate(FILES[:2]):
                self.assertEqual(self.send(phone, task, grant, events[index], doc),
                                 MobileAttachmentReceipt(3, index+1, "collecting", False))
                duplicate = self.send(phone, task, grant, events[index], doc)
                self.assertEqual(duplicate, MobileAttachmentReceipt(3, index+1, "collecting", True))
                self.assertEqual(self.count(task), (index+1, 0, 1, 0))
            receipt = self.send(phone, task, grant, events[2], FILES[2])
            self.assertEqual(asdict(receipt), {"expected": 3, "received": 3, "state": "queued",
                                               "duplicate": False})
            with _observe_final_replay(self.intake) as phases:
                duplicate = self.send(phone, task, grant, events[2], FILES[2])
            self.assertEqual(duplicate, MobileAttachmentReceipt(3, 3, "queued", True),
                             f"final duplicate receipt; cumulative ms: {phases}")
            self.assertIsNone(self.send(phone, task, grant))
            finished = self.finish(task)
            self.assertEqual(finished["result"]["mode"], "literal-fields")
            for position, (name, text) in enumerate(FILES, 1):
                self.assertIn(f"附件 {position} · {name}", finished["result"]["text"])
                self.assertIn(text.decode().strip(), finished["result"]["text"])
            exported = self.workbench.export_result(task)
            self.assertEqual(self.count(task), (3, 1, 1, 1))
            self._stop()
            self._start()
            self._open()
            repaired = self.pair()
            self.assertNotEqual(repaired.device_id, phone.device_id)
            self.assertIsNone(self.send(phone, task, grant, events[2], FILES[2]))
            self.assertIsNone(self.grant(repaired, task), "completed tasks cannot accept new grants")
            self.assertEqual(self.workbench.status(task), finished)
            self.assertEqual(self.workbench.export_result(task), exported)
            self.assertEqual(self.count(task), (3, 1, 1, 1))
            provider.assert_not_called()

    def test_chat_or_status_consent_is_not_attachment_authority_and_scope_is_exact(self):
        self._open()
        phone, other = self.pair(), self.pair()
        no_status = self.pair(share=False)
        endpoint = TrustedMobileEndpoint("https://127.0.0.1:51143")
        model = MobileModelLiveConsent(self.workspace._grants, endpoint=endpoint, binding_key=b"x" * 32,
                                       enabled=True)
        send_consent = model.grant_send(phone.device_id, self.thread, confirmed=True)
        self.assertIsNotNone(send_consent)
        exact = self.task()
        self.assertIsNone(self.send(phone, exact, send_consent))
        for invalid in (False, None, 1):
            self.assertIsNone(self.grant(phone, exact, confirmed=invalid))
        self.assertIsNone(self.grant(no_status, exact))
        self.assertIsNone(self.grant(phone, self.task(linked=False)))
        self.assertIsNone(self.grant(phone, self.task(thread=self.other_thread)))
        self.assertIsNone(self.grant(phone, self.task(instruction="请调用模型来分析附件")))
        self.assertIsNone(self.grant(phone, self.task(instruction="附件里的「负责人」是谁？")))
        self.assertIsNone(self.grant(phone, self.task(instruction="附件中字段编号是多少？")))
        self.assertIsNone(self.grant(phone, self.task(instruction="查原文字段：编号、编号")))
        self.assertIsNone(self.grant(phone, self.task(count=None), expected=None))
        self.assertIsNone(self.grant(phone, self.task(count=MAX_ATTACHMENT_COUNT+1),
                                     expected=MAX_ATTACHMENT_COUNT+1))
        self.assertIsNone(self.grant(phone, exact, expected=2))
        grant = self.grant(phone, exact)
        self.assertIsNotNone(grant)
        self.assertIsNone(self.grant(other, exact))
        self.assertIsNone(self.grant(phone, exact))
        adjacent = self.task()
        for spoof in ({"csrf_secret": other.csrf_secret}, {"thread_id": self.other_thread},
                      {"task_id": adjacent}, {"expected": 2}, {"expected": True},
                      {"grant_reference": other.session_secret}, {"event_id": "caller-controlled string"}):
            with self.subTest(fields=tuple(spoof)):
                self.assertIsNone(self.send(phone, exact, grant, **spoof))
        self.assertIsNone(self.send(other, exact, grant))
        self.assertEqual(self.count(exact), (0, 0, 1, 0))
        self.assertEqual(self.count(adjacent), (0, 0, 1, 0))

    def test_content_filenames_limits_and_replayed_payload_conflicts_are_not_admitted(self):
        self._open()
        phone, task = self.pair(), self.task()
        grant = self.grant(phone, task)
        rejected = (("../name.txt", b"printable"), ("C:name.log", b"printable"),
                    ("x\\name.txt", b"printable"), ("fold/name.txt", b"printable"),
                    ("x:y.txt", b"printable"), ("not-supported.pdf", b"printable"),
                    ("false.csv", b"header,1"), ("blank.txt", b" \n"), ("x.txt", b"\xff\x80"),
                    ("x.txt", b"hello\x00 there"), ("x.txt", b"foo\rbar"), ("x.txt", b"a"*(FILE_LIMIT+1)),
                    ("x.txt", "old\u202econtent".encode()), ("y\u202e.txt", b"safe"), ("z.txt", bytearray(b"text")))
        with patch.object(self.workbench, "_apply_native_attachment",
                          side_effect=AssertionError("invalid content reached Workbench")):
            for name, raw in rejected:
                self.assertIsNone(self.send(phone, task, grant, doc=(name, raw)))
        self.assertEqual(self.count(task), (0, 0, 1, 0))
        op = str(uuid4())
        self.assertIsNotNone(self.send(phone, task, grant, op))
        self.assertIsNone(self.send(phone, task, grant, op, doc=(FILES[0][0], b"changed content")))
        self.assertIsNone(self.send(phone, task, grant, op, doc=("different.txt", FILES[0][1])))
        self.assertEqual(self.count(task), (1, 0, 1, 0))

    def test_only_same_device_fresh_grant_can_complete_its_own_partial_rows(self):
        self._open()
        phone, other = self.pair(), self.pair()
        task, op = self.task(), str(uuid4())
        first = self.grant(phone, task)
        self.assertIsNotNone(self.send(phone, task, first, op))
        self.assertFalse(self.intake.revoke(PairedPhone(other.device_id), thread_id=self.thread,
                                           task_id=task, confirmed=True))
        self.assertTrue(self.intake.revoke(PairedPhone(phone.device_id), thread_id=self.thread,
                                          task_id=task, confirmed=True))
        self.assertIsNone(self.send(phone, task, first, op))
        self.assertIsNone(self.grant(other, task))
        self.intake.close()
        self._open()  # discard in-process adapter state, retain exact live pairing
        self.assertIsNone(self.send(phone, task, first, op))
        fresh = self.grant(phone, task)
        self.assertIsNotNone(fresh)
        self.assertNotEqual(fresh.reference, first.reference)
        self.assertIsNone(self.send(phone, task, first, op))
        self.assertEqual(self.send(phone, task, fresh, op), MobileAttachmentReceipt(3, 1, "collecting", True))
        self.assertIsNotNone(self.send(phone, task, fresh, doc=FILES[1]))
        self.assertIsNotNone(self.send(phone, task, fresh, doc=FILES[2]))
        self.assertEqual(self.finish(task)["result"]["mode"], "literal-fields")
        self.assertEqual(self.count(task), (3, 1, 1, 1))

    def test_partial_batch_survives_full_workspace_restart_but_repair_cannot_take_over(self):
        self._open()
        original = self.pair()
        task = self.task()
        old = self.grant(original, task)
        self.assertIsNotNone(self.send(original, task, old))
        before = self.workbench.status(task)
        self._stop()
        self._start()
        self._open()
        replacement = self.pair()
        self.assertNotEqual(replacement.device_id, original.device_id)
        self.assertIsNone(self.send(original, task, old))
        self.assertIsNone(self.grant(replacement, task))
        with self.assertRaisesRegex(ValueError, "reserved native source"):
            self.workbench.upload(task, self._desktop_payload())
        with self.assertRaisesRegex(ValueError, "reserved native source"):
            self.workbench.start(task)
        self.assertEqual(self.workbench.status(task), before)
        self.assertEqual(self.count(task), (1, 0, 1, 0))

    def test_mixed_and_modified_owner_files_fail_closed(self):
        self._open()
        phone = self.pair()
        mixed = self.task()
        self.workbench.upload(mixed, {"event_id": "ordinary-desktop", "filename": "ordinary.txt",
                                      "data": b64encode(b"not from the phone").decode()})
        self.assertIsNone(self.grant(phone, mixed))
        task = self.task()
        grant = self.grant(phone, task)
        self.assertIsNotNone(self.send(phone, task, grant))
        with self.workbench.lock:
            self.workbench.db.execute("UPDATE files SET filename=? WHERE batch_id=?",
                                      ("renamed-without-new-proof.txt", task))
        self.assertIsNone(self.send(phone, task, grant, doc=FILES[1]))
        self.assertTrue(self.intake.revoke(PairedPhone(phone.device_id), thread_id=self.thread,
                                          task_id=task, confirmed=True))
        self.assertIsNone(self.grant(phone, task), "unsigned prior row changes cannot inherit consent")
        self.assertEqual(self.count(task), (1, 0, 1, 0))

    def test_mobile_transaction_serializes_an_independent_unpair_against_upload(self):
        self._open()
        phone = self.pair()
        task = self.task()
        grant = self.grant(phone, task)
        entered, release, revoking = Event(), Event(), Event()
        upload = self.workbench._apply_native_attachment

        def bounded_upload(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise ValueError("test did not release the synthetic upload")
            return upload(*args, **kwargs)

        def unpair():
            revoking.set()
            # This calls its own SQLite connection, not the adapter's owner lock.
            return self.workspace._sessions.revoke(phone.device_id)

        with patch.object(self.workbench, "_apply_native_attachment", side_effect=bounded_upload):
            with ThreadPoolExecutor(max_workers=2) as worker:
                pending = worker.submit(self.send, phone, task, grant)
                try:
                    self.assertTrue(entered.wait(2))
                    revoked = worker.submit(unpair)
                    self.assertTrue(revoking.wait(1))
                    self.assertFalse(revoked.done())
                finally:
                    release.set()
                self.assertEqual(pending.result(2), MobileAttachmentReceipt(3, 1, "collecting", False))
                self.assertTrue(revoked.result(2))
        self.assertIsNone(self.send(phone, task, grant))
        self.assertEqual(self.count(task), (1, 0, 1, 0))

    def test_lost_receipt_after_app_commit_recovers_without_rewriting_or_redelivering(self):
        self._open()
        phone, task = self.pair(), self.task()
        grant = self.grant(phone, task)
        self.assertIsNotNone(self.send(phone, task, grant, doc=FILES[0]))
        self.assertIsNotNone(self.send(phone, task, grant, doc=FILES[1]))
        last = str(uuid4())
        mobile_tx = self.workspace._sessions._tx

        @contextmanager
        def lost_release():
            with mobile_tx() as db:
                yield db
                # Workbench/Inbox already committed independently. Simulate
                # losing the admission response and rolling back mobile idle
                # bookkeeping immediately before the transaction release.
                raise sqlite3.OperationalError("synthetic failure after Inbox commit")

        with patch.object(self.workspace._sessions, "_tx", new=lost_release):
            self.assertIsNone(self.send(phone, task, grant, last, FILES[2]))
        self.assertEqual(self.finish(task)["result"]["mode"], "literal-fields")
        self.assertEqual(self.count(task), (3, 1, 1, 1))
        with patch.object(self.workbench.core, "_receive_locked",
                          side_effect=AssertionError("duplicate rewrites attachment")):
            self.assertEqual(self.send(phone, task, grant, last, FILES[2]),
                             MobileAttachmentReceipt(3, 3, "queued", True))
        self.assertEqual(self.count(task), (3, 1, 1, 1))

    def test_restart_after_queue_commit_before_worker_claim_resumes_one_local_delivery(self):
        self._open()
        phone, task = self.pair(), self.task()
        grant = self.grant(phone, task)
        last = str(uuid4())
        with patch.object(self.workbench, "_claim", return_value=None):
            self.assertIsNotNone(self.send(phone, task, grant, doc=FILES[0]))
            self.assertIsNotNone(self.send(phone, task, grant, doc=FILES[1]))
            self.assertEqual(self.send(phone, task, grant, last, FILES[2]),
                             MobileAttachmentReceipt(3, 3, "queued", False))
            self.assertEqual(self.count(task), (3, 1, 1, 0))
            self.assertEqual(self.workbench.status(task)["state"], "queued")
            self._stop()
        self._start()
        self._open()
        self.assertIsNone(self.send(phone, task, grant, last, FILES[2]))
        self.assertEqual(self.finish(task)["result"]["mode"], "literal-fields")
        self.assertEqual(self.count(task), (3, 1, 1, 1))

    def test_a_contended_workbench_fails_without_a_partial_write_then_exact_retry_works(self):
        self._open()
        phone, task = self.pair(), self.task()
        grant = self.grant(phone, task)
        event = str(uuid4())
        with ThreadPoolExecutor(max_workers=1) as worker:
            with self.workbench.lock:
                delayed = worker.submit(self.send, phone, task, grant, event)
                self.assertIsNone(delayed.result(1))
                self.assertEqual(self.count(task), (0, 0, 1, 0))
        self.assertEqual(self.send(phone, task, grant, event),
                         MobileAttachmentReceipt(3, 1, "collecting", False))

    def _desktop_payload(self, event_id="desktop-event"):
        return {"event_id": event_id, "filename": "ordinary.txt",
                "data": b64encode(b"local desktop bytes").decode()}

    def _task_scope(self, task):
        with self.workbench.lock:
            return self.workbench.scope(self.workbench.row(task)["thread"])

    def test_desktop_upload_start_and_prefix_cannot_bypass_native_reservation(self):
        self._open()
        phone, task = self.pair(), self.task()
        grant = self.grant(phone, task)
        self.assertIsNotNone(grant)
        self.assertEqual(self.count(task), (0, 0, 1, 0))
        with self.assertRaisesRegex(ValueError, "reserved native source"):
            self.workbench.upload(task, self._desktop_payload("fp-attachment-v1:" + str(uuid4())) |
                                  {"native": True, "proof": grant.reference})
        with self.assertRaisesRegex(ValueError, "reserved native source"):
            self.workbench.start(task)
        self.assertIsNotNone(self.send(phone, task, grant))
        event = self.workbench.status(task)["files"][0]["event_id"]
        with self.assertRaisesRegex(ValueError, "reserved native source"):
            self.workbench.upload(task, {"event_id": event, "filename": FILES[0][0],
                                          "data": b64encode(FILES[0][1]).decode()})
        self.assertIsNotNone(self.send(phone, task, grant, doc=FILES[1]))
        self.assertIsNotNone(self.send(phone, task, grant, doc=FILES[2]))
        self.assertEqual(self.finish(task)["result"]["mode"], "literal-fields")
        self.assertEqual(self.count(task), (3, 1, 1, 1))

        # Even a standalone Inbox that creates a different collecting batch
        # in the same scope cannot redirect Workbench.upload(old_task_id).
        separate = Inbox(self.db)
        try:
            scope = self._task_scope(task)
            later = separate.begin(scope, "independent Inbox", expected=1)
            with self.assertRaisesRegex(ValueError, "reserved native source"):
                self.workbench.upload(task, self._desktop_payload("not-native"))
            self.assertEqual(separate.status(scope, later)["files"], [])
            self.assertEqual(separate.receive(scope, "normal", "normal.txt", b"normal")["state"], "queued")
        finally:
            separate.close()
        other = self.task(count=1)
        self.assertIsNotNone(self.workbench.upload(other, self._desktop_payload()))
        self.assertEqual(self.finish(other)["result"]["mode"], "literal-fields")
        self.assertEqual(self.count(other), (1, 1, 1, 1))

    def test_reserve_wins_against_second_legacy_inbox_connection(self):
        self._open()
        phone, task = self.pair(), self.task()
        scope = self._task_scope(task)
        separate = Inbox(self.db)
        entered, appending, release = Event(), Event(), Event()
        reserve = self.workbench.core._reserve_native_locked

        def pause_reservation(spec):
            entered.set()  # Existing application writer already acquired.
            if not release.wait(3):
                raise ValueError("fixture did not release the reserved writer")
            return reserve(spec)

        def desktop():
            appending.set()
            return separate.receive(scope, "direct-extra", "ordinary.txt", b"ordinary")

        try:
            with patch.object(self.workbench.core, "_reserve_native_locked", side_effect=pause_reservation):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    choosing = pool.submit(self.grant, phone, task)
                    self.assertTrue(entered.wait(2))
                    try:
                        legacy = pool.submit(desktop)
                        self.assertTrue(appending.wait(1))
                        self.assertFalse(legacy.done())
                    finally:
                        release.set()
                    self.assertIsNotNone(choosing.result(3))
                    with self.assertRaisesRegex(ValueError, "reserved native source"):
                        legacy.result(2)
            self.assertEqual(self.count(task), (0, 0, 1, 0))
        finally:
            separate.close()

    def test_existing_legacy_write_wins_without_overwriting_or_reserving(self):
        self._open()
        phone, task = self.pair(), self.task()
        scope = self._task_scope(task)
        separate = Inbox(self.db)
        entered, sequence, release = Event(), Event(), Event()
        original = separate._receive_locked

        def pause_append(*args, **kwargs):
            result = original(*args, **kwargs)
            entered.set()  # Legacy connection appended but has not committed.
            if not release.wait(3):
                raise ValueError("fixture did not release the legacy writer")
            return result

        def mobile():
            sequence.set()
            return self.grant(phone, task)

        try:
            with patch.object(separate, "_receive_locked", side_effect=pause_append):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    legacy = pool.submit(separate.receive, scope, "direct-first", "ordinary.txt", b"ordinary")
                    self.assertTrue(entered.wait(2))
                    try:
                        choosing = pool.submit(mobile)
                        self.assertTrue(sequence.wait(1))
                        self.assertFalse(choosing.done())
                    finally:
                        release.set()
                    self.assertEqual(legacy.result(2)["ready"], 1)
                    self.assertIsNone(choosing.result(2))
            self.assertEqual(self.workbench.upload(task, self._desktop_payload())["ready"], 2)
            self.assertEqual(self.count(task), (2, 0, 1, 0))
        finally:
            separate.close()

    def test_grant_expiring_while_waiting_for_app_writer_cannot_be_used(self):
        self._open()
        phone, task = self.pair(), self.task()
        grant = self.grant(phone, task)
        entered = Event()
        separate = Inbox(self.db)
        action = self.workbench._apply_native_attachment
        now = [grant.expires_at - 1]

        def after_native_check(*args):
            entered.set()  # the native proof exists; app writer is still busy
            return action(*args)

        try:
            with patch.object(self.workspace._sessions, "_now", side_effect=lambda: now[0]), patch.object(
                    self.workbench, "_apply_native_attachment", side_effect=after_native_check):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    with separate._transaction(write=True):
                        result = pool.submit(self.send, phone, task, grant)
                        self.assertTrue(entered.wait(2))
                        self.assertFalse(result.done())
                        now[0] = grant.expires_at
                    self.assertIsNone(result.result(2))
            self.assertEqual(self.count(task), (0, 0, 1, 0))
        finally:
            separate.close()

    def test_one_use_proof_and_reserved_fingerprint_block_forged_or_changed_intake(self):
        self._open()
        phone, task = self.pair(), self.task()
        grant = self.grant(phone, task)
        actual = self.workbench._apply_native_attachment
        recorded = []

        def remember(port, proof):
            recorded.append((port, proof))
            return actual(port, proof)

        with patch.object(self.workbench, "_apply_native_attachment", side_effect=remember):
            self.assertIsNotNone(self.send(phone, task, grant))
        port, proof = recorded[-1]
        self.assertFalse(actual(port, proof), "consumed proof must not survive the local transaction")
        self.assertFalse(actual(port, object()))
        self.assertFalse(actual(grant.reference, "fp-attachment-v1:"))
        with self.workbench.lock:
            self.workbench.db.execute("UPDATE batches SET instruction=? WHERE id=?",
                                      ("查原文字段：不同字段", task))
        self.assertIsNone(self.send(phone, task, grant, doc=FILES[1]))
        self.assertEqual(self.count(task), (1, 0, 1, 0))

    def test_worker_never_reads_or_calls_model_after_reserved_instruction_changes(self):
        self._open()
        phone, task = self.pair(), self.task()
        grant = self.grant(phone, task)
        with patch.object(self.workbench, "_claim", return_value=None):
            for item in FILES:
                self.assertIsNotNone(self.send(phone, task, grant, doc=item))
            self.assertEqual(self.count(task), (3, 1, 1, 0))
            with self.workbench.lock:
                # Simulate local DB corruption outside the app's write APIs.
                self.workbench.db.execute("UPDATE batches SET instruction=? WHERE id=?",
                                          ("请调用模型解释正文", task))
        with patch.object(self.workbench.core, "read_bytes", side_effect=AssertionError("no attachment read")) as read:
            self.workbench.wake.set()
            end = monotonic() + 3
            while (status := self.workbench.status(task))["state"] not in ("failed", "complete"):
                self.assertLess(monotonic(), end)
                sleep(.008)
            self.assertEqual(status["state"], "failed")
            self.assertIn("未读取附件", status["error"])
            read.assert_not_called()
        self.assertEqual(self.count(task), (3, 1, 1, 1))

    def test_fence_survives_lost_grant_commit_and_empty_task_is_not_transferable(self):
        self._open()
        device, other, task = self.pair(), self.pair(), self.task()
        mobile_tx = self.workspace._sessions._tx

        @contextmanager
        def failed_grant_commit():
            with mobile_tx() as db:
                yield db
                raise sqlite3.OperationalError("synthetic lost commit after reserving an empty batch")

        with patch.object(self.workspace._sessions, "_tx", new=failed_grant_commit):
            self.assertIsNone(self.grant(device, task))
        self.assertEqual(self.count(task), (0, 0, 1, 0))
        with self.assertRaisesRegex(ValueError, "reserved native source"):
            self.workbench.upload(task, self._desktop_payload())
        self.assertIsNone(self.grant(other, task))
        self.assertIsNotNone(self.grant(device, task))

    def test_exact_expiry_and_status_revoke_deny_later_intake_before_store_access(self):
        self._open()
        phone, other = self.pair(), self.pair()
        task, other_task = self.task(), self.task()
        active = self.grant(phone, task)
        revocable = self.grant(other, other_task)
        self.assertTrue(self.workspace.replace_status_scope(
            other.device_id, thread_ids=frozenset(), confirmed=True))
        with patch.object(self.workbench, "_apply_native_attachment",
                          side_effect=AssertionError("revocation bypass")):
            self.assertIsNone(self.send(other, other_task, revocable))
            with patch.object(self.workspace._sessions, "_now",
                              side_effect=(active.expires_at - 1, active.expires_at)):
                self.assertIsNone(self.send(phone, task, active), "verify expiry again after app inspection")
            with patch.object(self.workspace._sessions, "_now", return_value=active.expires_at):
                self.assertIsNone(self.send(phone, task, active), "already expired before app inspection")
        self.assertEqual(self.count(task), (0, 0, 1, 0))
        self.assertEqual(self.count(other_task), (0, 0, 1, 0))
