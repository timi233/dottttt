"""Synthetic collector tests. No process, file, token or device is opened."""
from contextlib import contextmanager
import ctypes
from dataclasses import FrozenInstanceError
from unittest import TestCase
from unittest.mock import patch

from evidence.desktop import installed_child_observation as target

PTR = ctypes.sizeof(ctypes.c_void_p)
ADDRESS = 0x10000
CHILD, PIN = 0xB0, 0xC0
PID, BIRTH = 701, 9876543210
NAME = r"C:\Synthetic\Programs\Dottttt\Dottttt.exe"
IDENTITY = 7, bytes(range(16))
SID = "S-1-5-21-1-2-3-1001"
SESSION = 3


def sid(authority, subs):
    offset = 2 * PTR
    return ((ADDRESS + offset).to_bytes(PTR, "little") + bytes(PTR) +
            bytes([1, len(subs)]) + authority.to_bytes(6, "big") +
            b"".join(i.to_bytes(4, "little") for i in subs))


def word(v):
    return v.to_bytes(4, "little")


class Api:
    def __init__(self):
        self.log = []
        self.values = {12: word(SESSION), 20: word(0), 18: word(3),
                       25: sid(16, [8192]), 1: sid(5, [21, 1, 2, 3, 1001])}
        self.closed = 0

    def fixed_ntfs(self, drive):
        return drive == "C:\\"

    def stamp(self, child):
        assert child == CHILD
        self.log.append("stamp")
        return PID, BIRTH

    def image(self, child):
        assert child == CHILD
        return NAME

    def final(self, image):
        assert image == PIN
        return "\\\\?\\" + NAME

    def identity(self, image):
        assert image == PIN
        return IDENTITY

    def info(self, image):
        assert image == PIN
        return 0x80, 1

    def machines(self, child):
        assert child == CHILD
        return 0, 0x8664

    @contextmanager
    def query_token(self, child):
        assert child == CHILD
        self.log.append("open_token")
        try:
            yield 0xD0 + self.closed
        finally:
            self.closed += 1
            self.log.append("close_token")

    def raw(self, token, kind):
        assert token == 0xD0 + self.closed
        self.log.append(kind)
        return self.values[kind], ADDRESS


def sample(api, **kw):
    values = dict(child_handle=CHILD, image_handle=PIN, pid=PID, creation_filetime=BIRTH,
                  image_path=NAME, image_file_id=IDENTITY, user_sid=SID, session_id=SESSION)
    with patch.object(target, "_Windows", return_value=api):
        return target.observe_pinned_child(**(values | kw))


class ChildObservation(TestCase):
    def test_typed_sample_binds_two_independent_queries_to_same_live_pins(self):
        api = Api()
        rec = sample(api)
        self.assertEqual(rec, target.ChildSample((PID, BIRTH), IDENTITY, SID, SESSION, 0, 3, 8192, 0x8664))
        self.assertEqual(api.log, ["stamp"] + ["open_token", 12, 20, 18, 25, 1, "close_token"] * 2 + ["stamp"])
        self.assertNotIn(SID, repr(rec))
        with self.assertRaises(FrozenInstanceError):
            rec.user_sid = "not mutable"

    def test_pid_reuse_other_file_path_machine_or_nonfile_never_queries_token(self):
        for method, result in (("stamp", (PID, BIRTH + 1)), ("stamp", (PID + 1, BIRTH)),
                               ("image", NAME.swapcase()), ("identity", (8, IDENTITY[1])),
                               ("info", (0x400, 1)), ("info", (0x10, 1)), ("info", (0x80, 2)),
                               ("final", NAME), ("machines", (0x014c, 0x8664)), ("fixed_ntfs", False)):
            with self.subTest(method=method, result=result):
                api = Api()
                with patch.object(api, method, return_value=result), self.assertRaises(target.ObservationUnavailable):
                    sample(api)
                self.assertEqual(api.closed, 0)

    def test_elevated_full_token_wrong_integrity_other_user_session_or_short_word(self):
        for kind, raw in ((20, word(1)), (18, word(2)), (25, sid(16, [12288])),
                          (25, sid(5, [8192])), (25, sid(16, [1, 8192])),
                          (1, sid(5, [18])), (12, word(0)), (12, word(4)), (18, b"\1")):
            with self.subTest(kind=kind, raw=raw.hex()):
                api = Api()
                api.values[kind] = raw
                with self.assertRaises(target.ObservationUnavailable):
                    sample(api)
                self.assertEqual(api.closed, 1)

    def test_sid_out_of_bounds_count_truncation_revision_and_scalars_are_rejected(self):
        source = sid(16, [8192])
        for data in (b"", b"\0" * (2 * PTR), (ADDRESS - 4).to_bytes(PTR, "little") + source[PTR:],
                     (ADDRESS + len(source) + 4).to_bytes(PTR, "little") + source[PTR:],
                     source[:-1], source[:2*PTR] + bytes([2, 1]) + source[2*PTR+2:],
                     source[:2*PTR] + bytes([1, 16]) + source[2*PTR+2:]):
            with self.subTest(data=data.hex()), self.assertRaises(target.ObservationUnavailable):
                target._bounded_sid(data, ADDRESS, PTR)
        for kwargs in ({"child_handle": True}, {"child_handle": 2**64-1},
                       {"image_handle": CHILD}, {"pid": 0}, {"session_id": True},
                       {"image_path": r"C:\untrusted\Dottttt.exe"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(target.ObservationUnavailable):
                sample(Api(), **kwargs)

    def test_change_during_collection_never_returns_a_sample(self):
        for method, values in (("stamp", [(PID, BIRTH), (PID, BIRTH+1)]),
                               ("identity", [IDENTITY, (9, IDENTITY[1])])):
            api = Api()
            with patch.object(api, method, side_effect=values), self.assertRaises(target.ObservationUnavailable):
                sample(api)
            self.assertEqual(api.closed, 2)
        api = Api()
        original = api.raw

        def raw(t, k):
            if api.closed == 1 and k == 18:
                return word(1), ADDRESS  # Both modes alone acceptable; not a stable sample.
            return original(t, k)

        with patch.object(api, "raw", raw), self.assertRaises(target.ObservationUnavailable):
            sample(api)
        self.assertEqual(api.closed, 2)

    def test_query_and_checked_close_failure_do_not_publish_data_or_path(self):
        api = Api()

        @contextmanager
        def bad_close(child):
            with Api.query_token(api, child) as tok:
                yield tok
            raise OSError(NAME)

        for method, kw in (("query_token", {"side_effect": bad_close}), ("raw", {"side_effect": OSError(NAME)})):
            with self.subTest(method=method), patch.object(api, method, **kw):
                with self.assertRaisesRegex(target.ObservationUnavailable, "^installed child observation unavailable$"):
                    sample(api)


class NativeAdapterBoundary(TestCase):
    """Drive the collector methods with in-process ABI doubles, no OS calls."""
    def test_creation_uses_only_creation_high_and_low_words_of_live_child(self):
        api = object.__new__(target._Windows)
        log = []
        api._wait = lambda handle, wait: (log.append(("wait", handle, wait)), 258)[1]
        api._pid = lambda handle: (log.append(("pid", handle)), PID)[1]

        def times(handle, created, exited, kernel, user):
            log.append(("times", handle))
            for idx, p in enumerate((created, exited, kernel, user), 1):
                p._obj.dwHighDateTime, p._obj.dwLowDateTime = idx, idx + 40
            return 1

        api._times = times
        self.assertEqual(api.stamp(CHILD), (PID, (1 << 32) | 41))
        self.assertEqual(log, [("wait", CHILD, 0), ("pid", CHILD), ("times", CHILD)])
        api._wait = lambda *_: 0
        with self.assertRaises(target.ObservationUnavailable):
            api.stamp(CHILD)
        api._wait = lambda *_: 0xffffffff
        with self.assertRaises(target.ObservationUnavailable):
            api.stamp(CHILD)

    def test_token_query_only_and_failure_to_close_is_a_failure(self):
        api = object.__new__(target._Windows)
        log = []

        def open_token(process, rights, dest):
            log.append(("query", process, rights))
            dest._obj.value = 999
            return 1

        api._token = open_token
        api.close = lambda h: (log.append(("close", h.value)), 1)[1]
        with api.query_token(CHILD) as h:
            self.assertEqual(h.value, 999)
        self.assertEqual(log, [("query", CHILD, 8), ("close", 999)])
        api.close = lambda h: 0
        with self.assertRaises(target.ObservationUnavailable):
            with api.query_token(CHILD):
                pass

    def test_query_rejects_wrong_probe_code_and_bad_reported_length(self):
        api = object.__new__(target._Windows)
        api._token_info = lambda tok, k, buf, size, written: (
            setattr(written._obj, "value", 4 if buf is None else 10), int(buf is not None))[1]
        for err in (5, 122):
            with self.subTest(err=err), patch.object(ctypes, "set_last_error", create=True), \
                 patch.object(ctypes, "get_last_error", return_value=err, create=True), \
                 self.assertRaises(target.ObservationUnavailable):
                api.raw(999, 20)
