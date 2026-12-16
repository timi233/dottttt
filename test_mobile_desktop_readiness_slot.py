"""No transport, storage or grants. A real owner drains a finite offline loop."""
from dataclasses import replace
from queue import Queue
from threading import Event, Thread
import unittest
from unittest.mock import patch

from mobile_desktop_readiness_slot import Observation, ReadinessSlot


ROW = "c" * 32


class OwnerReadiness(unittest.TestCase):
    def setUp(self):
        self.commands, self.replies = Queue(1), Queue(1)
        self.lifetime = object()
        self.release, self.inside = Event(), Event()

        def owner():
            slot = ReadinessSlot(prebound_lifetime=self.lifetime)
            self.replies.put(slot)
            for _ in range(32):
                item = self.commands.get(timeout=5)
                if item is None:
                    return
                method, args, kwargs = item
                if method == "delayed":
                    sample = slot.take(self.lifetime, can_read_within_budget=True)
                    self.inside.set()
                    self.release.wait(3)
                    result = slot.finish(self.lifetime, sample, row_observed=True)
                else:
                    result = getattr(slot, method)(*args, **kwargs)
                self.replies.put(result)

        self.worker = Thread(target=owner, daemon=True)
        self.worker.start()
        self.addCleanup(self.stop)
        self.slot = self.replies.get(timeout=3)
        self.target = self.slot.select(ROW, 1)

    def stop(self):
        self.release.set()
        if self.worker.is_alive():
            self.commands.put(None, timeout=3)
            self.worker.join(3)
        self.assertFalse(self.worker.is_alive())

    def owner(self, method, *args, **kwargs):
        self.commands.put((method, args, kwargs), timeout=3)
        return self.replies.get(timeout=3)

    def submit(self):
        result = self.slot.request(self.target, confirmed_thread_id=ROW)
        self.assertIsNotNone(result)
        return result

    def take(self):
        return self.owner("take", self.lifetime, can_read_within_budget=True)

    def test_default_and_unconfirmed_or_invalid_targets_never_queue(self):
        for token in (None, True, "workspace path"):
            self.assertIsNone(ReadinessSlot(prebound_lifetime=token).select(ROW, 1))
        self.assertIsNone(self.take())
        self.assertIsNone(self.slot.request(self.target))
        self.assertIsNone(self.slot.request(self.target, confirmed_thread_id="a" * 32))
        self.assertIsNone(self.slot.select("invalid", 2))
        self.assertIsNone(self.slot.request(self.target, confirmed_thread_id=ROW))
        self.assertIsNone(self.take())

    def test_one_sample_once_on_original_owner_and_redacted_result(self):
        ticket = self.submit()
        self.assertIsNone(self.slot.request(self.target, confirmed_thread_id=ROW))
        self.assertIsNone(self.slot.take(self.lifetime, can_read_within_budget=True))
        self.assertIs(self.slot.poll(self.target, ticket), Observation.PENDING)
        sample = self.take()
        self.assertEqual((sample.thread_id, sample.selection_generation), (ROW, 1))
        self.assertIsNone(self.take())
        self.assertFalse(self.slot.finish(self.lifetime, sample, row_observed=True))
        self.assertFalse(self.owner("finish", self.lifetime, replace(sample), row_observed=True))
        self.assertTrue(self.owner("finish", self.lifetime, sample, row_observed=True))
        self.assertFalse(self.owner("finish", self.lifetime, sample, row_observed=False))
        self.assertIsNone(self.slot.request(self.target, confirmed_thread_id=ROW))
        result = self.slot.poll(self.target, ticket)
        self.assertIs(result, Observation.LOCAL_ROW_ONLY)
        self.assertNotIn(ROW, repr(result))
        self.assertIs(self.slot.poll(self.target, ticket), Observation.UNAVAILABLE)

    def test_busy_or_nonstrict_observation_never_becomes_a_positive(self):
        ticket = self.submit()
        self.assertIsNone(self.owner("take", self.lifetime))
        self.assertIsNone(self.take())
        self.assertIs(self.slot.poll(self.target, ticket), Observation.UNAVAILABLE)
        for invalid in (False, 1, "yes"):
            ticket = self.submit()
            self.assertTrue(self.owner("finish", self.lifetime, self.take(), row_observed=invalid))
            self.assertIs(self.slot.poll(self.target, ticket), Observation.UNAVAILABLE)

    def test_cancel_and_replace_while_owner_is_outside_slot(self):
        old = self.submit()
        self.commands.put(("delayed", (), {}))
        self.assertTrue(self.inside.wait(2))
        self.slot.cancel(old)
        ticket = self.submit()
        self.release.set()
        self.assertFalse(self.replies.get(timeout=2))
        self.slot.cancel(old)
        self.assertIs(self.slot.poll(self.target, old), Observation.UNAVAILABLE)
        self.assertIs(self.slot.poll(self.target, ticket), Observation.PENDING)
        self.assertTrue(self.owner("finish", self.lifetime, self.take(), row_observed=True))
        self.assertIs(self.slot.poll(self.target, ticket), Observation.LOCAL_ROW_ONLY)

    def test_selection_aba_and_new_backend_cannot_reuse_completed_observation(self):
        ticket = self.submit()
        self.assertTrue(self.owner("finish", self.lifetime, self.take(), row_observed=True))
        other = ReadinessSlot(prebound_lifetime=object())
        self.assertIs(other.poll(other.select(ROW, 1), ticket), Observation.UNAVAILABLE)
        self.slot.select("b" * 32, 2)
        latest = self.slot.select(ROW, 3)
        self.assertIsNotNone(latest)
        self.assertIsNone(self.slot.select(ROW, 1))
        self.assertIsNone(self.slot.request(self.target, confirmed_thread_id=ROW))
        self.assertIs(self.slot.poll(self.target, ticket), Observation.UNAVAILABLE)
        self.assertIs(self.slot.poll(latest, ticket), Observation.UNAVAILABLE)

    def test_closing_does_not_wait_for_owner_and_cannot_reopen(self):
        ticket = self.submit()
        self.commands.put(("delayed", (), {}))
        self.assertTrue(self.inside.wait(2))
        self.slot.close()
        self.assertIs(self.slot.poll(self.target, ticket), Observation.UNAVAILABLE)
        self.assertIsNone(self.slot.select(ROW, 2))
        self.release.set()
        self.assertFalse(self.replies.get(timeout=2))

    def test_expiry_before_take_during_sample_and_before_collection(self):
        with patch("mobile_desktop_readiness_slot.monotonic_ns") as clock:
            clock.return_value = 0
            for phase in ("queued", "taken", "completed"):
                ticket = self.submit()
                sample = self.take() if phase != "queued" else None
                if phase == "completed":
                    self.assertTrue(self.owner("finish", self.lifetime, sample, row_observed=True))
                clock.return_value += 1_000_000_000
                self.assertIsNone(self.take())
                self.assertFalse(self.owner("finish", self.lifetime, sample, row_observed=True))
                self.assertIs(self.slot.poll(self.target, ticket), Observation.UNAVAILABLE)

    def test_lost_owner_invalidates_unread_observation_even_without_close(self):
        ticket = self.submit()
        self.assertTrue(self.owner("finish", self.lifetime, self.take(), row_observed=True))
        self.stop()
        self.assertIs(self.slot.poll(self.target, ticket), Observation.UNAVAILABLE)

    def test_replaced_custody_invalidates_owner_even_if_old_token_returns(self):
        ticket = self.submit()
        sample = self.take()
        self.assertFalse(self.owner("finish", object(), sample, row_observed=True))
        self.assertFalse(self.owner("finish", self.lifetime, sample, row_observed=True))
        self.assertIs(self.slot.poll(self.target, ticket), Observation.UNAVAILABLE)
        self.assertIsNone(self.slot.select(ROW, 2))
