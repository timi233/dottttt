"""Synthetic child/image handles and bounded Win32 token buffers; no device access."""
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from unittest import TestCase
from unittest.mock import patch

from evidence.desktop import installed_child_observation as child
from evidence.desktop import windows_standard_target_gate as gate
from evidence.desktop.test_installed_child_observation import (
    ADDRESS, Api, BIRTH, CHILD, IDENTITY, NAME, PID, PIN, SESSION, SID, sample, sid, word,
)
from evidence.desktop.test_windows_standard_target_gate import groups

HOST = (1, (10, 0, 26100), 8)
MEMBERS = [(gate._LOCAL, 7), (gate._INTERACTIVE, 7)]


class Adapter(Api):
    def __init__(self):
        super().__init__()
        self.values.update({8: word(1), 18: word(1), 21: word(0), 26: word(0), 29: word(0)})
        self.members = MEMBERS.copy()

    def raw(self, token, kind):
        if kind == 2:
            assert token == 0xD0 + self.closed
            self.log.append((kind, token))
            return groups(self.members)
        return super().raw(token, kind)


def screen(api, hosts=(HOST, HOST), **kw):
    args = dict(pid=PID, creation_filetime=BIRTH, image_path=NAME,
                image_file_id=IDENTITY, user_sid=SID, session_id=SESSION)
    with patch.object(child, "_Windows", return_value=api), \
         patch.object(gate._Windows, "platform", side_effect=hosts), \
         patch.object(gate._Windows, "process_token_reader", side_effect=AssertionError("controller token used")):
        return child.observe_pinned_standard_child(CHILD, PIN, **(args | kw))


class PinnedStandardChild(TestCase):
    def test_exact_child_sample_with_two_separate_borrowed_token_queries(self):
        api = Adapter()
        seen = screen(api)
        self.assertEqual(seen.workstation_build, 26100)
        self.assertEqual(seen.child, sample(Adapter()))
        self.assertEqual(api.closed, 2)
        self.assertEqual([x for x in api.log if isinstance(x, tuple)], [(2, 0xD0), (2, 0xD1)])
        self.assertEqual([x for x in api.log if x == "stamp"], ["stamp"] * 2)
        self.assertNotIn(SID, repr(seen))
        with self.assertRaises(FrozenInstanceError):
            seen.workstation_build = 0

    def test_filtered_medium_child_passes_generic_observation_not_strict_target(self):
        api = Adapter()
        api.values[18] = word(3)
        self.assertEqual(sample(api).elevation_type, 3)
        with self.assertRaises(child.ObservationUnavailable):
            screen(api)
        self.assertEqual(api.closed, 3)

    def test_controller_host_precheck_alone_cannot_admit_wrong_child(self):
        for kind, raw in ((8, word(2)), (12, word(7)), (20, word(1)), (21, word(1)),
                          (26, word(1)), (29, word(1)), (25, sid(16, [12288])),
                          (1, sid(5, [21, 3, 2, 1, 1001]))):
            with self.subTest(kind=kind):
                api = Adapter()
                api.values[kind] = raw
                with self.assertRaises(child.ObservationUnavailable):
                    screen(api)
                self.assertEqual(api.closed, 1)

    def test_missing_or_deny_only_markers_and_admin_any_attributes_fail(self):
        cases = ([MEMBERS[0]], [MEMBERS[1]], [(gate._LOCAL, 0x10), MEMBERS[1]],
                 *[MEMBERS + [(label, flags)] for label in (gate._ADMINS, gate._LOCAL_ADMIN)
                   for flags in (0, 4, 0x10)])
        for members in cases:
            with self.subTest(members=members):
                api = Adapter()
                api.members = members
                with self.assertRaises(child.ObservationUnavailable):
                    screen(api)
                self.assertEqual(api.closed, 1)

    def test_malformed_or_changed_second_token_groups_never_publishes(self):
        api = Adapter()
        original = api.raw
        for second in ((bytes(7), ADDRESS), groups(MEMBERS + [(gate._ADMINS, 0x10)])):
            api.closed = 0
            def read(t, k):
                return second if api.closed == 1 and k == 2 else original(t,k)
            with patch.object(api, "raw", read), self.assertRaises(child.ObservationUnavailable):
                screen(api)
            self.assertEqual(api.closed, 2)

    def test_server_old_or_unknown_host_rejected_before_token_and_build_stays_bound(self):
        for host in ((3, (10,0,26100), 8), (1,(10,0,19045),8), (1,(10,0,65000),8),
                     (1,(10,0,26100),4)):
            api = Adapter()
            with self.assertRaises(child.ObservationUnavailable):
                screen(api, hosts=(host,))
            self.assertEqual(api.closed, 0)
        api = Adapter()
        with self.assertRaises(child.ObservationUnavailable):
            screen(api, hosts=(HOST, (1, (10, 0, 26200), 8)))
        self.assertEqual(api.closed, 2)

    def test_image_pid_machine_or_birth_change_does_not_publish(self):
        for name, change in (("machines", [(0, 0x8664), (0,0xaa64)]),
                             ("identity", [IDENTITY, (9, IDENTITY[1])]),
                             ("stamp", [(PID,BIRTH), (PID,BIRTH+1)])):
            api = Adapter()
            with patch.object(api, name, side_effect=change), self.assertRaises(child.ObservationUnavailable):
                screen(api)
            self.assertEqual(api.closed, 2)

    def test_token_close_failure_does_not_leak_private_paths(self):
        api = Adapter()
        @contextmanager
        def close_fault(child_handle):
            with Api.query_token(api, child_handle) as token:
                yield token
            raise OSError(NAME)
        with patch.object(api, "query_token", close_fault):
            with self.assertRaisesRegex(child.ObservationUnavailable, "^installed child standard context unavailable$"):
                screen(api)
