"""Evidence-only ordering oracle. No installed observer, caller, CLI or GUI.

An independently reviewed native observer must collect events on the actual
installed process. Python values don't attest their own origin. Never turn the
app's own claims, source-only receipts or external JSON into these records.
"""
from dataclasses import dataclass
import re
import sqlite3

from mobile_windows_private_acl import _DIRECTORY, _REPARSE, _private_sddl

PROVED = "workspace_proved"
NOT_PROVED = "workspace_not_proved"
UNAVAILABLE = "verifier_unavailable"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[0-9a-f]{32}\Z")
_SID = re.compile(r"S-1-[0-9]+(?:-[0-9]+){1,15}\Z")
_STORES = ("lease", "inbox", "workbench", "assistant", "actions")


@dataclass(frozen=True, slots=True, repr=False)
class Binding:
    process: tuple  # Native PID and creation FILETIME.
    exe: tuple      # Volume serial and FILE_ID_128 of the pinned installed EXE.
    known_folder: tuple
    sid: str
    session: int
    port: int
    prompts: tuple  # Digests of two separately chosen synthetic prompts.


@dataclass(frozen=True, slots=True, repr=False)
class FileObservation:
    handle: int
    identity: tuple
    attributes: int
    links: int
    sddl: str


@dataclass(frozen=True, slots=True, repr=False)
class Event:
    sequence: int
    process: tuple
    kind: str
    detail: tuple


class _NoProof(Exception):
    pass


def _need(condition):
    if not condition:
        raise _NoProof


def _positive(value):
    return type(value) is int and 0 < value < 2**64


def _file_id(value):
    return (type(value) is tuple and len(value) == 2 and _positive(value[0])
            and type(value[1]) is bytes and len(value[1]) == 16 and any(value[1]))


def _matches(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def _valid_binding(bind):
    return (type(bind) is Binding and type(bind.process) is tuple and len(bind.process) == 2
            and all(map(_positive, bind.process)) and _file_id(bind.exe) and _file_id(bind.known_folder)
            and bind.exe != bind.known_folder and _matches(bind.sid, _SID) and _positive(bind.session)
            and type(bind.port) is int and 1 <= bind.port <= 65535
            and type(bind.prompts) is tuple and len(bind.prompts) == 2
            and all(_matches(item, _SHA) for item in bind.prompts) and bind.prompts[0] != bind.prompts[1])


def _file(value, bind, *, directory):
    return (type(value) is FileObservation and _positive(value.handle) and _file_id(value.identity)
            and value.identity[0] == bind.known_folder[0] and type(value.attributes) is int
            and value.attributes >= 0 and not value.attributes & _REPARSE
            and bool(value.attributes & _DIRECTORY) == directory and _positive(value.links)
            and (directory or value.links == 1)
            and _private_sddl(value.sddl, bind.sid, directory=directory))


def _equal(actual, expected):
    if type(actual) is not type(expected):
        return False
    if type(expected) is tuple:
        return len(actual) == len(expected) and all(_equal(a, b) for a, b in zip(actual, expected))
    return actual == expected


def _validate(bind, timeline):
    _need(type(timeline) is tuple and 1 <= len(timeline) <= 64)
    pos = 0

    def take(kind, size):
        nonlocal pos
        _need(pos < len(timeline))
        row = timeline[pos]
        pos += 1
        _need(type(row) is Event and _equal((row.sequence, row.process, row.kind), (pos, bind.process, kind))
              and type(row.detail) is tuple and len(row.detail) == size)
        return row.detail

    def exact(kind, *items):
        _need(_equal(take(kind, len(items)), items))

    # Observations of the actual child token, not the launched-by-controller
    # claim. TokenIsElevated=0, Medium integrity, Default or Limited token.
    arch, sid, session, elevated, elevation_type, integrity, exe, root = take("native_process", 8)
    _need(_equal((arch, sid, session, elevated, integrity, exe, root),
                 (0x8664, bind.sid, bind.session, 0, 0x2000, bind.exe, bind.known_folder))
          and type(elevation_type) is int and elevation_type in (1, 3))
    folder, absent = take("ordinary_data_absent", 2)
    _need(_equal(folder, bind.known_folder) and type(absent) is int and absent in (2, 3))

    # AF_INET/SOCK_STREAM, socket options and owner PID from the native table.
    sock, *raw = take("socket_bound", 8)
    _need(_positive(sock) and _equal(tuple(raw), (2, 1, "127.0.0.1", bind.port, 1, 0, bind.process[0])))
    attempted, code = take("independent_bind_refused", 2)
    _need(_equal(attempted, bind.port) and type(code) is int and code in (10013, 10048))
    vendor, conflict = take("vendor_held", 2)
    _need(_file(vendor, bind, directory=True) and _equal(conflict, 32)
          and vendor.identity not in (bind.known_folder, bind.exe))

    def held(kind):
        parent, directory, lease, main, sharing = take(kind, 5)
        _need(_equal((parent, sharing), (vendor.handle, (32, 32, 32))))
        rows = (directory, lease, main)
        _need(all(_file(row, bind, directory=i == 0) for i, row in enumerate(rows)))
        ids = tuple(row.identity for row in rows)
        handles = tuple(row.handle for row in rows)
        _need(len(set(ids + (bind.known_folder, bind.exe, vendor.identity))) == 6
              and len(set(handles + (vendor.handle,))) == 4)
        return ids, handles

    seen = set()

    def sqlite_opens(ids, handles):
        tokens = []
        for role in _STORES:
            token, *routing = take("sqlite_open", 6)
            index = 1 if role == "lease" else 2
            _need(_positive(token) and token not in seen and
                  _equal(tuple(routing), (role, sock, vendor.handle, handles[index], ids[index])))
            tokens.append(token)
            seen.add(token)
            if role == "lease":
                exact("independent_lease_busy", token, sqlite3.SQLITE_BUSY)
        return tokens

    def sqlite_closes(tokens, handles):
        for token in reversed(tokens):
            exact("sqlite_close", token, sqlite3.SQLITE_OK, sock, vendor.handle, handles[0], handles[2])

    # Keep the vendor/listener across publication; no child hold or SQL
    # connection crosses the move. Then require the exact prior FileIds back.
    stage_ids, stage = held("stage_held")
    sqlite_closes(sqlite_opens(stage_ids, stage), stage)
    exact("stage_released", vendor.handle, *reversed(stage))
    exact("publish_no_replace", vendor.handle, stage_ids[0], stage_ids[0], 8, 1)
    final_ids, final = held("final_held")
    _need(final_ids == stage_ids)
    tokens = sqlite_opens(final_ids, final)

    listener, worker, reminder, lease = take("ready", 4)
    _need(_equal((listener, lease), (sock, tokens[0]))
          and _positive(worker) and _positive(reminder) and worker != reminder)

    def receipt(request, digest_expected):
        request_seen, thread, message, *proof = take("write_committed", 9)
        _need(_matches(thread, _ID) and _matches(message, _ID) and _equal(
            (request_seen, *proof),
            (request, digest_expected, sock, vendor.handle, final[2], final_ids[2], sqlite3.SQLITE_OK)))
        return (thread, message, digest_expected)

    (first,) = take("request_accepted", 1)
    _need(_positive(first))
    first_receipt = receipt(first, bind.prompts[0])
    (second,) = take("request_accepted", 1)
    _need(_positive(second) and first != second)
    exact("sealed", sock, vendor.handle, final[0], (second,))
    second_receipt = receipt(second, bind.prompts[1])
    _need(first_receipt[0] != second_receipt[0] and first_receipt[1] != second_receipt[1])
    # Independent observations: zero in-flight, actual worker/reminder wait
    # successes and exact lease still held until its own close event.
    exact("drained", sock, 0, worker, 0, reminder, 0, tokens[0])
    sqlite_closes(tokens, final)
    exact("final_released", vendor.handle, *reversed(final))
    exact("vendor_released", vendor.handle)
    exact("listener_closed", sock, 0)
    exact("process_exited", 0, 0)  # WAIT_OBJECT_0 and GetExitCodeProcess.
    exact("closed_readback", final_ids, (first_receipt, second_receipt), (1, 1, 1), sqlite3.SQLITE_OK, 0)
    _need(pos == len(timeline))  # Another process or cold-reopen is not this verdict.


def assess_installed_first_run(binding=None, observed_timeline=None):
    """Unavailable without native observation; incomplete/negative is not proof."""
    if not _valid_binding(binding) or observed_timeline is None:
        return UNAVAILABLE
    try:
        _validate(binding, observed_timeline)
    except _NoProof:
        return NOT_PROVED
    return PROVED
