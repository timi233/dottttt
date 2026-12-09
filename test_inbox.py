"""Black-box acceptance tests. Only synthetic filenames, identities and bytes."""

import hashlib
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from inbox import Inbox


SCOPE = ("test-channel", "tenant-a", "room-a", "thread-a", "sender-a")
TASK = "Compare the three synthetic notes."
ITEMS = [
    ("evt-1", "alpha.txt", b"synthetic alpha"),
    ("evt-2", "beta.txt", b"synthetic beta"),
    ("evt-3", "gamma.txt", b"synthetic gamma"),
]


def expected_manifest(events):
    return [
        (event_id, filename, hashlib.sha256(content).hexdigest())
        for event_id, filename, content in events
    ]


def actual_manifest(job):
    return [(f["event_id"], f["filename"], f["sha256"]) for f in job["files"]]


class BatchAcceptance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "batches.sqlite")
        self.box = Inbox(self.db)
        self.addCleanup(lambda: self.box.close())

    def reopen(self):
        self.box.close()
        self.box = Inbox(self.db)

    def check_job(self, batch, events, instruction=TASK):
        jobs = [j for j in self.box.jobs() if j["batch_id"] == batch]
        self.assertEqual(len(jobs), 1, "each closed batch must have exactly one job")
        self.assertEqual(jobs[0]["instruction"], instruction)
        self.assertEqual(actual_manifest(jobs[0]), expected_manifest(events))

    def test_three_separate_messages_emit_one_ordered_job_not_just_last(self):
        batch = self.box.begin(SCOPE, TASK, expected=3)
        for event in (ITEMS[0], ITEMS[0], ITEMS[1]):
            self.assertIsInstance(self.box.receive(SCOPE, *event), dict)
        self.assertEqual(self.box.jobs(), [])
        partial = self.box.status(SCOPE, batch)
        self.assertEqual(partial["expected"], 3)
        self.assertEqual(partial["ready"], 2)
        self.assertEqual(partial["state"], "collecting")
        self.assertEqual([f["event_id"] for f in partial["files"]], ["evt-1", "evt-2"])
        with self.assertRaises(ValueError):
            self.box.start(SCOPE, batch)
        self.box.receive(SCOPE, *ITEMS[2])
        self.assertEqual(self.box.status(SCOPE, batch)["state"], "queued")
        self.check_job(batch, ITEMS)  # No manual start is needed for counted batches.
        self.box.start(SCOPE, batch)
        self.box.start(SCOPE, batch)
        self.check_job(batch, ITEMS)
        self.assertEqual(self.box.status(SCOPE, batch)["state"], "queued")

    def test_failed_fetch_blocks_even_without_count_then_retry_upgrades_in_place(self):
        batch = self.box.begin(SCOPE, TASK)
        self.box.receive(SCOPE, ITEMS[0][0], ITEMS[0][1], None)
        self.box.receive(SCOPE, *ITEMS[1])
        st = self.box.status(SCOPE, batch)
        self.assertEqual(st["ready"], 1)
        self.assertEqual([f["filename"] for f in st["files"]], ["alpha.txt", "beta.txt"])
        self.assertNotEqual(st["files"][0]["status"], st["files"][1]["status"])
        with self.assertRaises(ValueError):
            self.box.start(SCOPE, batch)
        self.assertEqual(self.box.jobs(), [])
        self.box.receive(SCOPE, *ITEMS[0])
        self.assertEqual(self.box.status(SCOPE, batch)["ready"], 2)
        self.box.start(SCOPE, batch)
        self.check_job(batch, ITEMS[:2])

    def test_unknown_count_and_zero_files_need_a_real_manual_start(self):
        batch = self.box.begin(SCOPE, TASK)
        with self.assertRaises(ValueError):
            self.box.start(SCOPE, batch)
        self.assertEqual(self.box.jobs(), [])
        # A legitimately empty file is not a failed download.
        empty_file = ("evt-empty", "empty.txt", b"")
        self.box.receive(SCOPE, *empty_file)
        self.assertEqual(self.box.status(SCOPE, batch)["state"], "collecting")
        self.assertEqual(self.box.jobs(), [])
        self.box.start(SCOPE, batch)
        self.check_job(batch, [empty_file])

    def test_restart_halfway_and_after_queueing(self):
        batch = self.box.begin(SCOPE, TASK, expected=3)
        self.box.receive(SCOPE, *ITEMS[0])
        self.reopen()
        self.assertEqual(self.box.status(SCOPE, batch)["ready"], 1)
        for event in ITEMS:
            self.box.receive(SCOPE, *event)
        self.box.start(SCOPE, batch)
        self.reopen()
        self.box.start(SCOPE, batch)
        self.check_job(batch, ITEMS)
        for event_id, _, content in ITEMS:
            self.assertEqual(self.box.read_bytes(SCOPE, batch, event_id), content)

    def test_late_delivery_or_duplicate_cannot_change_closed_manifest(self):
        batch = self.box.begin(SCOPE, TASK)
        for event in ITEMS[:2]:
            self.box.receive(SCOPE, *event)
        self.box.start(SCOPE, batch)
        for event in (ITEMS[0], ITEMS[2]):
            try:
                self.box.receive(SCOPE, *event)
            except ValueError:
                pass  # An explicit rejection is also a safe late-delivery policy.
        self.check_job(batch, ITEMS[:2])
        self.assertEqual(len(self.box.jobs()), 1)
        st = self.box.status(SCOPE, batch)
        self.assertEqual(st["ready"], 2)
        self.assertEqual([f["event_id"] for f in st["files"]], ["evt-1", "evt-2"])

    def test_accounts_senders_threads_conversations_and_channels_are_isolated(self):
        primary = self.box.begin(SCOPE, TASK)
        self.box.receive(SCOPE, *ITEMS[0])
        # Each neighbor differs in exactly one field. Event IDs may repeat in
        # different scopes; neither the files nor permissions may bleed across.
        for index, alternate in enumerate(("channel-b", "tenant-b", "room-b", "thread-b", "sender-b")):
            scope = tuple(alternate if i == index else value for i, value in enumerate(SCOPE))
            with self.subTest(scope=scope):
                with self.assertRaises(ValueError):
                    self.box.status(scope, primary)
                with self.assertRaises(ValueError):
                    self.box.start(scope, primary)
                task = "Summarize a separate synthetic note."
                other = self.box.begin(scope, task)
                other_event = ("evt-1", "other.txt", b"other-content")
                self.box.receive(scope, *other_event)
                self.box.start(scope, other)
                self.check_job(other, [other_event], task)
                self.assertEqual(self.box.status(SCOPE, primary)["state"], "collecting")
        self.box.start(SCOPE, primary)
        self.check_job(primary, ITEMS[:1])
        self.assertEqual(len(self.box.jobs()), 6)

    def test_concurrent_final_retries_and_starts_schedule_only_once(self):
        batch = self.box.begin(SCOPE, TASK, expected=3)
        for event in ITEMS[:2]:
            self.box.receive(SCOPE, *event)
        barrier = threading.Barrier(4)

        def deliver_and_start():
            box = Inbox(self.db)
            try:
                barrier.wait(timeout=10)
                # A retry may arrive after another worker already sealed the batch.
                try:
                    box.receive(SCOPE, *ITEMS[2])
                except ValueError:
                    if box.status(SCOPE, batch)["state"] != "queued":
                        raise
                box.start(SCOPE, batch)
            finally:
                box.close()

        with ThreadPoolExecutor(max_workers=4) as pool:
            workers = [pool.submit(deliver_and_start) for _ in range(4)]
            for worker in workers:
                worker.result(timeout=20)
        self.assertEqual(len(self.box.jobs()), 1)
        self.check_job(batch, ITEMS)


if __name__ == "__main__":
    unittest.main()
