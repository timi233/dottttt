"""Normal native Withdraw after proven original writeback BUSY, with active reader."""
import sqlite3

from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.run_enrolled_text_independent import _scenario
from evidence.mobile.run_enrolled_text_native_reader import ordinary_short_reader_overlap


def verify():
    if not _isolated():
        raise AssertionError("synthetic private network namespace required")
    with ordinary_short_reader_overlap() as trial:
        def withdraw(channel, permission):
            if not trial.first_busy.wait(2) or trial.cursor_released.is_set():
                raise AssertionError("native owner did not receive a real BUSY before the short app read released")
            if not channel.revoke_send(permission, confirmed=True) or trial.cursor_released.is_set():
                raise AssertionError("ordinary native Withdraw did not complete while app reader still held its lock")
            if not trial.cursor_released.wait(1):
                raise AssertionError("ordinary reader did not release its bounded snapshot")
            worker = channel._worker
            if worker is None:
                raise AssertionError("there was no actual text dispatch before withdrawal")
            worker.join(1)
            if worker.is_alive():
                raise AssertionError("revoked original worker did not finish; late writes not yet auditable")

        _scenario(success=True, revoke_after_busy=withdraw)
    if trial.codes != [sqlite3.SQLITE_BUSY] or len(trial.attempts) != 1 or trial.errors:
        raise AssertionError("a result persistence retry ran after native owner withdrawal")


if __name__ == "__main__":
    verify()
