# Future ordinary installed Windows workspace gate (not enabled)

Baseline `826783c`: the standard hosted installed smoke and Edge tests are
separate from the isolated source first-write fixture. Source evidence
`ORDINARY_FIRST_WRITE_EMPTY_PAIR.md` verifies creation/constructor ordering in
its own held slot; the installed private-directory contrast pre-creates that
directory and reports that the EXE-created primary is not proved for the
current user. Neither is a positive ordinary first-launch result.

After the normal launcher actually integrates fresh custody, explicitly add
`windows.installed_fresh_workspace_acceptance.run_fresh_workspace_acceptance(app, env)`
beside the existing ordinary smoke on the **same** staged and hash-checked
installer. Do not enable it for an arbitrary app, unsupported Windows build,
self-hosted machine, actual profile, or a pre-populated fixture. Do not add an
environment switch or hidden product path for it. The existing default and
precreated-directory controls remain in place.

- **Fresh:** create only an empty disposable LOCALAPPDATA before launch. Verify
  the unmodified ordinary EXE creates the workspace directory, primary SQLite
  file and separate service lease. Each has its own stable current-user
  owner/DACL on the same fixed NTFS volume, under the exact expected name.
  The lease must be busy while serving and available after a normal exit.
  Resume the same offline conversation across a restart, and require its
  exact visible native local-only checklist. An unavailable clipboard
  observation is not success.
- **Old:** start with existing valid synthetic legacy SQLite and an inherited
  directory not accepted by the private proof. Do not alter its ACL. The
  same installer must keep security metadata, identities and exact original
  history, and retain the exact native denial at the directory. Normal
  startup may legitimately change SQLite bytes in a migration, so do not
  compare raw bytes across this successful restart. The installed
  missing/zero-byte recovery control is where refusal must leave the bytes
  unchanged.
- These are observations from a hosted Windows identity (not proof of a
  standard-user token on physical machines). Keep source first-DDL guard and
  failure evidence independent: a running ordinary EXE and post-start native
  facts do **not** by themselves prove native handle lifetime before it is
  ready, continuous write custody, pairing, or release readiness.
