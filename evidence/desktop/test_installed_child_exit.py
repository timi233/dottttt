"""Only fake API calls to a test-owned handle; no Windows process is sampled."""
from dataclasses import FrozenInstanceError, replace
from unittest import TestCase
from unittest.mock import patch

from evidence.desktop import installed_child_exit as target
from evidence.desktop.installed_child_observation import ChildSample
from evidence.desktop.installed_first_run_evidence import Binding


H = 80
PID, CREATED, ENDED = 71, 2**32 + 5, 2**32 + 360
B = Binding((PID, CREATED), (1, b"x"*16), (1, b"y"*16), "S-1-5-21-11", 3,
            2100, ("a"*64, "b"*64))
PREVIOUS = ChildSample(B.process, B.exe, B.sid, B.session, 0, 3, 8192, 0x8664)


class Api:
    def __init__(self):
        self.calls = []
        self.timestamps = iter([(CREATED, None), (CREATED, ENDED), (CREATED, ENDED)])

    def pid(self, h):
        self.calls.append(("pid", h))
        return PID

    def times(self, h):
        self.calls.append(("times", h))
        return next(self.timestamps)

    def wait(self, h, ms):
        self.calls.append(("wait", h, ms))
        return 0

    def code(self, h):
        self.calls.append(("code", h))
        return 0


class ExitObservation(TestCase):
    def sample(self, api, handle=H, **kw):
        with patch.object(target, "_Windows", return_value=api):
            return target.observe_pinned_exit(handle, **({"binding": B, "previous": PREVIOUS} | kw))

    def test_clean_exit_of_retained_child_is_one_zero_time_wait_no_close_or_reopen(self):
        api = Api()
        out = self.sample(api)
        self.assertEqual(out, target.ChildExitSample((PID, CREATED), ENDED, 0, 0))
        self.assertEqual(api.calls, [("pid", H), ("times", H), ("wait", H, 0),
                                    ("pid", H), ("times", H), ("code", H),
                                    ("pid", H), ("times", H)])
        with self.assertRaises(FrozenInstanceError):
            out.exit_code = 5

    def test_fault_codes_preserved_after_wait_rather_than_claiming_clean(self):
        for status in (5, 259, 0xC0000005, 0xffffffff):
            api = Api()
            with self.subTest(status=status), patch.object(api, "code", return_value=status):
                self.assertEqual(self.sample(api).exit_code, status)

    def test_prior_sample_from_other_child_image_or_scope_rejected_before_native(self):
        for kw in ({"previous": None}, {"binding": None}, {"handle": True},
                   {"handle": -1}, {"handle": 2**64-1}, {"previous": replace(PREVIOUS, process=(PID, CREATED+1))},
                   {"previous": replace(PREVIOUS, exe=B.known_folder)}, {"previous": replace(PREVIOUS, user_sid="X")},
                   {"previous": replace(PREVIOUS, session=4)}, {"previous": replace(PREVIOUS, elevation=True)},
                   {"previous": replace(PREVIOUS, elevation_type=2)}, {"previous": replace(PREVIOUS, machine=0x14c)}):
            api = Api()
            with self.subTest(kw=kw), self.assertRaises(target.ObservationUnavailable):
                self.sample(api, **kw)
            self.assertFalse(api.calls)

    def test_wrong_or_reused_process_is_not_waited_on_even_if_signaled(self):
        for method, value in (("pid", 0), ("pid", PID+1), ("times", (CREATED+1, ENDED))):
            api = Api()
            with self.subTest(method=method), patch.object(api, method, return_value=value), \
                 self.assertRaises(target.ObservationUnavailable):
                self.sample(api)
            self.assertFalse(any(row[0] in ("wait", "code") for row in api.calls))

    def test_unsignaled_failed_abandoned_or_fake_wait_never_queries_exit_code(self):
        for status in (258, 0xffffffff, 128, False):
            api = Api()
            with self.subTest(status=status), patch.object(api, "wait", return_value=status), \
                 self.assertRaises(target.ObservationUnavailable):
                self.sample(api)
            self.assertFalse(any(row[0] == "code" for row in api.calls))

    def test_postwait_change_and_api_failure_never_publish_a_sample(self):
        for method, kw in (
            ("pid", {"side_effect": [PID, PID+1]}),
            ("times", {"side_effect": [(CREATED, None), (CREATED, 0)]}),
            ("times", {"side_effect": [(CREATED, None), (CREATED, ENDED), (CREATED, ENDED+1)]}),
            ("times", {"side_effect": [(CREATED, None), (CREATED, ENDED), (CREATED+1, ENDED)]}),
            ("code", {"return_value": False}), ("code", {"return_value": 2**32}),
            ("code", {"side_effect": OSError("synthetic private detail")}),
        ):
            api = Api()
            with self.subTest(method=method), patch.object(api, method, **kw), \
                 self.assertRaisesRegex(target.ObservationUnavailable, "^installed child exit unavailable$"):
                self.sample(api)

    def test_native_abi_reads_creation_and_exit_not_cpu_times_and_checks_bool_results(self):
        # Drive only in-process ABI doubles, not kernel32.
        api = object.__new__(target._Windows)

        def times(h, birth, exit_, kernel, user):
            self.assertEqual(h, H)
            for i, ptr in enumerate((birth, exit_, kernel, user), 1):
                ptr._obj.dwHighDateTime, ptr._obj.dwLowDateTime = i, i+100
            return 1

        def code(h, dest):
            self.assertEqual(h, H)
            dest._obj.value = 0xC0000005
            return 1

        api._times, api._exit = times, code
        self.assertEqual(api.times(H), ((1 << 32) + 101, (2 << 32) + 102))
        self.assertEqual(api.code(H), 0xC0000005)
        api._times = api._exit = lambda *args: 0
        with self.assertRaises(target.ObservationUnavailable):
            api.times(H)
        with self.assertRaises(target.ObservationUnavailable):
            api.code(H)
