"""No sockets, credentials, providers, time-based sleep, persistence or phones."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import patch

from evidence.mobile.outbound_coordinator_fixture import (
    FixtureIdentities, FixtureScope, GRANT_SECONDS, HEARTBEAT_SECONDS, LEASE_SECONDS,
    MAX_TEXT_CHARS, TURN_SECONDS, State, View, open_fixture,
)


SCOPE = FixtureScope("fixture-workspace", "fixture-phone", "one-thread", "one-operation")
QUESTION = "请回答这一个合成问题。"
ANSWER = "单条合成回复。"
DENIED = View(State.DENIED, False)


class OutboundCoordinatorFixtureTest(TestCase):
    def setUp(self):
        self.owner, self.desktop, self.phone = object(), object(), object()
        self.ids = FixtureIdentities(self.owner, self.desktop, self.phone)
        self.now = 1_000
        self.link = None
        self.fixture = self.make()

    def make(self, **overrides):
        return open_fixture(**(dict(enabled=True, scope=SCOPE, verified=self.ids,
                                   clock=lambda: self.now) | overrides))

    def phone_connect(self, fixture, actor, scope, generation):
        info = fixture.phone_connect(actor, scope, generation)
        if info is None:
            return DENIED
        self.link = info.link
        return info.view

    def ready(self):
        generation = self.fixture.grant(self.owner, SCOPE, confirmed=True)
        self.assertIsNotNone(generation)
        self.assertEqual(self.phone_connect(self.fixture, self.phone, SCOPE, generation), View(State.OFFLINE, False))
        lease = self.fixture.desktop_connect(self.desktop, SCOPE, generation)
        self.assertIsNotNone(lease)
        return generation, lease

    def claim(self, generation, lease):
        self.assertEqual(self.fixture.submit(self.phone, SCOPE, generation, self.link, QUESTION), View(State.WAITING, True))
        dispatch = self.fixture.claim(self.desktop, SCOPE, generation, lease)
        self.assertEqual(dispatch.text, QUESTION)
        return dispatch

    def processing(self, generation, lease):
        dispatch = self.claim(generation, lease)
        self.assertTrue(self.fixture.confirm_saved(self.desktop, SCOPE, generation, lease, dispatch.claim))
        self.assertTrue(self.fixture.begin_model(self.desktop, SCOPE, generation, lease, dispatch.claim))
        return dispatch

    def test_disabled_and_unverified_or_overbroad_configuration_is_inert(self):
        for enabled in (None, False, 1, "true"):
            self.assertIsNone(self.make(enabled=enabled))
        for verified in (None, {}, self.phone, FixtureIdentities(self.owner, self.owner, self.phone),
                         FixtureIdentities("owner", "desktop", "phone")):
            self.assertIsNone(self.make(verified=verified))
        for scope in (object(), replace(SCOPE, thread="../app"), replace(SCOPE, turn="x"*65),
                      replace(SCOPE, workspace=""), replace(SCOPE, device=b"phone")):
            self.assertIsNone(self.make(scope=scope))
        self.assertIsNone(self.make(clock=None))

    def test_exact_scope_distinct_actor_and_explicit_authority_never_grant_extra_actions(self):
        f = self.fixture
        self.assertIsNone(f.grant(self.owner, SCOPE, confirmed=1))
        self.assertIsNone(f.grant(self.desktop, SCOPE, confirmed=True))
        self.assertEqual(self.phone_connect(f, self.phone, SCOPE, object()), DENIED)
        generation = f.grant(self.owner, SCOPE, confirmed=True)
        self.assertIsNotNone(generation)
        self.assertIsNone(f.grant(self.owner, SCOPE, confirmed=True))
        for field in ("workspace", "device", "thread", "turn"):
            wrong = replace(SCOPE, **{field: "foreign"})
            self.assertEqual(self.phone_connect(f, self.phone, wrong, generation), DENIED)
            self.assertIsNone(f.desktop_connect(self.desktop, wrong, generation))
            self.assertEqual(f.submit(self.phone, wrong, generation, self.link, QUESTION), DENIED)
            self.assertFalse(f.revoke(self.owner, wrong, generation, confirmed=True))
            self.assertIsNone(f.read(self.phone, wrong, generation, self.link))
        self.assertIsNone(f.desktop_connect(self.phone, SCOPE, generation))
        self.assertEqual(self.phone_connect(f, self.desktop, SCOPE, generation), DENIED)
        self.assertEqual(f.submit(self.phone, SCOPE, generation, self.link, QUESTION), DENIED)  # no connected phone
        self.assertFalse(f.revoke(self.phone, SCOPE, generation, confirmed=True))
        self.assertFalse(f.close(self.desktop, confirmed=True))
        for name in ("proxy", "route", "history", "memory", "file", "invoke_tool_or_url"):
            self.assertFalse(hasattr(f, name))

    def test_offline_refusal_stores_nothing_and_never_auto_delivers_on_connect(self):
        f = self.fixture
        generation = f.grant(self.owner, SCOPE, confirmed=True)
        self.phone_connect(f, self.phone, SCOPE, generation)
        self.assertEqual(f.submit(self.phone, SCOPE, generation, self.link, QUESTION), View(State.OFFLINE, False))
        self.assertIsNone(f._text)
        self.assertIsNone(f._fingerprint)
        lease = f.desktop_connect(self.desktop, SCOPE, generation)
        self.assertIsNone(f.claim(self.desktop, SCOPE, generation, lease))
        self.assertEqual(f.status(self.phone, SCOPE, generation, self.link), View(State.IDLE, True))
        self.assertEqual(f.submit(self.phone, SCOPE, generation, self.link, "另一条合成词"), View(State.WAITING, True))
        self.assertEqual(f.claim(self.desktop, SCOPE, generation, lease).text, "另一条合成词")

    def test_one_ordered_result_with_exact_request_replay_and_ack_then_verified_erasure(self):
        f = self.fixture
        g, l = self.ready()
        self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, QUESTION), View(State.WAITING, True))
        self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, QUESTION), View(State.WAITING, True))
        self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, "改动"), DENIED)
        event = f.claim(self.desktop, SCOPE, g, l)
        self.assertIsNone(f._text)
        self.assertNotIn(QUESTION, repr(event))
        self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, QUESTION), View(State.UNCONFIRMED, True))
        self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))
        self.assertFalse(f.begin_model(self.desktop, SCOPE, g, l, event.claim))
        self.assertFalse(f.confirm_saved(self.desktop, SCOPE, g, l, object()))
        self.assertFalse(f.finish(self.desktop, SCOPE, g, l, event.claim, ANSWER))
        self.assertTrue(f.confirm_saved(self.desktop, SCOPE, g, l, event.claim))
        self.assertFalse(f.confirm_saved(self.desktop, SCOPE, g, l, event.claim))
        self.assertEqual(f.status(self.phone, SCOPE, g, self.link), View(State.PROCESSING, True))
        self.assertFalse(f.finish(self.desktop, SCOPE, g, l, event.claim, ANSWER))
        self.assertTrue(f.begin_model(self.desktop, SCOPE, g, l, event.claim))
        self.assertFalse(f.begin_model(self.desktop, SCOPE, g, l, event.claim))
        self.assertTrue(f.finish(self.desktop, SCOPE, g, l, event.claim, ANSWER))
        self.assertFalse(f.finish(self.desktop, SCOPE, g, l, event.claim, "第二次"))
        self.assertEqual(f.status(self.phone, SCOPE, g, self.link), View(State.REPLY, True))
        self.assertIsNone(f.read(self.desktop, SCOPE, g, self.link))
        self.assertFalse(f.acknowledge(self.phone, SCOPE, g, self.link, f._ticket))  # must have been read
        first, replay = f.read(self.phone, SCOPE, g, self.link), f.read(self.phone, SCOPE, g, self.link)
        self.assertIs(first.ticket, replay.ticket)
        self.assertEqual(first.text, replay.text)
        self.assertEqual(first.text, ANSWER)
        self.assertNotIn(ANSWER, repr(first))
        self.assertFalse(f.acknowledge(self.phone, SCOPE, g, self.link, replay))
        self.assertFalse(f.acknowledge(self.desktop, SCOPE, g, self.link, replay.ticket))
        self.assertTrue(f.acknowledge(self.phone, SCOPE, g, self.link, first.ticket))
        self.assertFalse(f.acknowledge(self.phone, SCOPE, g, self.link, first.ticket))
        self.assertIsNone(f._reply)
        self.assertIsNone(f._ticket)
        self.assertIsNone(f.read(self.phone, SCOPE, g, self.link))
        self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, QUESTION), View(State.ACKNOWLEDGED, True))
        self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))

    def test_concurrent_claim_start_and_finish_each_choose_exactly_one_winner(self):
        f = self.fixture
        g, l = self.ready()
        f.submit(self.phone, SCOPE, g, self.link, QUESTION)

        def race(action):
            barrier = Barrier(8)
            with ThreadPoolExecutor(max_workers=8) as pool:
                def concurrent(i):
                    barrier.wait(timeout=3)
                    return action(i)
                return list(pool.map(concurrent, range(8)))

        events = [x for x in race(lambda _: f.claim(self.desktop, SCOPE, g, l)) if x is not None]
        self.assertEqual(len(events), 1)
        claim = events[0].claim
        self.assertTrue(f.confirm_saved(self.desktop, SCOPE, g, l, claim))
        self.assertEqual(race(lambda _: f.begin_model(self.desktop, SCOPE, g, l, claim)).count(True), 1)
        finished = race(lambda i: f.finish(self.desktop, SCOPE, g, l, claim, str(i)))
        self.assertEqual(finished.count(True), 1)
        self.assertEqual(f.read(self.phone, SCOPE, g, self.link).text, str(finished.index(True)))

    def test_queued_desktop_disconnect_is_original_only_retry_on_new_lease(self):
        f = self.fixture
        g, l = self.ready()
        f.submit(self.phone, SCOPE, g, self.link, QUESTION)
        self.assertTrue(f.desktop_disconnect(self.desktop, SCOPE, g, l))
        self.assertIsNone(f._text)
        self.assertEqual(f.status(self.phone, SCOPE, g, self.link), View(State.RETRYABLE, False))
        self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, QUESTION), View(State.RETRYABLE, False))
        self.assertFalse(f.heartbeat(self.desktop, SCOPE, g, l))
        new = f.desktop_connect(self.desktop, SCOPE, g)
        self.assertIsNot(l, new)
        self.assertIsNone(f.claim(self.desktop, SCOPE, g, new))
        self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, "changed"), DENIED)
        self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, QUESTION), View(State.WAITING, True))
        self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))
        self.assertEqual(f.claim(self.desktop, SCOPE, g, new).text, QUESTION)

    def test_phone_disconnect_before_claim_clears_staging_but_same_session_can_explicitly_retry(self):
        f = self.fixture
        g, l = self.ready()
        f.submit(self.phone, SCOPE, g, self.link, QUESTION)
        self.assertTrue(f.phone_disconnect(self.phone, SCOPE, g, self.link))
        self.assertFalse(f.phone_disconnect(self.phone, SCOPE, g, self.link))
        self.assertEqual(f.status(self.phone, SCOPE, g, self.link), DENIED)
        self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))
        self.assertIsNone(f._text)
        old = self.link
        self.assertEqual(self.phone_connect(f, self.phone, SCOPE, g), View(State.RETRYABLE, True))
        self.assertIsNot(self.link, old)
        self.assertFalse(f.phone_disconnect(self.phone, SCOPE, g, old))
        self.assertEqual(f.status(self.phone, SCOPE, g, old), DENIED)
        self.assertEqual(f.submit(self.phone, SCOPE, g, old, QUESTION), DENIED)
        self.assertIsNone(f.read(self.phone, SCOPE, g, old))
        self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))
        self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, QUESTION), View(State.WAITING, True))

    def test_disconnect_before_confirm_is_unknown_and_candidate_cannot_report_a_late_save(self):
        for side in ("desktop", "phone"):
            with self.subTest(side=side):
                self.fixture = self.make()
                f = self.fixture
                g, l = self.ready()
                event = self.claim(g, l)
                if side == "desktop":
                    self.assertTrue(f.desktop_disconnect(self.desktop, SCOPE, g, l))
                    self.assertEqual(f.status(self.phone, SCOPE, g, self.link), View(State.UNKNOWN, False))
                    new = f.desktop_connect(self.desktop, SCOPE, g)
                else:
                    self.assertTrue(f.phone_disconnect(self.phone, SCOPE, g, self.link))
                    self.assertEqual(self.phone_connect(f, self.phone, SCOPE, g), View(State.UNKNOWN, True))
                    new = l
                self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, QUESTION), View(State.UNKNOWN, True))
                self.assertIsNone(f.claim(self.desktop, SCOPE, g, new))
                self.assertFalse(f.confirm_saved(self.desktop, SCOPE, g, new, event.claim))
                self.assertFalse(f.begin_model(self.desktop, SCOPE, g, l, event.claim))
                self.assertFalse(f.finish(self.desktop, SCOPE, g, l, event.claim, ANSWER))
                self.assertIsNone(f.read(self.phone, SCOPE, g, self.link))

    def test_desktop_lease_checks_exact_boundary_and_heartbeat_cannot_resurrect_old_connection(self):
        f = self.fixture
        g, l = self.ready()
        self.now += HEARTBEAT_SECONDS
        self.assertFalse(f.heartbeat(self.phone, SCOPE, g, l))
        self.assertTrue(f.heartbeat(self.desktop, SCOPE, g, l))
        self.now += LEASE_SECONDS - 1
        self.assertEqual(f.status(self.phone, SCOPE, g, self.link), View(State.IDLE, True))
        event = self.processing(g, l)
        self.now += 1
        # Even without tick(), next operation recomputes liveness before accepting completion.
        self.assertFalse(f.finish(self.desktop, SCOPE, g, l, event.claim, ANSWER))
        self.assertFalse(f.heartbeat(self.desktop, SCOPE, g, l))
        self.assertEqual(f.status(self.phone, SCOPE, g, self.link), View(State.UNKNOWN, False))
        new = f.desktop_connect(self.desktop, SCOPE, g)
        self.assertTrue(f.heartbeat(self.desktop, SCOPE, g, new))
        self.assertFalse(f.finish(self.desktop, SCOPE, g, new, event.claim, ANSWER))
        self.assertIsNone(f.read(self.phone, SCOPE, g, self.link))

    def test_bounded_turn_lifetime_is_not_extended_by_heartbeats_or_retries(self):
        for claimed in (False, True):
            with self.subTest(claimed=claimed):
                self.fixture = self.make()
                f = self.fixture
                g, l = self.ready()
                f.submit(self.phone, SCOPE, g, self.link, QUESTION)
                if claimed:
                    claim = f.claim(self.desktop, SCOPE, g, l).claim
                    self.assertTrue(f.confirm_saved(self.desktop, SCOPE, g, l, claim))
                    self.assertTrue(f.begin_model(self.desktop, SCOPE, g, l, claim))
                    self.assertTrue(f.finish(self.desktop, SCOPE, g, l, claim, ANSWER))
                for _ in range(TURN_SECONDS // HEARTBEAT_SECONDS - 1):
                    self.now += HEARTBEAT_SECONDS
                    self.assertTrue(f.heartbeat(self.desktop, SCOPE, g, l))
                    f.submit(self.phone, SCOPE, g, self.link, QUESTION)
                if claimed:
                    self.assertEqual(f.read(self.phone, SCOPE, g, self.link).text, ANSWER)
                self.now += HEARTBEAT_SECONDS
                f.tick()
                self.assertIsNone(f._text)
                self.assertIsNone(f._reply)
                want = State.UNKNOWN if claimed else State.EXPIRED
                self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, QUESTION), View(want, True))
                self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))
                self.assertIsNone(f.read(self.phone, SCOPE, g, self.link))

    def test_owner_revokes_during_simulated_provider_and_suppresses_late_completion(self):
        f = self.fixture
        g, l = self.ready()
        event = self.claim(g, l)
        self.assertTrue(f.confirm_saved(self.desktop, SCOPE, g, l, event.claim))
        provider_started, allow_return = Event(), Event()

        def delayed():
            if not f.begin_model(self.desktop, SCOPE, g, l, event.claim):
                return None
            provider_started.set()
            if not allow_return.wait(3):
                raise AssertionError("fixture scheduled a hung provider")
            return f.finish(self.desktop, SCOPE, g, l, event.claim, ANSWER)

        with ThreadPoolExecutor(max_workers=1) as runner:
            future = runner.submit(delayed)
            self.assertTrue(provider_started.wait(2))
            try:
                self.assertTrue(f.revoke(self.owner, SCOPE, g, confirmed=True))
                self.assertIsNone(f._text)
                self.assertIsNone(f._reply)
                self.assertEqual(f.status(self.phone, SCOPE, g, self.link), DENIED)
            finally:
                allow_return.set()
            self.assertIs(future.result(2), False)
        self.assertIsNone(f.read(self.phone, SCOPE, g, self.link))
        self.assertIsNone(f.grant(self.owner, SCOPE, confirmed=True))  # original turn retired

    def test_regrant_before_use_does_not_resurrect_original_generation_and_shutdown_is_latched(self):
        f = self.fixture
        g, l = self.ready()
        self.assertTrue(f.revoke(self.owner, SCOPE, g, confirmed=True))
        replacement = f.grant(self.owner, SCOPE, confirmed=True)
        self.assertIsNot(replacement, g)
        self.assertIsNotNone(replacement)
        self.assertEqual(self.phone_connect(f, self.phone, SCOPE, g), DENIED)
        self.assertFalse(f.heartbeat(self.desktop, SCOPE, replacement, l))
        new_lease = f.desktop_connect(self.desktop, SCOPE, replacement)
        self.assertIsNotNone(new_lease)
        self.assertEqual(self.phone_connect(f, self.phone, SCOPE, replacement), View(State.IDLE, True))
        self.assertTrue(f.close(self.owner, confirmed=True))
        self.assertIsNone(f.grant(self.owner, SCOPE, confirmed=True))
        self.assertEqual(f.status(self.phone, SCOPE, replacement, self.link), DENIED)
        self.assertFalse(f.heartbeat(self.desktop, SCOPE, replacement, new_lease))

    def test_fixture_restart_discards_content_and_old_references_without_claiming_durable_dedupe(self):
        original = self.fixture
        g, l = self.ready()
        event = self.processing(g, l)
        self.assertTrue(original.finish(self.desktop, SCOPE, g, l, event.claim, ANSWER))
        old_receipt = original.read(self.phone, SCOPE, g, self.link)
        self.assertTrue(original.close(self.owner, confirmed=True))
        self.assertIsNone(original._reply)
        replacement = self.make()
        self.assertIsNone(replacement.read(self.phone, SCOPE, g, self.link))
        self.assertIsNone(replacement.desktop_connect(self.desktop, SCOPE, g))
        fresh = replacement.grant(self.owner, SCOPE, confirmed=True)
        new_lease = replacement.desktop_connect(self.desktop, SCOPE, fresh)
        self.assertEqual(self.phone_connect(replacement, self.phone, SCOPE, fresh), View(State.IDLE, True))
        self.assertEqual(replacement.submit(self.phone, SCOPE, g, self.link, QUESTION), DENIED)
        self.assertIsNone(replacement.claim(self.desktop, SCOPE, fresh, new_lease))
        self.assertFalse(replacement.finish(self.desktop, SCOPE, fresh, new_lease, event.claim, ANSWER))
        self.assertFalse(replacement.acknowledge(self.phone, SCOPE, fresh, self.link, old_receipt.ticket))

    def test_disconnect_after_finish_erases_even_an_unacknowledged_received_reply(self):
        f = self.fixture
        g, l = self.ready()
        event = self.processing(g, l)
        self.assertTrue(f.finish(self.desktop, SCOPE, g, l, event.claim, ANSWER))
        already_sent = f.read(self.phone, SCOPE, g, self.link)
        self.assertEqual(already_sent.text, ANSWER)
        stale_link = self.link
        self.assertTrue(f.phone_disconnect(self.phone, SCOPE, g, stale_link))
        self.assertIsNone(f._reply)
        self.assertIsNone(f._ticket)
        self.assertEqual(self.phone_connect(f, self.phone, SCOPE, g), View(State.UNKNOWN, True))
        self.assertFalse(f.acknowledge(self.phone, SCOPE, g, stale_link, already_sent.ticket))
        self.assertFalse(f.acknowledge(self.phone, SCOPE, g, self.link, already_sent.ticket))
        self.assertIsNone(f.read(self.phone, SCOPE, g, self.link))
        self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))

    def test_other_fixture_cannot_mix_any_live_verifier_grant_phone_or_desktop_reference(self):
        f = self.fixture
        g, l = self.ready()
        handset = self.link
        original = self.claim(g, l)
        stranger = FixtureIdentities(object(), object(), object())
        other = self.make(verified=stranger)
        other_grant = other.grant(stranger.owner, SCOPE, confirmed=True)
        other_phone = other.phone_connect(stranger.phone, SCOPE, other_grant).link
        other_lease = other.desktop_connect(stranger.desktop, SCOPE, other_grant)
        for identity, generation, link in ((stranger.phone, g, handset), (self.phone, other_grant, handset),
                                            (self.phone, g, other_phone)):
            self.assertEqual(f.submit(identity, SCOPE, generation, link, QUESTION), DENIED)
            self.assertIsNone(f.read(identity, SCOPE, generation, link))
        self.assertFalse(f.confirm_saved(stranger.desktop, SCOPE, g, l, original.claim))
        self.assertFalse(f.confirm_saved(self.desktop, SCOPE, g, other_lease, original.claim))
        self.assertFalse(other.confirm_saved(stranger.desktop, SCOPE, other_grant, other_lease, original.claim))
        self.assertEqual(other.status(stranger.phone, SCOPE, other_grant, other_phone), View(State.IDLE, True))
        self.assertEqual(f.status(self.phone, SCOPE, g, handset), View(State.UNCONFIRMED, True))

    def test_concurrent_different_payloads_for_fixed_turn_do_not_overwrite_winner(self):
        f = self.fixture
        g, l = self.ready()
        barrier = Barrier(2)

        def submit(prompt):
            barrier.wait(timeout=3)
            return f.submit(self.phone, SCOPE, g, self.link, prompt)

        prompts = ("合成 A", "合成 B")
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(submit, prompts))
        self.assertEqual(results.count(View(State.WAITING, True)), 1)
        self.assertEqual(results.count(DENIED), 1)
        claim = f.claim(self.desktop, SCOPE, g, l)
        self.assertEqual(claim.text, prompts[results.index(View(State.WAITING, True))])
        self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))

    def test_grant_lifetime_and_clock_rollback_fail_closed(self):
        for move in (GRANT_SECONDS, -1, True):
            with self.subTest(move=move):
                self.fixture = self.make()
                f = self.fixture
                g, l = self.ready()
                f.submit(self.phone, SCOPE, g, self.link, QUESTION)
                if type(move) is int:
                    self.now += move
                else:
                    self.now = move
                self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))
                self.assertIsNone(f._text)
                self.assertEqual(f.status(self.phone, SCOPE, g, self.link), DENIED)
                self.now = 10_000
                self.assertIsNone(f.grant(self.owner, SCOPE, confirmed=True))

    def test_only_bounded_plain_current_text_and_no_provider_or_io(self):
        f = self.fixture
        g, l = self.ready()
        for bad in ("", " \t", "x"*(MAX_TEXT_CHARS+1), "汉\ud800", "\x00", "\u202efoo",
                    b"data", ["history"], {"prompt": "x", "tool": "run"}, {"files": []}):
            self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, bad), DENIED)
        self.assertIsNone(f._fingerprint)
        value = "𠀀" * MAX_TEXT_CHARS
        with patch("builtins.open", side_effect=AssertionError("no persistent I/O")), \
             patch("socket.socket", side_effect=AssertionError("no network")):
            self.assertEqual(f.submit(self.phone, SCOPE, g, self.link, value), View(State.WAITING, True))
            event = f.claim(self.desktop, SCOPE, g, l)
            self.assertEqual(event.text, value)
            self.assertTrue(f.confirm_saved(self.desktop, SCOPE, g, l, event.claim))
            self.assertTrue(f.begin_model(self.desktop, SCOPE, g, l, event.claim))
            self.assertFalse(f.finish(self.desktop, SCOPE, g, l, event.claim, {"data": value}))
            self.assertFalse(f.finish(self.desktop, SCOPE, g, l, event.claim, value+"x"))
            self.assertTrue(f.finish(self.desktop, SCOPE, g, l, event.claim, None))
            self.assertEqual(f.status(self.phone, SCOPE, g, self.link), View(State.FAILED, True))
            self.assertIsNone(f.read(self.phone, SCOPE, g, self.link))
            self.assertIsNone(f.claim(self.desktop, SCOPE, g, l))
