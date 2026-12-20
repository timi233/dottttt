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

## Unactivated product seam

[`windows_ordinary_fresh_storage.py`](../../windows_ordinary_fresh_storage.py)
reuses the same no-replace native operations and keeps an independent
ordinary storage context through all five SQLite closes, including
partial-construction failure. It requires an already existing, verified
`Dottttt` vendor directory under matching Windows KnownFolder/launcher paths
and exclusively creates a new `data` directory. An existing `data` is
never opened as a fallback or ACL-edited. Neither normal startup nor any
phone or transport adapter imports this seam. No workflow or installer was
changed.

Before using it in `serve`, separately verify vendor creation for a genuine
first install, refusal/recovery for interruptions (including the gap before
the lease file exists and after some schema commits but before readiness),
owned-listener gating, and the lifetime of workers and stores in the actual
installed executable. The existing ordinary restart check is unchanged and
a visible path is not proof of a completed fresh start. Continue to require
separately observed native installation and phone authorization.
