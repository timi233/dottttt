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
