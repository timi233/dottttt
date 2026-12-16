"""Independent read-only SQLite observations for the enrolled relay pilot.

Does not create or admit a ticket, open an app/coordinator route, write a
reply, mint credentials, or complete an app operation. Positive assertions
must get input from the actual selected bridge/database/provider under test.
"""
from base64 import b64encode, urlsafe_b64encode
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock, current_thread
from unittest.mock import patch

from evidence.mobile.enrolled_text_evidence_fixture import (
    CURRENT_MOBILE_OPERATION, CURRENT_TEXT, GLOBAL_MEMORY, OTHER_TITLE, OTHER_USER, PRIOR_ASSISTANT,
    PRIOR_USER, SELECTED_TITLE, Witness, snapshot, unchanged, verify_current_only_execution_input,
    verify_exact_admission,
)


_SOURCE_ONLY_REPLY = "合成验收固定回执 · one turn only"
_TARGET_TABLE = "mobile_enrolled_relay_offer"
_PHASES = ("prepared", "queued")
_SCOPE = ("authority", "device_id", "session_digest", "permission", "route_generation",
          "operation_id", "prompt_digest", "phase")
_GEN = re.compile(r"[0-9a-f]{32}")
_DDL = {sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_TRIGGER,
        sqlite3.SQLITE_CREATE_VIEW, sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_DROP_TABLE,
        sqlite3.SQLITE_DROP_TRIGGER, sqlite3.SQLITE_DROP_VIEW, sqlite3.SQLITE_ALTER_TABLE}
_CHANGES = _DDL | {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}
_TEXTS = (CURRENT_TEXT, _SOURCE_ONLY_REPLY, GLOBAL_MEMORY, OTHER_TITLE, OTHER_USER, PRIOR_ASSISTANT,
          PRIOR_USER, SELECTED_TITLE)


@dataclass(frozen=True)
class Stores:
    desktop: Path
    coordinator: Path
    app: Witness  # seeded_desktop's witness, not a production capability.


def _read(path):
    handle = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1, isolation_level=None)
    handle.row_factory = sqlite3.Row
    return handle


def read_only_distinct_stores(app_witness, relay_file):
    desktop = app_witness.source.resolve(strict=True)
    coordinator = relay_file.resolve(strict=True)
    a, b = desktop.stat(), coordinator.stat()
    assert desktop != coordinator and (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino)
    return Stores(desktop, coordinator, app_witness)


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def verify_baseline_unmounted(stores):
    """Only a negative control when no real enrolled relay exists yet."""
    with closing(_read(stores.coordinator)) as db:
        names = _tables(db)
        assert _TARGET_TABLE not in names and "assistant_messages" not in names
        assert "mobile_device" in names and db.execute("SELECT count(*) FROM mobile_device").fetchone()[0] == 0
    assert unchanged(stores.app)
    assert_no_relay_plaintext(stores)


def assert_ticket(stores, *, phase, generation):
    """One real operation only; known exact UTF-8 input is only a SHA on disk."""
    assert phase in _PHASES and type(generation) is str and _GEN.fullmatch(generation)
    with closing(_read(stores.coordinator)) as db:
        columns = {r[1] for r in db.execute(f"PRAGMA table_info({_TARGET_TABLE})")}
        assert columns == {"one", *_SCOPE}, "coordinator offer durable schema holds more than ticket metadata"
        rows = db.execute(f"SELECT {','.join(_SCOPE)} FROM {_TARGET_TABLE}").fetchall()
        assert len(rows) == 1, "absent or duplicate durable coordinator ticket"
        row = dict(rows[0])
        assert row["operation_id"] == CURRENT_MOBILE_OPERATION and row["route_generation"] == generation
        assert row["prompt_digest"] == sha256(CURRENT_TEXT.encode("utf-8")).digest() and row["phase"] == phase
        assert all(type(row[key]) is bytes and len(row[key]) == 32
                   for key in ("authority", "session_digest", "permission"))
        assert type(row["device_id"]) is str and _GEN.fullmatch(row["device_id"])
    assert_no_relay_plaintext(stores)
    return {k: row[k] for k in ("operation_id", "route_generation", "prompt_digest", "phase")}


def _encodings(text):
    raw = text.encode("utf-8")
    return (raw, text.encode("utf-16-le"), text.encode("utf-16-be"), b64encode(raw),
            urlsafe_b64encode(raw), json.dumps(text, ensure_ascii=True).encode("ascii")[1:-1])


def assert_no_relay_plaintext(stores):
    # Exact app/relay files are selected by native test, not by the phone.
    # Includes ordinary SQLite sidecars of that private test store; the
    # fixture never scans external or user-provided paths.
    base = stores.coordinator
    db_files = [base.with_name(base.name + suffix)
                for suffix in ("", "-wal", "-journal", "-shm")]
    with closing(_read(base)) as db:
        assert not any(name.startswith("assistant_") or name.startswith("workbench_") for name in _tables(db))
    for p in db_files:
        if not p.is_file():
            continue
        raw = p.read_bytes()
        assert all(encoded not in raw for value in _TEXTS for encoded in _encodings(value)), (
            "coordinator private demo database or sidecar contains conversation plaintext")
    # RAM may carry bounded current prompt/result for the handoff; do not
    # claim end-to-end encryption or absence of a coordinator plaintext copy.


def assert_prepared_no_app_write(stores, *, generation):
    assert unchanged(stores.app), "unreviewed relay offer mutated desktop's actual app"
    return assert_ticket(stores, phase="prepared", generation=generation)


def assert_desktop_completed_only_original(stores, *, expected_reply=_SOURCE_ONLY_REPLY):
    operation = verify_exact_admission(stores.app)
    state = snapshot(stores.desktop)
    base = stores.app.original
    assert operation["state"] == "complete" and operation["attempts"] == 1
    assert len(state["assistant_turn_operations"]) == len(base["assistant_turn_operations"]) + 1
    assert len(state["assistant_mobile_turn_origins"]) == len(base["assistant_mobile_turn_origins"]) + 1
    assert len(state["assistant_messages"]) == len(base["assistant_messages"]) + 2
    assert state["workbench_tasks"] == base["workbench_tasks"]
    bound = tuple(x for x in state["assistant_mobile_turn_origins"] if x["operation_id"] == CURRENT_MOBILE_OPERATION)
    assert len(bound) == 1 and len(bound[0]["origin_binding"]) == 32
    answer = tuple(row for row in state["assistant_messages"] if row["id"] == operation["assistant_message_id"])
    assert len(answer) == 1 and answer[0]["role"] == "assistant" and answer[0]["thread_id"] == stores.app.selected
    assert answer[0]["text"] == expected_reply
    assert_no_relay_plaintext(stores)
    return operation


def assert_actual_input_and_phone_answer(provider_packet, wire_body, *, expected_reply=_SOURCE_ONLY_REPLY):
    verify_current_only_execution_input(provider_packet)
    assert wire_body == {"state": "complete", "operation_id": CURRENT_MOBILE_OPERATION, "text": expected_reply}


class _Observation:
    def __init__(self):
        self.gate = Lock()
        self.coordinator_writes_to_app = []
        self.app_connection_mutations = []

    def append(self, target, entry):
        with self.gate:
            target.append(entry)

    def snapshot(self):
        with self.gate:
            return tuple(self.coordinator_writes_to_app), tuple(self.app_connection_mutations)


@contextmanager
def observe_connection_actors(pairer, assistant):
    """Observe genuine SQLite authorizations; changes neither answer nor auth.

    Used only with one controlled app and relay inside the isolated fixture.
    A successful state is still proven separately via committed DB snapshots.
    """
    result = _Observation()
    actual = pairer._tx

    @contextmanager
    def relay_tx(*args, **kwargs):
        with actual(*args, **kwargs) as acquired:
            db, _ = acquired

            def see(action, table, column, schema, _source):
                if schema == "app" and action in _CHANGES:
                    result.append(result.coordinator_writes_to_app, (action, table, column))
                return sqlite3.SQLITE_OK

            db.set_authorizer(see)
            yield acquired

    def desktop_authorizer(code, table, column, schema, _source):
        if schema == "main" and code in _CHANGES:
            result.append(result.app_connection_mutations, (code, table, column, current_thread().name))
        return sqlite3.SQLITE_OK

    # Fixtures own an unused authorizer slot. The real implementation keeps
    # writing through its own native SQLite connection, not a test callback.
    assistant._db.set_authorizer(desktop_authorizer)
    try:
        with patch.object(pairer, "_tx", relay_tx):
            yield result
    finally:
        assistant._db.set_authorizer(None)
