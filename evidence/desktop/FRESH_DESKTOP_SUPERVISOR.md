# One-use fresh Windows desktop supervisor (source only)

The unused supervisor in `windows_fresh_desktop_supervisor.py` holds an
already selected runtime and a synchronous desktop adapter. It does not
construct or import either one. A future isolated build would have to
verify a fresh disposable profile and request explicit consent before
calling this controller from the GUI main thread, outside the event loop.
There is no stock launcher, CLI, frozen installer or external entry here.

After literal consent, it makes at most one startup attempt. It hands only
that attempt's live loopback port and bound shutdown signal to the desktop.
When the dialog returns or startup/the dialog faults, the controller requests
natural closure once and checks the runtime's non-waiting
`closed_and_stopped()` observation to a finite deadline. Neither the poll nor
its sleeps are wired to any Tk callback. A pending, failed, late or absent
receipt stays unconfirmed; no kill, forced close, alternative backend or retry
occurs. The result distinguishes startup/dialog outcome from proven cleanup
of the same runtime. The deadline does not bound the underlying startup call,
event loop, or OS process exit. It does not authorize reopening.

`python -B -m unittest test_fresh_desktop_supervisor` uses only fakes for
runtime, signal, dialog and elapsed time. No port, SQLite, Windows or GUI is
used or proven by this test. Independently proven native custody, frozen
artifact wiring, and profile resolution remain separate gates.
