"""Synthetic readers, real executor, deterministic owner-thread timer."""
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from threading import Event, Thread, get_ident
from unittest import TestCase

from windows_ordinary_backup_chat_catalog import _ChatCatalog, _ChatCatalogRow
from windows_ordinary_backup_preflight import _SelectedSnapshotBinding
from windows_ordinary_backup_preview_provider import BackupPreviewProvider


IDENT = "a" * 32
STAMP = "2026-01-01T00:00:00.000000+00:00"


def sample(leaf):
    binding = _SelectedSnapshotBinding(leaf, "synthetic", (), (), (), (), 1, bytes(32))
    return _ChatCatalog((_ChatCatalogRow(IDENT, "同名", STAMP, 1),), False, binding)


class Timer:
    def __init__(self):
        self.owner = get_ident()
        self.pending = {}

    def after(self, delay, fn):
        assert get_ident() == self.owner and delay > 0 and not self.pending
        key = object()
        self.pending[key] = fn
        return key

    def after_cancel(self, key):
        assert get_ident() == self.owner
        self.pending.pop(key)

    def tick(self):
        assert len(self.pending) == 1
        self.pending.popitem()[1]()


class Executor:
    def __init__(self, pool):
        self.pool = pool
        self.futures = []

    def submit(self, fn, *args):
        future = self.pool.submit(fn, *args)
        self.futures.append(future)
        return future


class ProviderTests(TestCase):
    def setUp(self):
        self.timer = Timer()
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.executor = Executor(self.pool)
        self.ran, self.got = [], []
        self.now = 0.0
        self.started, self.release = Event(), Event()
        self.addCleanup(self.release.set)

    def provider(self, read, reveal=None):
        self.bridge = BackupPreviewProvider(self.timer, self.executor,
                                           catalog_reader=read, chat_reader=reveal, clock=lambda: self.now)
        self.addCleanup(self.bridge.retire, closed=True)

    def gated(self, leaf, *, confirmed):
        self.ran.append((leaf, confirmed, get_ident()))
        if leaf == "backup-a":
            self.started.set()
            if not self.release.wait(3):
                raise AssertionError("worker was never released")
        return sample(leaf)

    def callback(self, name):
        return lambda result: self.got.append((name, result, get_ident()))

    def offer(self, leaf):
        self.bridge.read_catalog(leaf, confirmed=True, done=self.callback(leaf))

    def drain(self, index):
        self.assertIsNone(self.executor.futures[index].result(3))
        self.timer.tick()

    def test_reselect_coalesces_before_submit_and_does_not_deliver_retired_result(self):
        self.provider(self.gated)
        self.offer("backup-a")
        self.assertTrue(self.started.wait(2))
        self.timer.tick()  # Pending worker does not block or require a UI callback.
        stale = next(iter(self.timer.pending.values()))
        self.bridge.retire(closed=False)
        for n in range(30):
            self.offer(f"backup-opt-{n}")
            self.assertEqual(len(self.executor.futures), 1)
            self.bridge.retire(closed=False)
        self.offer("backup-b")
        stale()  # An after_cancel racing with an already-returned tick is harmless.
        self.assertEqual(len(self.timer.pending), 1)
        self.release.set()
        self.drain(0)
        self.assertEqual(self.got, [])
        self.drain(1)
        self.assertEqual([row[:2] for row in self.ran], [("backup-a", True), ("backup-b", True)])
        self.assertTrue(all(row[2] != self.timer.owner for row in self.ran))
        self.assertEqual(self.got, [("backup-b", sample("backup-b"), self.timer.owner)])
        self.assertEqual(self.timer.pending, {})

    def test_close_during_running_read_and_waiting_request_never_reenters_ui(self):
        self.provider(self.gated)
        self.offer("backup-a")
        self.assertTrue(self.started.wait(2))
        self.bridge.retire(closed=False)
        self.offer("backup-b")
        stale = next(iter(self.timer.pending.values()))
        self.bridge.retire(closed=True)
        self.release.set()
        self.assertIsNone(self.executor.futures[0].result(2))
        self.offer("backup-b")
        stale()
        self.assertEqual((len(self.executor.futures), self.got, self.timer.pending), (1, [], {}))

    def test_timeout_of_waiting_choice_does_not_start_it_or_publish_an_old_result(self):
        self.provider(self.gated)
        self.offer("backup-a")
        self.assertTrue(self.started.wait(2))
        self.bridge.retire(closed=False)
        self.offer("backup-b")
        self.now += 100
        self.timer.tick()
        self.assertEqual(self.got, [("backup-b", None, self.timer.owner)])
        self.assertEqual(len(self.executor.futures), 1)
        self.assertEqual(self.timer.pending, {})
        self.release.set()
        self.assertIsNone(self.executor.futures[0].result(2))
        # Recovery requires a fresh explicit request, not an automatic replay.
        self.offer("backup-c")
        self.timer.tick()
        self.drain(1)
        self.assertEqual([row[0] for row in self.ran], ["backup-a", "backup-c"])
        self.assertEqual(self.got[-1], ("backup-c", sample("backup-c"), self.timer.owner))

    def test_already_finished_but_undelivered_read_after_deadline_is_refused(self):
        self.provider(self.gated)
        self.offer("backup-c")
        self.assertIsNone(self.executor.futures[0].result(2))
        self.now += 100
        self.timer.tick()
        self.assertEqual(self.got, [("backup-c", None, self.timer.owner)])
        self.assertEqual(self.timer.pending, {})

    def test_cancel_before_executor_start_never_calls_reader(self):
        self.provider(self.gated)
        blocker = self.pool.submit(self.release.wait, 3)
        self.offer("backup-a")
        self.bridge.retire(closed=False)
        self.assertTrue(self.executor.futures[0].cancelled())
        self.release.set()
        self.assertTrue(blocker.result(2))
        self.assertEqual((self.ran, self.got, self.timer.pending), ([], [], {}))

    def test_only_exact_returned_catalog_can_be_used_for_confirmed_chat(self):
        one = sample("backup-b")
        def reveal(catalog, ident, *, confirmed):
            self.ran.append((catalog, ident, confirmed, get_ident()))
            raise ValueError("synthetic reader refused")
        self.provider(lambda *a, **k: one, reveal)
        self.bridge.read_catalog("../not-a-backup", confirmed=True, done=self.callback("invalid"))
        self.bridge.read_catalog("backup-b", confirmed=1, done=self.callback("no"))
        self.assertEqual(len(self.executor.futures), 0)
        self.offer("backup-b")
        self.drain(0)
        for catalog, key, consent in ((replace(one), IDENT, True), (one, "b"*32, True), (one, IDENT, False)):
            self.bridge.read_chat(catalog, key, confirmed=consent, done=self.callback("no"))
        self.assertEqual(len(self.executor.futures), 1)
        self.bridge.read_chat(one, IDENT, confirmed=True, done=self.callback("read"))
        self.drain(1)
        self.assertIs(self.ran[0][0], one)
        self.assertEqual(self.ran[0][1:3], (IDENT, True))
        self.assertNotEqual(self.ran[0][3], self.timer.owner)
        self.assertEqual(self.got[-1], ("read", None, self.timer.owner))
        self.bridge.retire(closed=False)
        self.bridge.read_chat(one, IDENT, confirmed=True, done=self.callback("retired"))
        self.assertEqual(len(self.executor.futures), 2)

    def test_wrong_thread_and_inline_or_broken_executor_never_run_reader(self):
        def unsupported(*a, **k):
            self.ran.append(1)
        self.provider(unsupported)
        errors = []
        def foreign():
            try:
                self.offer("backup-a")
            except RuntimeError:
                errors.append("refused")
        thread = Thread(target=foreign)
        thread.start()
        thread.join(2)
        self.assertEqual((errors, self.ran, self.got, self.timer.pending), (["refused"], [], [], {}))
        class Inline:
            @staticmethod
            def submit(fn, *args):
                result = Future()
                result.set_result(fn(*args))
                return result
        inline = BackupPreviewProvider(self.timer, Inline(), catalog_reader=unsupported)
        inline.read_catalog("backup-a", confirmed=True, done=self.callback("inline"))
        self.timer.tick()
        self.pool.shutdown(wait=True)
        self.offer("backup-b")  # executor rejects submit
        self.assertEqual(self.got, [("inline", None, self.timer.owner), ("backup-b", None, self.timer.owner)])
        self.assertEqual((self.ran, self.timer.pending), ([], {}))

    def test_duplicate_request_cannot_fill_the_executor_queue(self):
        self.provider(self.gated)
        self.offer("backup-a")
        self.assertTrue(self.started.wait(2))
        for _ in range(20):
            self.offer("backup-b")
        self.assertEqual(len(self.executor.futures), 1)
        self.assertEqual(self.got, [("backup-b", None, self.timer.owner)] * 20)
        self.release.set()
        self.drain(0)
        self.assertEqual(self.got[-1], ("backup-a", sample("backup-a"), self.timer.owner))
