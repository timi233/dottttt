# Ordinary first SQLite write, from an empty private pair

This is a source-only experiment, not a launcher, installer, migration or
workflow change. It owns a fresh temporary directory with a synthetic
`Dottttt/data` subtree. It never resolves an installed profile, opens a
listener, starts a worker or loads real data. There is no external path
argument. The Windows branch requires GitHub Actions and the runner's
disposable `RUNNER_TEMP`; the independent POSIX branch proves SQLite ordering
only, not Windows ACL, sharing or identity.

The experiment creates both `assistant.sqlite` and its separate service-lock
file with create-only Win32 handles and an explicit current-owner descriptor.
The same directory and file handles are reviewed before any schema write and
kept until all SQLite handles close. The temporary directory and in-memory
test state are not product objects or launch capabilities. Unlike the
registered-first-write overlay, this case does **not** pre-format either file
and uses the unmodified Workbench, Inbox, AssistantStore and MarkdownActions.

1. Positive: the unformatted lease is held by the ordinary Workbench before
   the first Inbox DDL (`batches`). An independent connection observes that
   the lease is busy. The remaining ordinary constructors use the same
   guarded main-file name; all five SQLite handles close while the native
   path handles are still retained. SQLite's reported names check routing,
   not direct VFS handle identity.
2. Negative: an SQLite authorizer denies the first Inbox DDL. No later
   connections are opened. Both SQLite connections close under the guard,
   both files remain empty, and the ordinary startup guard will not treat
   that result as a new workbench on restart.

The existing disposable Windows source workflow can run
`evidence.desktop.test_ordinary_first_write_empty_pair.OrdinaryFirstWriteEmptyPair`
with expected count 2 and zero skips after a separate reviewed matrix change.
Use the workflow's existing `TEMP=TMP=RUNNER_TEMP` guard and pinned Python.
This fixture does not change the workflow or request that run.

Even a native pass would not wire creation into the ordinary EXE. Production
still must acquire the private directory and both leaves with no replacement,
provide one storage lifetime covering all ordinary opens and close, recover
interruption without adopting empty leaves, and obtain independent installed
evidence. Do not relax the existing zero-byte guard or copy the scratch
authorization/authorizer into the app.

## Unactivated staged product seam

[`windows_ordinary_fresh_storage.py`](../../windows_ordinary_fresh_storage.py)
holds the matching Windows KnownFolder while creating a missing vendor
directory with a protected current-owner descriptor. An existing final
`data` is checked for presence only and is not opened or changed. A new
private `.ordinary-unpublished-*` sibling contains both files and the
complete ordinary schema before the conventional name exists. Interruption
leaves only the separate stage. An explicit retry uses a new stage and does
not adopt or delete the previously abandoned one.

After all five staging SQLite connections and the native child handles
close, the existing same-volume Windows move publishes without replacement.
The vendor remains held, but **child-handle custody is not continuous across
the move**. The final directory, main and lease must have this invocation's
recorded identities. The checked main header must still be clean before any
final SQLite open. Final reacquisition failure yields no store and never
removes or changes the already published files. All final SQLite
connections close before final native handles are released.

Native validation is intended only under the Windows CI runner's disposable
temporary directory. POSIX exercises real SQLite and filesystem ordering with
substituted native handles, not Windows ACLs or rename semantics. No ordinary
launcher, installer, user setting or transport calls this seam. Before
activation require native and installed evidence for the non-elevated profile,
owned-listener gating, interruption, and orderly background shutdown. This
helper grants no pairing, connection, migration or release authority.
