# Native Windows inherited-control evidence (not a product route)

Use a disposable, ordinary-user **Windows CPython** runner with this
checkout. No install, administrator, network, listener, account, desktop
backend, app database, model or pre-existing process is needed. This is an
evidence entry only; the Windows source regression runs it on its
disposable runner. The installer does not include or activate it.

    py -3 -I -S -B evidence/mobile/run_windows_inherited_control_acceptance.py --require-native -v

The native cases must execute (no skips) before counting this as Windows
evidence. The workflow requires them and bounds the step independently.
Linux can run the portable protocol checks by omitting `--require-native`;
native cases will explicitly skip, and that run is not Windows evidence.

## What the native check observes

- Four ordinary anonymous unidirectional pipe handles become the two exact
  GEN/OP logical lanes. The fixture starts only the same fixed local script,
  using this Python executable, an explicit
  `STARTUPINFO.lpAttributeList["handle_list"]`, and a suspended initial
  thread. CPython's Windows process wrapper returns native process/thread
  handles. The application never reads or supplies a process ID.
- Before resuming, close the supervisor's duplicate child ends. An
  additional **own** inheritable but excluded decoy must already read EOF
  while both intended child writers remain open and the new process handle
  remains live. Thus an unrelated inherited writer or process exit cannot
  be mistaken for correct custody. The child verifies exactly four
  distinct inheritable pipe locators, clears their inheritability, and
  uses only the synthetic role-specific record grammar.
- Assert the exact fresh generation followed by the exact operation
  fingerprint, not reported PID, SID, certificate, or loopback data. The
  **same exact child** supplying the wrong operation receipt is rejected.
  Also exercise wrong scope, truncated or missing installation receipt,
  child exit without matched DRAINED, and a matched receipt followed by
  extra data. Actual full wrong ACK, observed short bytes, EOF and timeout
  are distinct receipts in the test. The good path requires a matching drained
  record and expected terminal closure. A separate error-cleanup case discards the exact owned
  process before letting it execute.
- Wait/exit and cleanup act solely on the process handle returned by this
  one creation. The fixture closes both process and thread handles. It
  does not query or touch unrelated processes. Parent/child read deadlines
  and individual frame limits are bounded; synchronous writes are restricted
  to this known tiny exchange and its empty/dedicated pipe buffers. This
  does not demonstrate production cancellation of arbitrary blocked writes
  or resistance to privileged/same-user handle duplication.

The fixture deliberately grants no runtime, model, app or relay authority.
Even a green disposable Windows result would not prove a protected installed
launcher and image/profile pinning, real desktop/phone handoff, or any
cross-host trust. Keep product behavior disabled pending those separately
reviewed requirements.

Official interface references:
[Win32 handle allow-list](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute),
[anonymous pipe inheritance](https://learn.microsoft.com/en-us/windows/win32/ipc/pipe-handle-inheritance),
[initial thread suspension](https://learn.microsoft.com/en-us/windows/win32/procthread/suspending-thread-execution),
[CPython Windows subprocess bridge](https://github.com/python/cpython/blob/3.13/Lib/subprocess.py).
