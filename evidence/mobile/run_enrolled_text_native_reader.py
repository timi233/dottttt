"""Exercise a brief ordinary read during the real native result write boundary."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

from assistant_store import AssistantStore
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.run_enrolled_text_independent import _scenario


@contextmanager
def ordinary_short_reader_overlap():
    """Same ordinary app read for recovery and for independent native revoke."""
    original = AssistantStore.complete_mobile_model_turn
    trial = SimpleNamespace(codes=[], attempts=[], readers=[], errors=[],
                            first_busy=Event(), cursor_released=Event())
    cleanup = Event()

    def overlap(store, *args, **kwargs):
        if not trial.attempts:
            source = Path(store._db.execute("PRAGMA database_list").fetchone()[2])
            active = Event()

            def ordinary_read():
                try:
                    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=0,
                                                  isolation_level=None)) as read:
                        if read.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                            raise AssertionError("expected rollback-journal app fixture")
                        cursor = read.execute("SELECT id,role,text FROM assistant_messages ORDER BY rowid")
                        if cursor.fetchone() is None or read.in_transaction:
                            raise AssertionError("expected one ordinary implicit read with cursor still live")
                        active.set()
                        cleanup.wait(.08)
                        cursor.close()
                except BaseException as failure:
                    trial.errors.append(type(failure).__name__)
                    active.set()
                finally:
                    trial.cursor_released.set()

            reader = Thread(target=ordinary_read, name="ordinary-local-list-fixture")
            trial.readers.append(reader)
            reader.start()
            if not active.wait(1) or trial.errors:
                raise AssertionError("requested ordinary read observation could not start")
        trial.attempts.append(True)
        try:
            return original(store, *args, **kwargs)
        except sqlite3.OperationalError as failure:
            trial.codes.append(failure.sqlite_errorcode)
            if failure.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                trial.first_busy.set()
            raise

    try:
        with patch.object(AssistantStore, "complete_mobile_model_turn", overlap):
            yield trial
    finally:
        cleanup.set()
        for reader in trial.readers:
            reader.join(1)
        print(json.dumps({"ordinary_short_readers": len(trial.readers), "capture_only": True,
                          "real_writeback_attempts": len(trial.attempts), "sqlite_codes": trial.codes,
                          "reader_errors": trial.errors}), flush=True)


def verify():
    if not _isolated():
        raise AssertionError("synthetic private network namespace required")
    with ordinary_short_reader_overlap() as trial:
        _scenario(success=True)
    if set(trial.codes) != {sqlite3.SQLITE_BUSY} or len(trial.attempts) < 2 or trial.errors:
        raise AssertionError("did not exercise real transient BUSY followed by successful result-only writeback")


if __name__ == "__main__":
    verify()
