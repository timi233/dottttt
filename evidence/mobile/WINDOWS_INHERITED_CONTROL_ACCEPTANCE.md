# Native Windows inherited-control evidence (not a product route)

Use a disposable, ordinary-user **Windows CPython** runner with this
checkout and a fixed local NTFS interpreter. No install, administrator, network, listener, account, desktop
backend, app database, model or pre-existing process is needed. This is an
evidence entry only; the Windows source regression runs it on its
disposable runner. The installer does not include or activate it.

    py -3 -I -S -B evidence/mobile/run_windows_inherited_control_acceptance.py --require-native -v

The native cases must execute (no skips) before counting this as Windows
evidence. The workflow requires them and bounds the step independently.
Linux can run the portable protocol and lifetime checks by omitting `--require-native`;
native cases will explicitly skip, and that run is not Windows evidence.

## Opt-in lifecycle candidate

`windows_fixed_child_lifecycle.py` is an inert source-only helper called by
this fixture with explicit `opt_in=True`. No app route calls it, and it grants
no permission. It does not accept an executable, arguments, paths to a peer,
a PID or a network target. Use one `with` scope on its creation thread; do not
transfer the scope or read/write through an escaped object. Another helper
scope in the process cannot overlap this one. This does not serialize unrelated
code that may launch its own inheriting processes on that runner.

The parent talks through a scoped exchange, not raw process/thread/pipe
handles. After resume, the exact frame sequence is one generation read and
accept, one operation install and withdrawal, each with a fixed-size
receipt, then one terminal observation and a clean exit check. The fixture
validates scope, receipts and the final observation; the helper enforces
sizes/order but cannot authenticate those meanings. There is one aggregate
deadline starting before the image query for the staged child and extending
through the exchange and exit check, not a new timeout or retry for each
message. An incomplete frame, timeout or expired scope never unlocks a
subsequent step. Exit retires all exchange methods before closing the exact
owned handles; separate finite wait is used for emergency cleanup.

This is not general cancellable Win32 I/O. It uses private anonymous
synchronous pipes with one reader/writer per endpoint and only a few known
bytes against a requested 4 KiB buffer. Deadline checks bracket individual
calls and reject a late result; they cannot interrupt a blocked kernel call.
Creation itself is outside the exchange deadline. The disposable CI step
remains the outer watchdog. Production still needs bounded cancellable I/O
and independently verified launcher, profile and application authority.

## Portable replay cases

The same entry point runs in-memory transcripts through the actual parent
driver and scoped exchange, without querying a process or waiting for a
Windows pipe. A prior successful DRAINED record cannot retire the same
operation UUID in a new generation, even with the same digest and expiry.
The exact current generation still refuses a different operation, digest
or expiry. Missing, short, timed-out or wrong-phase INSTALL cannot send
withdrawal or consume a drain record. An exact DRAINED record needs
terminal EOF; trailing bytes, timeout, and INSTALL replay do not count.
These prove record correlation and ordering, not authentication of a peer
or Windows scheduling, cancellation, inherited-handle or exit behavior.

## Scoped OP role observation

The fixture can bind a one-use role only after exact GEN/INSTALL records
and a fresh liveness observation from its own retained process handle.
The role is local bookkeeping for that one exchange, exact operation
projection (including scope, generation, digest and expiry), and owning
thread. It is not a new permission/authenticator. Exiting the owned
process scope invalidates the role; a replacement launch cannot reuse it.
No PID or process name can select the role.

Cancellation cuts off the local role before trying withdrawal. This is
distinct from confirmed drain, which requires an exact DRAINED frame
followed by EOF on the original OP lane. Wrong operation never withdraws.
EOF without that frame, extra bytes, a failed write, a retired process
scope, and even clean child exit do not prove drain. Native cases exercise
live cancellation, child exit with and without matched completion, and a
restart with an unwithdrawn prior role. Portable in-memory cases prove
cutoff ordering and one-use behavior after simulated write timeout, and
no withdrawal after simulated loss of liveness. They do not prove
Windows I/O cancellation or OS isolation.

## Model-handoff precondition (evidence only)

This opt-in test composes the existing owned-child exchange with the actual
local NativeOperationAuthority in memory. A fixture-selected synthetic
scope, operation and prompt are separately reviewed with both rights.
The same live child independently recomputes the digest from its own fixed
prompt; only the exact OP installation receipt can complete the role. The
fixture's point check consumes one local decision for the exact retained
process scope, projected review, original operation and original prompt.
It refuses another creation, reconstructed projection, changed text,
replaced receipt and either authority or role cutoff. Even if withdrawal
ends with EOF and no DRAINED receipt, a still-current review cannot hand
off after that local cutoff. No caller connects
this result to a model or transport. It is not a cached authorization or
evidence that revocation can recall bytes already sent.

The production seam would still need the separately authenticated native
route/profile/selection and storage identity fence, then a fresh check
inside the existing short egress handoff before the first write. SQLite
readiness, thread/row stamps, peer claims and existing results never grant
this role. Platform guards and release behavior are unchanged.

## What the native check observes

- Four ordinary anonymous unidirectional pipe handles become the two exact
  GEN/OP logical lanes. The fixture starts only the same fixed local script,
  using this Python executable, an explicit
  `STARTUPINFO.lpAttributeList["handle_list"]`, and a suspended initial
  thread. CPython's Windows process wrapper returns native process/thread
  handles. The application never reads or supplies a process ID.
- Open the resolved Python image before creation and hold the non-inheritable
  file handle with read-only sharing through child cleanup. Require a fixed
  drive, NTFS, a canonical path and a non-reparse file leaf. Before resume,
  obtain the image name from **only** the returned live process handle.
  Require the exact path and independently reopen it to compare volume serial
  and 128-bit file ID against the held image. An injected changed volume
  after this second genuine query must fail. This is a comparison against
  the name returned by Windows, not inspection of mapped executable bytes.
- Repeat the successful exchange across two creations. Reject a previous
  launch's equal-looking image record, a synthetic numeric process claim
  (never passed to Windows), and reused or expired resume callbacks. Each
  attempt spends its own local callback, even on failure. The Python object
  identity check is fixture lifetime bookkeeping only, not authentication.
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
The check does not lock ancestor directories, bind a script, dependencies or
profile, simulate an actual path swap, or verify a reviewed hash/signature.
Even a green disposable Windows result would not prove a protected installed
launcher and image/profile pinning, real desktop/phone handoff, or any
cross-host trust. Keep product behavior disabled pending those separately
reviewed requirements.

Official interface references:
[Win32 handle allow-list](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute),
[anonymous pipe inheritance](https://learn.microsoft.com/en-us/windows/win32/ipc/pipe-handle-inheritance),
[initial thread suspension](https://learn.microsoft.com/en-us/windows/win32/procthread/suspending-thread-execution),
[process image name](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-queryfullprocessimagenamew),
[volume and file identity](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_id_info),
[CPython Windows subprocess bridge](https://github.com/python/cpython/blob/3.13/Lib/subprocess.py).
