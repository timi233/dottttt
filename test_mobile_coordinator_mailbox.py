"""Exercise the same desktop dictionaries as the real adapter, without I/O."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from mobile_coordinator_mailbox import open_coordinator_mailbox
from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_https import _scope
from mobile_outbound_owner import DesktopOutboundPeer


def operation(n):
    return str(UUID(int=n, version=4))


OP, NEXT = operation(1), operation(2)
PROMPT = "请在原会话回复。"
REPLY = "已经收到。"


class CoordinatorMailboxTest(TestCase):
    def setUp(self):
        self.now = 10.
        self.desk, self.phone = object(), object()
        self.route = _ApprovedRoute(DesktopOutboundPeer("deploy", "desktop", "phone", "session"),
                                     "workspace", "a" * 32, "b" * 32, self.now + 120.)
        self.scope = _scope(self.route)
        self.allowed = True
        self.box = self.open()

    def open(self, **overrides):
        return open_coordinator_mailbox(**(dict(
            enabled=True, scope=self.scope, desktop=self.desk, phone=self.phone,
            expires=self.route.expires, authorize=lambda op, prompt: self.allowed,
            clock=lambda: self.now) | overrides))

    def call(self, action, **fields):
        return self.box.desktop_exchange(self.desk, action, {"scope": self.scope, **fields})

    def claim(self):
        self.assertEqual(self.box.submit(self.phone, OP, PROMPT), "waiting")
        self.assertEqual(self.call("poll"), dict(scope=self.scope, state="delivery",
                                                operation_id=OP, prompt=PROMPT,
                                                send_allowed=True, original_reply_allowed=True))
        self.assertEqual(self.call("ready", operation_id=OP), dict(
            scope=self.scope, operation_id=OP, state="ready", original_reply_allowed=True))

    def publish(self):
        self.assertEqual(self.call("publish", operation_id=OP, reply=REPLY),
                         dict(scope=self.scope, operation_id=OP, state="accepted"))

    def test_inert_unless_enabled_with_bound_actors_approval_and_short_expiry(self):
        self.assertIsNone(open_coordinator_mailbox())
        for bad in (dict(enabled=1), dict(scope=None), dict(desktop=self.phone), dict(phone="cookie"),
                    dict(desktop={"id": "desktop"}), dict(authorize=None), dict(clock=None),
                    dict(scope=dict(self.scope, extra="extra")), dict(scope=dict(self.scope, session=None)),
                    dict(scope=dict(self.scope, generation="active")), dict(scope=dict(self.scope, thread_id="../")),
                    dict(expires=True), dict(expires=float("nan")), dict(expires=self.now + 121),
                    dict(expires=self.now), dict(clock=lambda: 0/0)):
            self.assertIsNone(self.open(**bad))
        self.allowed = 1
        self.assertIsNone(self.box.submit(self.phone, OP, PROMPT))
        self.assertEqual(self.call("poll")["state"], "idle")

    def test_exact_scope_and_request_keys_no_wire_proof_or_extra_fields(self):
        self.assertEqual(self.box.submit(self.phone, OP, PROMPT), "waiting")
        for role in (None, self.phone, object()):
            self.assertIsNone(self.box.desktop_exchange(role, "poll", {"scope": self.scope}))
        for key in self.scope:
            changed = dict(self.scope)
            changed[key] = "c" * 32
            self.assertIsNone(self.call("poll", scope=changed))
        self.assertIsNone(self.call("poll", original_reply_allowed=True))
        self.assertIsNone(self.call("poll", operation_id=OP))
        self.assertIsNone(self.call("get"))
        self.assertIsNone(self.call("ready", operation_id=OP))
        delivery = self.call("poll")
        delivery["scope"]["thread_id"] = "c" * 32
        self.assertEqual(self.call("poll"), dict(scope=self.scope, state="idle"))
        self.assertIsNone(self.call("publish", operation_id=OP, reply=REPLY))
        self.assertIsNone(self.call("ready", operation_id=NEXT))
        self.assertIsNone(self.call("ready", operation_id=OP, reply=REPLY))
        self.assertEqual(self.call("ready", operation_id=OP)["state"], "ready")
        self.assertIsNone(self.call("publish", operation_id=NEXT, reply=REPLY))
        self.assertIsNone(self.call("publish", operation_id=OP, reply=REPLY, history=[]))
        self.publish()
        self.assertIsNone(self.call("publish", operation_id=OP, reply="duplicate"))
        self.assertEqual(self.box.read(self.phone, OP), REPLY)

    def test_reconnect_and_lost_receipts_never_reclaim_or_expose_to_retired_link(self):
        with patch("socket.socket", side_effect=AssertionError("unexpected socket")), \
             patch("builtins.open", side_effect=AssertionError("unexpected file")):
            self.claim()
            self.assertEqual(self.box.submit(self.phone, OP, PROMPT), "unconfirmed")
            self.assertIsNone(self.box.submit(self.phone, OP, PROMPT + "x"))
            self.assertEqual(self.box.submit(self.phone, NEXT, PROMPT), "busy")
            other = self.box.reconnect(self.phone)
            self.assertIsNotNone(other)
            self.publish()
            self.assertEqual(self.call("poll")["state"], "idle")
            for wrong in (self.phone, self.desk, object(), None):
                self.assertIsNone(self.box.read(wrong, OP))
                self.assertIsNone(self.box.status(wrong, OP))
                self.assertIsNone(self.box.reconnect(wrong))
                self.assertIsNone(self.box.submit(wrong, NEXT, PROMPT))
                self.assertFalse(self.box.acknowledge(wrong, OP))
            self.assertEqual(self.box.status(other, OP), "reply")
            self.assertIsNone(self.box.read(other, NEXT))
            self.assertEqual(self.box.read(other, OP), REPLY)
            fresh = self.box.reconnect(other)
            self.assertFalse(self.box.acknowledge(other, OP))
            self.assertFalse(self.box.acknowledge(fresh, OP))
            self.assertEqual(self.box.read(fresh, OP), REPLY)
            self.assertTrue(self.box.acknowledge(fresh, OP))
            self.assertIsNone(self.box.read(fresh, OP))
            self.assertEqual(self.box.submit(fresh, OP, PROMPT), "acknowledged")
            self.assertIsNone(self.box.submit(fresh, OP, "altered"))
            self.assertEqual(self.box.submit(fresh, NEXT, "第二问"), "waiting")
            delivery = self.call("poll")
            self.assertEqual((delivery["operation_id"], delivery["prompt"]), (NEXT, "第二问"))
            self.assertEqual(delivery["scope"], self.scope)
            self.assertIsNone(self.call("ready", operation_id=OP))
            self.assertEqual(self.call("ready", operation_id=NEXT)["state"], "ready")
            self.assertEqual(self.call("publish", operation_id=NEXT, reply="第二答")["state"], "accepted")
            self.assertEqual(self.box.read(fresh, NEXT), "第二答")

    def test_bounded_slot_and_stable_tombstones(self):
        for i in range(1, 17):
            key = operation(i)
            self.assertEqual(self.box.submit(self.phone, key, PROMPT), "waiting")
            self.assertEqual(self.call("poll")["operation_id"], key)
            self.assertEqual(self.call("ready", operation_id=key)["state"], "ready")
            self.assertEqual(self.call("publish", operation_id=key, reply=REPLY)["state"], "accepted")
            self.assertEqual(self.box.read(self.phone, key), REPLY)
            self.assertTrue(self.box.acknowledge(self.phone, key))
        self.assertEqual(self.box.submit(self.phone, operation(17), PROMPT), "full")
        self.assertEqual(self.box.submit(self.phone, OP, PROMPT), "acknowledged")
        self.assertEqual(self.call("poll")["state"], "idle")
        self.assertIsNone(self.box._prompt)
        self.assertIsNone(self.box._reply)
        self.box.close()
        self.assertIsNone(self.box.status(self.phone, OP))

    def test_unclaimed_claimed_and_reply_expire_without_requeue(self):
        for phase, delta, expected in (("waiting", 30, "expired"), ("claimed", 10, "unknown"),
                                       ("reply", 30, "unknown")):
            self.box = self.open()
            if phase == "waiting":
                self.box.submit(self.phone, OP, PROMPT)
            else:
                self.claim()
                if phase == "reply":
                    self.publish()
            self.now += delta - 1
            self.assertEqual(self.box.submit(self.phone, NEXT, "second"), "busy")
            self.now += 1
            self.assertEqual(self.box.submit(self.phone, OP, PROMPT), expected)
            self.assertIsNone(self.box.read(self.phone, OP))
            self.assertIsNone(self.call("publish", operation_id=OP, reply=REPLY))
            self.assertEqual(self.box.submit(self.phone, NEXT, PROMPT), "waiting")

    def test_expired_revoked_or_bad_clock_never_accepts_late_publication(self):
        for reason in ("close", "revoke", "authorization", "deadline", "rollback", "nan", "bool"):
            self.now, self.allowed = 10., True
            self.box = self.open()
            self.claim()
            if reason in ("close", "revoke"):
                getattr(self.box, reason)()
            elif reason == "authorization":
                self.allowed = False
            else:
                self.now = {"deadline": 130., "rollback": 9., "nan": float("nan"), "bool": True}[reason]
            self.assertIsNone(self.call("publish", operation_id=OP, reply=REPLY))
            self.now, self.allowed = 10., True
            self.assertIsNone(self.box.read(self.phone, OP))
            self.assertIsNone(self.box.reconnect(self.phone))
            self.assertIsNone(self.box.submit(self.phone, NEXT, PROMPT))
            self.assertIsNone(self.call("poll"))
            self.assertIsNone(self.box._prompt)

    def test_independent_rights_required_at_poll_commit_and_read(self):
        for phase in ("poll", "read", "tick"):
            self.allowed = True
            self.box = self.open()
            if phase == "poll":
                self.box.submit(self.phone, OP, PROMPT)
            else:
                self.claim()
                self.publish()
            self.allowed = False
            if phase == "poll":
                self.assertIsNone(self.call("poll"))
            elif phase == "read":
                self.assertIsNone(self.box.read(self.phone, OP))
            else:
                self.box.tick()
            self.allowed = True
            self.assertIsNone(self.box._reply)
            self.assertIsNone(self.box.read(self.phone, OP))
            self.assertIsNone(self.box.submit(self.phone, NEXT, PROMPT))

    def test_probe_cannot_extend_a_turn(self):
        def verify(op, prompt):
            if self.allowed == "advance":
                self.now += 10
            return op == OP and prompt == PROMPT

        self.box = self.open(authorize=verify)
        self.claim()
        self.allowed = "advance"
        self.assertIsNone(self.call("publish", operation_id=OP, reply=REPLY))
        self.assertEqual(self.box.status(self.phone, OP), "unknown")

    def test_strict_operation_and_text_limits(self):
        for op in (None, "not-a-uuid", OP + " ", OP.encode(), {}):
            self.assertIsNone(self.box.submit(self.phone, op, PROMPT))
        for text in ("", "\t", "a\0b", "a\ud800", b"bad", ["bad"], "a" * 8001):
            self.assertIsNone(self.box.submit(self.phone, OP, text))
        self.claim()
        for text in ("", "\t", "a\0b", "a\ud800", {"tool": "x"}, "a" * 16001, "中" * 11000):
            self.assertIsNone(self.call("publish", operation_id=OP, reply=text))
        self.publish()

    def test_simultaneous_conflicting_submit_and_double_poll(self):
        def submit(text):
            barrier.wait(timeout=3)
            return self.box.submit(self.phone, OP, text)

        def poll(_):
            barrier.wait(timeout=3)
            return self.call("poll")

        with ThreadPoolExecutor(max_workers=2) as pool:
            barrier = Barrier(2)
            texts = ("first", "second")
            states = list(pool.map(submit, texts))
            self.assertCountEqual(states, ["waiting", None])
            results = list(pool.map(poll, range(2)))
            self.assertCountEqual([r["state"] for r in results], ["idle", "delivery"])
            row, = (r for r in results if r["state"] == "delivery")
            self.assertEqual(row["prompt"], texts[states.index("waiting")])
