"""Bounded synthetic positives and refusal controls; no native collection."""
from dataclasses import replace
from hashlib import sha256
import sqlite3
import unittest

from evidence.desktop.installed_first_run_evidence import (
    Binding, Event, FileObservation, NOT_PROVED, PROVED, UNAVAILABLE, assess_installed_first_run,
)

SID = "S-1-5-21-10-20-30-1001"
PROCESS = (417, 123456678)


def identity(n):
    return 643, n.to_bytes(16, "little")


BOUND = Binding(PROCESS, identity(1), identity(2), SID, 2, 8765,
                tuple(sha256(w).hexdigest() for w in (b"original prompt", b"same-title decoy prompt")))


def file(handle, key, directory=False):
    ace = "OICI" if directory else ""
    return FileObservation(handle, identity(key), 16 if directory else 0x80, 1,
                           f"O:{SID}D:P(A;{ace};FA;;;{SID})")


def trace():
    rows = []
    vendor, sock = file(3, 3, True), 20
    stage = (file(4, 4, True), file(5, 5), file(6, 6))
    final = tuple(replace(x, handle=x.handle+10) for x in stage)
    ids = tuple(x.identity for x in stage)

    def event(kind, *values):
        rows.append(Event(len(rows)+1, PROCESS, kind, values))

    def opens(objects, base):
        for i, role in enumerate(("lease", "inbox", "workbench", "assistant", "actions")):
            index = 1 if role == "lease" else 2
            event("sqlite_open", base+i, role, sock, vendor.handle, objects[index].handle, ids[index])
            if role == "lease":
                event("independent_lease_busy", base, sqlite3.SQLITE_BUSY)

    def closes(objects, base):
        for i in reversed(range(5)):
            event("sqlite_close", base+i, 0, sock, vendor.handle, objects[0].handle, objects[2].handle)

    event("native_process", 0x8664, SID, 2, 0, 3, 0x2000, BOUND.exe, BOUND.known_folder)
    event("ordinary_data_absent", BOUND.known_folder, 3)
    event("socket_bound", sock, 2, 1, "127.0.0.1", BOUND.port, 1, 0, PROCESS[0])
    event("independent_bind_refused", BOUND.port, 10048)
    event("vendor_held", vendor, 32)
    event("stage_held", vendor.handle, *stage, (32, 32, 32))
    opens(stage, 90)
    closes(stage, 90)
    event("stage_released", vendor.handle, *(x.handle for x in reversed(stage)))
    event("publish_no_replace", vendor.handle, ids[0], ids[0], 8, 1)
    event("final_held", vendor.handle, *final, (32, 32, 32))
    opens(final, 100)
    event("ready", sock, 150, 151, 100)
    first, second = (("a"*32, "b"*32, BOUND.prompts[0]), ("c"*32, "d"*32, BOUND.prompts[1]))
    event("request_accepted", 42)
    event("write_committed", 42, *first, sock, vendor.handle, final[2].handle, ids[2], 0)
    event("request_accepted", 43)
    event("sealed", sock, vendor.handle, final[0].handle, (43,))
    event("write_committed", 43, *second, sock, vendor.handle, final[2].handle, ids[2], 0)
    event("drained", sock, 0, 150, 0, 151, 0, 100)
    closes(final, 100)
    event("final_released", vendor.handle, *(x.handle for x in reversed(final)))
    event("vendor_released", vendor.handle)
    event("listener_closed", sock, 0)
    event("process_exited", 0, 0)
    event("closed_readback", ids, (first, second), (1, 1, 1), 0, 0)
    return tuple(rows)


def change(kind, index, value, occurrence=0):
    rows = list(trace())
    at = [i for i, e in enumerate(rows) if e.kind == kind][occurrence]
    previous = rows[at].detail
    rows[at] = replace(rows[at], detail=previous[:index] + (value,) + previous[index+1:])
    return tuple(rows)


class InstalledFirstRunEvidenceTests(unittest.TestCase):
    def rejected(self, cases):
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(assess_installed_first_run(BOUND, change(*case)), NOT_PROVED)

    def test_no_observer_unavailable_old_summary_or_partial_not_proved(self):
        self.assertEqual(assess_installed_first_run(), UNAVAILABLE)
        self.assertEqual(assess_installed_first_run(BOUND), UNAVAILABLE)
        self.assertEqual(assess_installed_first_run(replace(BOUND, session=0), trace()), UNAVAILABLE)
        for summary in ((), {"workspace_proved": True}, ((0, True, True, True, True),), trace()[:5], trace()[:-1]):
            self.assertEqual(assess_installed_first_run(BOUND, summary), NOT_PROVED)

    def test_complete_synthetic_raw_trace(self):
        self.assertEqual(assess_installed_first_run(BOUND, trace()), PROVED)
        self.assertEqual(assess_installed_first_run(BOUND, change("native_process", 4, 1)), PROVED)

    def test_exact_process_profile_and_non_elevated_token(self):
        self.rejected([("native_process", i, x) for i, x in ((0, 0xAA64), (1, SID+"-9"), (2, 0), (3, 1),
                                                              (3, False), (4, 2), (5, 0x3000), (6, identity(33)),
                                                              (7, identity(90)))])
        rows = list(trace())
        rows[6] = replace(rows[6], process=(PROCESS[0], 999))
        self.assertEqual(assess_installed_first_run(BOUND, tuple(rows)), NOT_PROVED)

    def test_empty_ordinary_path_and_exclusive_owned_bind_before_sql(self):
        self.rejected([("ordinary_data_absent", 1, 5), ("socket_bound", 3, "0.0.0.0"),
                       ("socket_bound", 4, 7650), ("socket_bound", 5, True), ("socket_bound", 5, 0),
                       ("socket_bound", 6, 1), ("socket_bound", 7, PROCESS[0]+1),
                       ("independent_bind_refused", 1, 5)])
        rows = list(trace())
        rows[2], rows[6] = replace(rows[6], sequence=3), replace(rows[2], sequence=7)
        self.assertEqual(assess_installed_first_run(BOUND, tuple(rows)), NOT_PROVED)

    def test_same_volume_exact_identity_acl_and_no_replace_required(self):
        main = next(r.detail[3] for r in trace() if r.kind == "final_held")
        self.rejected([("final_held", 3, item) for item in (replace(main, links=2), replace(main, attributes=0x480),
                       replace(main, sddl=""), replace(main, identity=identity(100)),
                       replace(main, identity=(999, identity(6)[1])))])
        self.rejected([("final_held", 4, (32, 32, 5)), ("publish_no_replace", 3, 9),
                       ("publish_no_replace", 4, 0), ("sqlite_open", 3, 99), ("sqlite_open", 4, 50),
                       ("sqlite_open", 5, identity(7)), ("sqlite_open", 0, True),
                       ("independent_lease_busy", 1, 0), ("ready", 3, 90)])

    def test_writes_exact_in_flight_drain_and_synthetic_readback(self):
        self.rejected([("write_committed", 3, "f"*64), ("write_committed", 6, 88),
                       ("write_committed", 7, identity(77)), ("sealed", 3, (42,)),
                       ("write_committed", 1, "a"*32, 1), ("drained", 1, 1), ("drained", 3, 258),
                       ("drained", 6, 90), ("sqlite_close", 1, sqlite3.SQLITE_BUSY),
                       ("listener_closed", 1, 1), ("process_exited", 0, 258), ("process_exited", 1, 1),
                       ("closed_readback", 1, ()), ("closed_readback", 2, (1, 1, True)),
                       ("closed_readback", 3, sqlite3.SQLITE_BUSY), ("closed_readback", 4, 10048)])

    def test_early_release_and_cold_reopen_cannot_improve_a_verdict(self):
        rows = list(trace())
        at = next(i for i, r in enumerate(rows) if r.kind == "final_released")
        rows[at-1], rows[at] = replace(rows[at], sequence=at), replace(rows[at-1], sequence=at+1)
        self.assertEqual(assess_installed_first_run(BOUND, tuple(rows)), NOT_PROVED)
        rows = trace()
        cold = rows + (Event(len(rows)+1, (77, 90), "cold_reopen", (True,)),)
        self.assertEqual(assess_installed_first_run(BOUND, cold), NOT_PROVED)
