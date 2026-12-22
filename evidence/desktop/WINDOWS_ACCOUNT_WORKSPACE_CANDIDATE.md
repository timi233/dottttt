# Dormant, fresh-only per-account workspace candidate

**Not an installed feature.** No normal launcher, command line, settings switch,
service, phone, migration, network, model, registry or credentials. Account
enrollment and cold reopening are separately named explicit in-process calls.
The return value is scoped store access for a cooperating host; no user-facing
path currently supplies the confirmation. Do not turn a directory chooser or an
HTTP boolean into an enrollment grant.

**Decision before activation:** trust the currently logged-in Windows account
and OS. A separate registration is independent of a copy/replacement of the
workspace, not of other code trusted as that user. It is not authentication of
the app binary, protection from malicious same-SID/admin code, exact historic
contents of an unchanged file, or a defense against coordinated machine/volume
rollback. It uses neither DPAPI nor Credential Manager. Do not select this
design if an independent security principal or external rollback authority is
required.

## Custody and interrupted operations

- The fixed nonroaming LocalAppData KnownFolder must agree with the actual
  ordinary profile. Bounds, fixed NTFS volume, ancestors, no-reparse final
  canonical paths, protected owner ACLs, distinct native IDs and single-link
  regular files are verified using existing guard primitives. The candidate
  never chooses or opens the old ordinary database. Its workspace is
  `Dottttt/account-workspace-v1`, its separate owner root is `Dottttt.Owner.v1`.
- Fresh explicit enrollment exclusively creates the private owner root. An
  already-present root or candidate slot is never re-enrolled. All files are
  new and exclusively named. A fresh *unpublished* lease is initialized with a
  4 KiB empty database from SQLite's in-memory serializer, not copied from a
  fixture or another user. The exact CREATE_NEW native writer denies other write
  and delete opens; the newly flushed object gets a separately verified
  no-delete read guard **before** that writer closes. The initialized lease
  avoids an otherwise real first BEGIN IMMEDIATE leaving a rollback sidecar
  when an idle service abruptly exits. No journal options or deadlines change.
- A 96-byte fixed record is flushed at pending.v1. It binds volume and immutable
  expected identities for owner directory, record itself, workspace directory,
  lease and primary; there's no user content. First publish the reviewed new
  workspace on the same volume without replacement, re-pin the exact files,
  then switch pending.v1 to active.v1 without replacement. No two-location
  atomicity claim: empty/pending/partial/conflicting registrations deliberately
  stop, whether before or after workspace publication. They are not
  automatically resumed, renamed, adopted, deleted or repaired.
- Cold open acquires the independent active record first under read-only sharing
  (deny write/delete), confirms its exact owner/root/volume, then ensures the
  workspace corresponds to its expectations before **any disk SQLite open**.
  The actual Workbench takes its existing separate write lease before opening
  the primary, as usual. Clean close releases guard handles last. A hot journal
  found on either file is not silently replayed or erased. An abrupt idle exit
  after a committed turn is distinct from a crash that left a real hot journal.
- There is no “rebind anyway”. If either side is lost, suspect or restored from
  different objects, the original remains untouched. A separately reviewed
  recovery UX would be required before activation; recovery to a new explicit
  space is not the original identity. No installer takes over legacy data
  or silently resets a pending record. No claim of power-loss durability beyond
  flushed/published metadata and fail-closed independent comparisons.

## Evidence and remaining work

`python -B -m unittest -v test_windows_account_workspace_candidate` runs genuine
new child processes, real SQLite commits and locking, abrupt exits before both
publications and after committed rows, identity substitutions, explicit refusal
and same-title original receipt comparison. Linux models only NTFS-specific
operations and cannot prove native ACLs, share modes, moves or Windows battery/
power behavior. A native-only case specifically checks Win32 error 32 on a
competing writer while a new lease is under exclusive-write creation, and an
overlapping reader obtains the original identity. On Windows the suite is
restricted to a disposable hosted temp NTFS profile; the actual user profile is
never used. Before activating, independently validate that native case, the
ordinary first-DDL/lease/close seam and the installed explicit enrollment and
independent relaunch on an approved, clean Windows 11 x64 standard-user machine.
No device, installer integration, scheduler/HTTP service, UI acceptance or
redistributable package is proved here.
