# Frozen Windows first-run custody oracle (not wired)

This is a three-way validator for one independently observed installed
lifetime. It does not collect Windows events or create a CLI, API, launcher,
deployment or workflow. There is currently no installed collector. Absence of
a reviewed native observer or independently pinned binding is
`verifier_unavailable`; partial, contradictory or negative trace means
`workspace_not_proved`. Complete evidence permits only the one scoped
`workspace_proved` verdict, not release or authority.

The future independent observer must pin the installed image from the
verified artifact, native process PID and creation time, exact KnownFolder
role and ID, interactive session and SID. It must observe the relevant file
roles and native operations before first SQLite open, with zero lost
events. App booleans, generic JSON, after-ready snapshots and the older
source-level `opened`/`closes` fields cannot establish that. The older
source oracle may run elevated and does not bind the installed executable.
These in-memory values do not authenticate themselves. If the required
observer cannot be obtained, the verdict stays unavailable.

Require the actual child's non-elevated medium token, ordinary data path
absent (not inaccessible), exclusive owned loopback bind, then exact
private same-volume NTFS identities and no-delete holds. Validate every
SQLite open under the tracked handle and live lease; an already accepted
write must finish after seal with the guard still held. Require zero
remaining work and actual join results, verified SQLite/native close order,
process exit and independent exact saved-receipt/lease/socket readback.
No child handle spans the staging rename: no live SQLite at the no-replace
move, parent retained continuously, then reacquire the original FileIds
before any final SQLite open. No second process/cold reopen, pairing,
restore or release authority flows from this result. Non-elevation alone
does not assert Windows 11 target/standard-account installation.

Synthetic tests exercise comparable event ordering only. A future independent
collector can draw artifact/profile context from
`windows/native_profile_installer_baseline.py` and native probe shape from
`evidence/desktop/native_fresh_owned_runtime.py`. No product files, existing
profiles or devices were modified or inspected as part of this patch.

There is now one source-only **partial** capture primitive,
`installed_child_observation.observe_pinned_child`. An independent controller
must already own the child handle from launch and have pinned the verified
installed EXE and its reviewed ancestry before that launch. The primitive
borrows both handles, does not open a process by PID, and opens only query
access to the child's token. It matches the canonical process image name to
the still-held file's name, single-link non-reparse attributes and FileId,
checks PID/creation FILETIME and native x64, then checks the exact expected
SID/session and non-elevated medium token twice. It closes its own query
handles and rechecks the child and image before returning a private typed
sample. It does not prove the initial pin/launch history, a mapped-image
file ID independent of that history, a standard account, or continuous token
custody. No installed controller calls it and no timeline event or verdict
is emitted. Synthetic tests exercise failure behavior, not native acceptance.

Win32 reference: [GetProcessTimes](https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes),
[QueryFullProcessImageNameW](https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-queryfullprocessimagenamew),
[GetTokenInformation](https://learn.microsoft.com/windows/win32/api/securitybaseapi/nf-securitybaseapi-gettokeninformation).

### Observing the held child at exit

`installed_child_exit.observe_pinned_exit` only borrows the original retained
child handle and requires the matching independent binding and live child
sample above. It does not find, launch, signal, terminate, close, duplicate or
open a process or token. The controller must still own that same handle and
not close/reuse it concurrently. The sampler checks PID/creation FILETIME
before a single zero-time wait. Only a signaled process yields an exit-code
query; creation and termination FILETIMEs are checked again on the held
handle. A completed child can have a nonzero code: this is negative evidence,
not clean exit. An unsignaled/invalid/changed observation yields no sample.
This supplies at most the values for `process_exited` at the right sequence.
It cannot prove prior worker drain, cleanup order, independent readback,
continuous custody or cause of exit; no timeline, launcher or workflow uses
it. Only synthetic tests are included.

Win32 reference: [WaitForSingleObject](https://learn.microsoft.com/windows/win32/api/synchapi/nf-synchapi-waitforsingleobject)
and [GetExitCodeProcess](https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-getexitcodeprocess).
