"""Model-free one-shot owner review; no provider, sockets, or source files."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import unittest

from openqa_owner_review import OwnerReview, OwnerScope, ReviewStatus
from openqa_owner_review_dialog import ReviewCard


def pin(s):
    return sha256(s.encode("utf-8")).hexdigest()


def fixture_card():
    return ReviewCard(OwnerScope(pin("task:12;events:A,B,C"), pin("local:fixture;epoch:7"),
                                pin("request:17;outbox:19")),
                      "对照三份交接记录", "synthetic:fixture", ("交接.txt", "交接.txt", "补充.txt"))


class OneShot(unittest.TestCase):
    def setUp(self):
        self.s = fixture_card().scope
        self.r = OwnerReview()

    def test_default_none_never_confers_access(self):
        self.assertEqual(self.r.status, ReviewStatus.WITHHELD)
        for method in (self.r.allow_once, self.r.consume, self.r.consume_verification, self.r.still_current):
            self.assertFalse(method(None, self.s))
        self.assertFalse(self.r.cancel(None))
        self.assertEqual(self.r.status, ReviewStatus.WITHHELD)

    def test_exact_order_no_retry(self):
        t = self.r.begin(self.s)
        self.assertFalse(self.r.consume(t, self.s))
        self.assertFalse(self.r.consume_verification(t, self.s))
        self.assertTrue(self.r.allow_once(t, self.s))
        self.assertFalse(self.r.allow_once(t, self.s))
        self.assertFalse(self.r.still_current(t, self.s))
        self.assertFalse(self.r.consume_verification(t, self.s))
        self.assertTrue(self.r.consume(t, self.s))
        self.assertFalse(self.r.consume(t, self.s))
        self.assertTrue(self.r.still_current(t, self.s))
        self.assertTrue(self.r.consume_verification(t, self.s))
        self.assertTrue(self.r.still_current(t, self.s))
        self.assertFalse(self.r.consume_verification(t, self.s))
        self.assertFalse(self.r.consume(t, self.s))
        self.assertEqual(self.r.status, ReviewStatus.RECHECKED)

    def test_cancel_every_live_phase_is_final(self):
        for n in range(4):
            t = self.r.begin(self.s)
            for action in (self.r.allow_once, self.r.consume, self.r.consume_verification)[:n]:
                self.assertTrue(action(t, self.s))
            self.assertTrue(self.r.cancel(t))
            for method in (self.r.allow_once, self.r.consume, self.r.consume_verification, self.r.still_current):
                self.assertFalse(method(t, self.s))
            self.assertEqual(self.r.status, ReviewStatus.CANCELED)

    def test_changed_pin_has_precise_reason_and_cannot_change_back(self):
        for key, reason in (("batch_binding","批次"),("model_generation","模型设置"),
                            ("original_reference","原始请求")):
            for index in range(4):
                t = self.r.begin(self.s)
                checks = [self.r.allow_once, self.r.consume, self.r.consume_verification, self.r.still_current]
                for action in checks[:index]:
                    self.assertTrue(action(t, self.s))
                self.assertFalse(checks[index](t, replace(self.s, **{key:pin("new")})))
                self.assertEqual(self.r.status, ReviewStatus.CHANGED)
                self.assertIn(reason, self.r.explanation_for(t))
                for action in checks:
                    self.assertFalse(action(t, self.s))

    def test_lost_access_permanently_invalidates(self):
        t = self.r.begin(self.s)
        self.assertTrue(self.r.allow_once(t, self.s))
        self.assertEqual(self.r.observe(t, None), ReviewStatus.CHANGED)
        self.assertIn("访问权限",self.r.explanation_for(t))
        self.assertFalse(self.r.consume(t, self.s))

    def test_observe_never_grants(self):
        t = self.r.begin(self.s)
        for _ in range(10):
            self.assertEqual(self.r.observe(t,self.s), ReviewStatus.REVIEW)
        self.assertFalse(self.r.consume(t,self.s))

    def test_old_or_foreign_ticket_cannot_affect_current(self):
        earlier = self.r.begin(self.s)
        t = self.r.begin(self.s)
        foreign = OwnerReview().begin(self.s)
        for other in (earlier, foreign, object(), None):
            self.assertEqual(self.r.status_for(other), ReviewStatus.EXPIRED)
            self.assertFalse(self.r.allow_once(other,None))
            self.assertFalse(self.r.cancel(other))
            self.assertEqual(self.r.observe(other,None), ReviewStatus.EXPIRED)
        self.assertEqual(self.r.status, ReviewStatus.REVIEW)
        self.assertTrue(self.r.allow_once(t, self.s))

    def test_restart_inherits_nothing(self):
        t = self.r.begin(self.s)
        self.assertTrue(self.r.allow_once(t, self.s))
        other = OwnerReview()
        self.assertFalse(other.consume(t,self.s))
        self.assertEqual(other.status, ReviewStatus.WITHHELD)

    def test_overlapping_dispatch_and_verification_each_wins_once(self):
        t = self.r.begin(self.s)
        with ThreadPoolExecutor(max_workers=8) as pool:
            for action in (self.r.allow_once, self.r.consume, self.r.consume_verification):
                self.assertEqual(sum(pool.map(lambda _: action(t,self.s),range(64))),1)

    def test_bad_new_review_retires_pending_grant(self):
        t = self.r.begin(self.s)
        self.assertTrue(self.r.allow_once(t, self.s))
        with self.assertRaises(ValueError):
            self.r.begin({})
        self.assertFalse(self.r.consume(t,self.s))

    def test_invalid_pins_rejected(self):
        for invalid in (True, "", None, "a"*63, "A"*64, "a"*64+"\n", "９"*64):
            with self.assertRaises(ValueError):
                replace(self.s,original_reference=invalid)

    def test_display_refuses_control_path_address_and_wrong_file_type(self):
        c = fixture_card()
        for patch in ({"scope":{}},{"filenames":("safe.txt","../other.txt","safe.txt")},
                      {"filenames":("x.txt",)}, {"filenames":("x.txt","y.pdf","z.txt")},
                      {"task_label":"fake\u202e text"},{"model_label":"https://example.invalid"},
                      {"task_label":"a"*97},{"filenames":("a.txt","b.txt","\u2028line.txt")}):
            with self.assertRaises(ValueError):
                replace(c,**patch)
