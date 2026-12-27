# Conditional Win11 standard-user current-source custody gate

**Native result: not run.** The available cloud execution environment is
Linux. On the exact reviewed development baseline
`e5e97b50c29c37bbecd7fcce60dac0d66da679e6`, the hosted
[Windows job](https://github.com/timi233/dottttt/actions/runs/52077709516)
reported **Microsoft Windows Server 2025** for both source and installed
runners. The current workflow's labels (`windows-latest` and
`windows-2025`) are not evidence of a Windows 11 desktop with a genuine
standard user. No user's computer, account, privilege, runner
configuration or OS setting was changed.

The separate historical
[registered-first-write gate](registered_first_write/run_candidate.py)
intentionally refuses changed base sources. The actual current source job
refused `assistant_store.py` before applying its old overlay:
`base changed: review candidate before testing assistant_store.py`.
Its old expected blob is `9993f641d986398707cc0834ae14d5cd1b7cc6d6`;
the reviewed baseline's actual blob is
`bb4ce901bde8a1e87d353b4ba274e1069c6607e1`.
Both the historical hashes and its failure remain untouched. The new
conditional gate does not run that candidate or satisfy it by substitution.

## R87 independent review of the historical refused overlay

For exact current commit `74c9863c441425f2f0db239b25883b21d3d03be8`, both
historical PRE blobs were obtained read-only from the project and locally
verified by Git blob identity. The exact differences are:

| Input | Historical PRE blob | Current blob | Text difference |
| --- | --- | --- | --- |
| assistant_store.py | `9993f641d986398707cc0834ae14d5cd1b7cc6d6` | `d57b881fe848f2637633341e903f724ed1f46086` | +700/-80 |
| server.py | `caadf42e93fcf654a881d06c84c6031d76b050d5` | `fc394bf606932dd19f0312a5a3ecb1bebd2b9580` | +656/-51 |

Read-only `git apply --check --no-index --whitespace=error` of the unchanged
historical seams against this exact current source refused both files
(`assistant_store.py:82`, `server.py:309`). Neither the overlay nor PRE/POST
pins were changed or applied. Concrete startup semantics have changed, not
merely later unrelated features:

- Current `AssistantStore.__init__` initializes recurring epoch/active/
  deleted state; the old extracted local guards contain only the lock and
  native-mobile thread-local. Current schema additionally creates
  `assistant_native_turn_origins`, used by one-shot admission and model
  history exclusion. The historical schema/connection extraction cannot
  establish the current first-open initialization contract.
- Current Workbench preserves a proven SQLite FULL at service-lock admission,
  rather than treating it as an unknown lock error, and now builds its
  schema under a single BEGIN IMMEDIATE transaction via
  `_initialize_schema_rows`. The historical runtime extraction and first-DDL
  fixture cannot be copied over without independently checking new transaction
  boundaries, denied DDL cleanup, registered connection and lock lifetime.
- Current `serve` includes ordinary request draining and native lifetime/
  shutdown ownership that did not exist in the pinned server. Even a freshly
  adjusted source overlay could not attest an independently observed
  installed child or true standard-account first write by itself.

The dormant current-source gate described below is distinct and opens current
ordinary storage under its own native holds; it remains unexecuted on the
required Windows 11 x64 standard-account workstation. This review narrows
the compatibility blockers; it is not a new pin, authorization, native test,
installed proof, or an instruction to bypass the failed historical gate.

## Admitting one disposable native source test

This is for a future **independently approved, already provisioned, fresh
disposable Windows 11 x64 QA desktop**, signed in with a genuine local
standard account. Do not use a real person's profile, a filtered
administrator, a newly constructed restricted token, a hosted Server image
or a redirected/faked LocalAppData. Do not install software, change an
account, profile or ACL, seek elevation, or run this on a user's machine.

The operator must supply an independently reviewed exact checkout SHA
which includes this gate, in a clean checkout. No pin may be generated from
an arbitrary current source and called pre-approved. The test is dormant,
not registered in any CI or launcher, and uses the already available
native Python. Only after the independent disposable-machine approval,
set `DOT_TEST_WIN11_STANDARD_CUSTODY=1`, and run:

```powershell
python -I -S -B evidence/desktop/windows_standard_source_custody.py --commit REVIEWED_40_HEX_SHA --preflight-only
python -I -S -B evidence/desktop/windows_standard_source_custody.py --commit REVIEWED_40_HEX_SHA
```

The existing strict native workstation/token/profile screen must match
twice and the exact bound profile/token/identities are rechecked during
each writer phase. The checkout SHA and clean status must match. The
real KnownFolder profile must be ordinary, fixed NTFS, and initially
without the vendor directory, installed executable, shortcut,
registration or local-server conflict. The native creation-parent
check must pass without ACL repair. Any refusal or missing native check
is a blocked gate, not a skipped success and not approval to alter the
profile. Even a matching preflight does not write, install or enable
anything. Only the second command, when independently authorized, mutates
the disposable synthetic profile.

## Candidate acceptance, not installed first-run evidence

The harness uses the existing dormant current-source
`windows_ordinary_fresh_storage._open_new_ordinary_storage` seam. It has
no network listener, worker startup, model, attachment/credential
operation or installer. It independently observes all three actual native
handles per stage and final scope, exact FileIds/current-owner private ACL
and the kernel's DELETE sharing violation before SQLite opens, and the
busy service lease at the first Inbox DDL. A native observer does not grant
access on behalf of the underlying storage. Its sole fault injection is
denial of the exact first DDL in SQLite's authorizer.

1. Deny first `batches` creation: only the two attempted SQLite connections,
   both closed before the retained native handles, no conventional
   `data` publication, both denied stage files still empty. No repair,
   adoption or reuse of the denied stage.
2. Positive on a separately created stage: five ordinary connections open
   under original retained native handles and a busy lease; all five close
   before each original native handle closes. Independently recheck the
   vendor hold and exact identities before native no-replace publish.
   Child handles must *not* be held through the directory move; the original
   identities must be reacquired before the final first reopen. This is not
   uninterrupted child-handle continuity across rename.
3. A real local offline tracked conversation is saved and independently read
   after final close. All five final SQLite handles close before their
   original native holds, the service lease becomes available, and the
   denied stage stays unchanged. Both slots must contain precisely the
   ordinary primary and lease files and nothing else, with no mobile
   credential directory or material in the vendor. This is **absence** of
   credentials, not evidence of a future safe credentials location or
   normal pairing initialization.

The runner intentionally leaves the new synthetic stage and data to its
disposable-VM teardown. No install, app restart, old candidate overlay,
default application startup, real account or model, network exposure,
phone grant, native installed-child custody or release is tested. The
ordinary installed application remains a separate gate; none of the
source witness observations may be used to fill the missing independent
installed collector's event stream.

The CLI refuses Linux before profile discovery (observed). The portable
test `python -B -m unittest -v test_windows_standard_source_custody`
passes four observer-policy controls: no profile access before admission,
stable two-snapshot requirement, handle/leaf mismatch refusal, and denial
of premature/reordered native release while the fixture holds actual
SQLite connections. These are not a native handle or standard-account
witness. If native QA has not completed, continue reporting Windows 11
standard-user source and installed custody as unproved.
