# Fresh ordinary workspace → listener → guarded exit (opt-in runtime)

Ordinary `serve(on_ready=...)` opens conventional SQLite files *before* its
callback. Calling it alongside the fresh scope would miss first-open custody
or open and lease the final files twice.

The Windows-only candidate in [`windows_ordinary_owned_runtime.py`](../../windows_ordinary_owned_runtime.py)
requires literal in-process fresh consent and accepts no workspace path,
provider, or mobile configuration. It binds the existing exclusive loopback
listener before entering the existing create-only storage scope. It gives
the ordinary Handler the scope's exact live Workbench, AssistantStore and
MarkdownActions, not a second SQLite set. The same owner starts and drains
ordinary requests and background threads, then leaves the protected scope
and closes the original socket. A startup failure does not fall back to
opening existing data. The stock launcher, `server.py` and both packaging
allowlists still do not import or activate this candidate.

The Tk seam consumes only the owner-bound signal and port. While a complete
local response's writer is held by a synthetic gate, the UI shows that
work remains, and neither closes nor claims cancellation. When the writer
continues, the original response arrives once and one exact saved row
remains. Closure is confirmed only after every connection, guard, background
thread and listener releases. If cleanup raises, the signal cannot confirm
closure. A request to exit before readiness never publishes an active
service; it is not a promise that already started workspace creation was
rolled back. An occupied listener leaves storage untouched, and a
preexisting conventional path is refused without SQLite or replacement.

Run `python -B -m unittest -v test_fresh_ordinary_shutdown_review`. The tests
exercise the product candidate rather than a duplicate service lifecycle.
Linux substitutes native file handles and KnownFolder, while exercising real
SQLite, HTTP and Tk (when a display exists). The Windows source control is
limited to disposable hosted runner temp with its own synthetic KnownFolder.
Neither proves true installation profile resolution, continuous child-handle
custody across MoveFileEx, trusted process restart, phone readiness or release.

Before activating any launcher, keep the provider between exclusive
bind and the very first SQLite open, and use the one guarded teardown boundary
for all stores and requests. Do not graft it onto the late ordinary readiness
callback, silently fall back to a legacy path, or treat one closed process as
restart provenance. `start()` awaits readiness and is not a Tk timer callback.
Keep the caller able to surface pending/uncertain ownership if a dialog
disappears. The raw I/O budget is intentionally unchanged: a pending writer
does not prove data loss but can still postpone exit indefinitely. Review
bounded client I/O separately before default enablement, and require hosted
native plus installed fresh-profile evidence and the existing pinned frozen
checks. No package allowlist change is needed for this source candidate.

`WindowsFreshOrdinaryRuntime.closed_and_stopped()` is a zero-wait observation
of this one owner only. A normal CLOSED receipt, completed final bookkeeping
and termination of that specific thread are all required. A never-started or
unpublished service, a held response, a teardown fault, or a CLOSED signal
while the thread still runs must not confirm exit. A future controller may
poll this method to a finite deadline but cannot convert expiry to success,
force termination, reopen files, or switch to the ordinary backend. The Tk
loop does not call or wait on it. The result is neither a native process exit
sample nor permission to reopen the workspace.
