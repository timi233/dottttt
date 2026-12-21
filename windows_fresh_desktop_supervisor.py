"""Unused source-only composition for one disposable fresh desktop lifetime.

Use only from a trusted controller before entering the GUI loop, never from
a GUI callback. No runtime construction, window import, CLI or installer.
"""
from dataclasses import dataclass
from enum import Enum, auto
from threading import Lock, current_thread, main_thread
from time import monotonic, sleep


class FreshDesktopStage(Enum):
    NOT_CONFIRMED = auto()
    ALREADY_ATTEMPTED = auto()
    START_NOT_READY = auto()
    DIALOG_FAILED = auto()
    DIALOG_RETURNED = auto()


@dataclass(frozen=True, slots=True)
class FreshDesktopReceipt:
    stage: FreshDesktopStage
    closed_and_stopped: bool = False


class FreshDesktopSupervisor:
    """Use one already-owned runtime and a synchronous desktop adapter.

    Only the post-GUI shutdown observation is timed. The offered runtime
    has non-waiting request_close / closed_and_stopped methods. This is
    not a bounded startup, process exit receipt or permission to reopen.
    """

    def __init__(self, runtime, show_dialog, *, shutdown_timeout=2.0):
        if type(shutdown_timeout) not in (int, float) or not 0 < shutdown_timeout <= 10.0:
            raise ValueError("expected a positive shutdown observation budget of at most ten seconds")
        self._runtime = runtime
        self._show_dialog = show_dialog
        self._timeout = shutdown_timeout
        self._admission = Lock()
        self._attempted = False

    def run(self, *, confirmed=False):
        if confirmed is not True:
            return FreshDesktopReceipt(FreshDesktopStage.NOT_CONFIRMED)
        if current_thread() is not main_thread():
            raise RuntimeError("fresh desktop controller requires the GUI main thread")
        with self._admission:
            if self._attempted:
                return FreshDesktopReceipt(FreshDesktopStage.ALREADY_ATTEMPTED)
            self._attempted = True

        stage = FreshDesktopStage.START_NOT_READY
        try:
            port = self._runtime.start()
            signal = self._runtime.signal
            if (type(port) is int and 1 <= port <= 65535 and signal is not None
                    and signal._matches_loopback_port(port) is True):
                stage = FreshDesktopStage.DIALOG_FAILED
                self._show_dialog(port, _ordinary_shutdown=signal)
                stage = FreshDesktopStage.DIALOG_RETURNED
        except Exception:
            # Report only the fixed stage. Never expose an exception containing
            # local data, use an alternative owner, or retry startup.
            pass
        finally:
            stopped = self._close_observation()
        return FreshDesktopReceipt(stage, stopped)

    def _close_observation(self):
        deadline = monotonic() + self._timeout
        try:
            # Returning False can mean the dialog already requested closure.
            # It is neither a success receipt nor a reason to try again.
            self._runtime.request_close()
            while monotonic() <= deadline:
                if self._runtime.closed_and_stopped() is True:
                    return monotonic() <= deadline
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                sleep(min(.02, remaining))
        except Exception:
            pass  # Without a clean observation, do not report stopped.
        return False
