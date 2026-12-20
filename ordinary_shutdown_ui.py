"""Owner acknowledgement and nonblocking Tk shutdown status, default off.

Wire only after the ordinary backend can keep custody independently of Tk,
drain admitted requests and worker/scheduler, and publish a truthful terminal
receipt after releasing stores and native handles. No CLI, network, profile,
permission, task cancellation, or automatic retry is defined here.

Close-to-tray is separate from the private explicit Exit seam. The owner
must first use the ordinary request drain, stop workers/reminders and
close the stores on the existing lifetime. A still-pending result keeps both
the owner and UI alive; only a verified final receipt may call root.quit.
A failed/dismissed status view must not fall through to synchronous teardown.
"""
from enum import Enum, auto
from threading import Event, Lock, TIMEOUT_MAX, current_thread


class OrdinaryShutdownState(Enum):
    RUNNING = auto()
    WAITING = auto()
    CUSTODY_RETAINED = auto()
    NOT_CONFIRMED = auto()
    CLOSED = auto()


class OrdinaryShutdownSignal:
    """A one-shot request and fixed status; only the backend owner can report."""

    def __init__(self):
        self._owner = current_thread()
        self._guard = Lock()
        self._requested = Event()
        self._state = OrdinaryShutdownState.RUNNING
        self._port = None

    def _bind_loopback_port(self, port):
        """The same owner may bind the one ordinary listener before handoff."""
        self._check_owner()
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("expected the live ordinary loopback port")
        with self._guard:
            if self._port is not None or self._state is not OrdinaryShutdownState.RUNNING:
                raise RuntimeError("ordinary shutdown listener is already bound or retiring")
            self._port = port

    def _matches_loopback_port(self, port):
        with self._guard:
            return (type(port) is int and self._port == port
                    and self._state is OrdinaryShutdownState.RUNNING)

    def request(self):
        with self._guard:
            if self._state is not OrdinaryShutdownState.RUNNING:
                return False
            self._state = OrdinaryShutdownState.WAITING
            self._requested.set()
            return True

    def state(self):
        with self._guard:
            return self._state

    def _check_owner(self):
        if current_thread() is not self._owner:
            raise RuntimeError("ordinary shutdown status requires the service owner")

    def wait_requested(self, *, timeout):
        """Owner-side observation only. Tk never calls this waiting method."""
        self._check_owner()
        if type(timeout) not in (int, float) or not 0 <= timeout <= TIMEOUT_MAX:
            raise ValueError("ordinary shutdown observation requires a finite timeout")
        return self._requested.wait(timeout)

    def report(self, state):
        """CLOSED is reserved for verified drain, shutdown and store release."""
        self._check_owner()
        if type(state) is not OrdinaryShutdownState or state not in (
                OrdinaryShutdownState.CUSTODY_RETAINED, OrdinaryShutdownState.NOT_CONFIRMED,
                OrdinaryShutdownState.CLOSED):
            raise ValueError("unknown ordinary shutdown result")
        with self._guard:
            if self._state is OrdinaryShutdownState.RUNNING:
                raise RuntimeError("ordinary shutdown has not been requested")
            if self._state is OrdinaryShutdownState.CLOSED or state is self._state:
                return False
            self._state = state
            return True


_MESSAGES = {
    OrdinaryShutdownState.RUNNING: "正在等待本机服务开始收尾。",
    OrdinaryShutdownState.WAITING: "正在等待已经接收的操作结束。不需要重新提交。",
    OrdinaryShutdownState.CUSTODY_RETAINED: "还有操作没结束，本机服务仍保留工作区。请保持这个窗口打开。",
    OrdinaryShutdownState.NOT_CONFIRMED: "还不能确认本机服务已结束。不会强制关闭，请保持这个窗口打开。",
}


class OrdinaryShutdownDialog:
    """Wire only to explicit Exit, not the desktop's hide-to-service action."""

    def __init__(self, parent, signal, on_closed):
        if type(signal) is not OrdinaryShutdownSignal or not callable(on_closed):
            raise TypeError("expected the ordinary shutdown signal and a UI completion callback")
        self._parent, self._signal, self._on_closed = parent, signal, on_closed
        self._thread = current_thread()
        self._window = self._detail = self._timer = None
        self._started = False

    def request_close(self):
        """Show progress and signal once. False never requests forced exit."""
        self._check_thread()
        if self._started:
            return False
        if self._parent.grab_current() is not None:
            return False  # Do not steal another flow's modal ownership.
        from tkinter import Toplevel, ttk

        self._started = True
        win = None
        try:
            win = self._window = Toplevel(self._parent)
            win.withdraw()
            win.title("退出本机服务")
            win.transient(self._parent)
            win.resizable(False, False)
            body = ttk.Frame(win, padding=20)
            body.pack(fill="both", expand=True)
            ttk.Label(body, text="正在退出本机服务", font="TkHeadingFont").pack(anchor="w")
            self._detail = ttk.Label(body, text=_MESSAGES[OrdinaryShutdownState.WAITING],
                                     wraplength=330, justify="left", takefocus=True)
            self._detail.pack(anchor="w", pady=(8, 0))
            win.protocol("WM_DELETE_WINDOW", self._ignore_dismiss)
            win.bind("<Escape>", self._ignore_dismiss)
            win.bind("<Destroy>", self._destroyed, add="+")
            win.deiconify()
            win.grab_set()
            self._detail.focus_set()
            # Arm the observer before sending the one-shot shutdown request.
            self._timer = self._parent.after(100, self._poll)
        except Exception:
            if win is not None:
                win.destroy()
            self._window = self._detail = None
            self._started = False
            raise
        self._signal.request()
        return True

    def _check_thread(self):
        if self._thread is not current_thread():
            raise RuntimeError("ordinary shutdown dialog must stay on its Tk thread")

    @staticmethod
    def _ignore_dismiss(_event=None):
        return "break"

    def _poll(self):
        self._check_thread()
        self._timer = None
        win = self._window
        if win is None:
            return
        state = self._signal.state()
        if state is OrdinaryShutdownState.CLOSED:
            self._window = self._detail = None  # Invalidate even a stale polling callback.
            if win.grab_current() is win:
                win.grab_release()
            win.destroy()
            self._on_closed()  # UI only (e.g. root.quit); no backend calls here.
            return
        self._detail.configure(text=_MESSAGES[state])
        self._timer = self._parent.after(100, self._poll)

    def _destroyed(self, event):
        if event.widget is not self._window:
            return
        self._window = self._detail = None
        if self._timer is not None:
            from tkinter import TclError
            token, self._timer = self._timer, None
            try:
                self._parent.after_cancel(token)
            except TclError:
                pass  # The parent can be in its own Tk destroy sequence.
        # A lost window is not a service completion receipt.
