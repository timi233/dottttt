# Native fresh ordinary runtime: dormant one-shot source acceptance

This gate tests the optional Windows source runtime, not the installer, stock
launcher, or restart. It is deliberately unreachable from the existing CI
workflows. No workflow is added or triggered by this source patch.

A future reviewed dedicated `native_fresh_ordinary_runtime` job on the genuine
fresh GitHub-hosted Windows Server 2025 x64 VM may use a single push based
directly on the reviewed baseline and admitted by the source script. The
activation change must add the exact named one-shot workflow with only the
explicit allowed delta and subject in the script. If activation follows
later unrelated commits, review a new exact parent and delta rather than
reusing these pins. Run with clean checkout,
first attempt, read-only contents, no checkout credentials/provider keys and
a bounded job timeout. Set TEMP and TMP to the existing RUNNER_TEMP, never
change USERPROFILE, LOCALAPPDATA, KnownFolder, or any descriptor.

```powershell
python -I -S -B evidence/desktop/native_fresh_owned_runtime.py --commit "$env:GITHUB_SHA" --preflight-only
python -I -S -B evidence/desktop/native_fresh_owned_runtime.py --commit "$env:GITHUB_SHA"
```

Preflight borrows only the installed-baseline's **read-only** profile and
no-existing-target checks; it does not call its historical one-time gate,
installer, or registration steps. It also requires the real profile parent
to pass the unchanged native create-parent policy. That parent may refuse
on the hosted image. A `protected_parent` result is not a pass: do not repair
or relax its descriptor, substitute a temp KnownFolder, or re-run an old job.

Before either real first SQLite open (staging and published destination), the
runtime must own its actual listener, and its distinct directory, main and
lease identities and private descriptors must already match. An independent
passive DELETE-access probe must find all three held. It never attempts to
delete or rename. Observer handles close before this check; no observer
substitutes the provider, flags or native APIs. Staging and live opens are
exactly five each. Identities and descriptors are compared across publish,
not as evidence of continuous child-handle ownership across the move.

The only write request creates one fixed offline synthetic conversation by
the normal HTTP client. The live snapshot must contain the exact receipt;
after the real owner shutdown, a bounded read confirms the original row and
no other conversation or messages. Before closing the original final native
holds, the observed SQLite connections must actually be closed. A clean
receipt also requires stopped worker/reminder threads, released native holds,
closed listener, and a releasable independent lease. No rerun, application restart, model, phone, real user
profile or cleanup of existing state is involved. The disposable VM's own
teardown disposes its test profile. The observer does not forcibly stop a
pending runtime or reinterpret an unconfirmed shutdown as success.

Do not report installed, standard-user, restart ownership, or release from
this gate. The portable tests replace only fixture path/NTFS observations
and exercise actual source HTTP/SQLite; they do not satisfy the native gate.
