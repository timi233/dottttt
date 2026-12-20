# Fresh ordinary workspace → listener → guarded exit (source review)

Ordinary `serve(on_ready=...)` opens the conventional SQLite files *before*
its callback. Calling that and the fresh scope together would either miss
first-open custody or attempt to open and lease the final files twice.
This opt-in review therefore binds the ordinary listener first, enters one
create-only staged native scope from an explicit synthetic fixture factory,
and installs that scope's exact live
Workbench, AssistantStore and MarkdownActions in the existing Handler. No
second listener or final SQLite open is used. The UI binds the existing
owner signal to that listener's port. The normal service and installer
still do not import this composition; the review has no default storage factory.

One complete, benign local conversation creation is held at its response
writer by a synthetic test gate after its commit, using the real HTTP handler.
The receipt stays pending and ownership stays held, rather than claiming
exit or cancellation. After the original writer returns, the same owner
joins both background threads, closes all five SQLite connections, releases
the native guards and closes the listener. The exact receipt and one saved
row remain. A listener occupied before startup leaves storage untouched.
An existing conventional path is rejected without SQLite or replacement.

Run the source review with `python -B -m unittest -v test_fresh_ordinary_shutdown_review`.
The Tk case requires a real display.

Linux substitutes native directory/file handles and KnownFolder; it exercises
real SQLite, HTTP and Tk, not real Windows identity or installed behaviour.
The Windows source control is deliberately limited to disposable hosted
runner temp with its own synthetic KnownFolder. It does not prove the app's
real profile resolution, continuous custody across MoveFileEx, restart
authority, phone readiness, or an installed release.

The production next step is to give the common ordinary service one reviewed
internal storage-provider seam **between exclusive listener construction and
its first SQLite open**, keeping the conventional provider for existing data
and the create-only provider in a separately verified fresh same-call lane.
The provider must yield the original stores to one dispatcher and retain
their native guards through actual worker/scheduler/request drain; completion
must require confirmed listener release too. Reuse the strict frozen overlay
and package checks rather than bypassing them. Before any default activation,
separate deliberately bounded request I/O from store admission or keep
unfinished work visible without claiming a deadline or automatic retry. The
writer gate demonstrates the ownership transition, not a network deadline or
a mitigation for an unresponsive peer. Actual Windows hosted plus standalone
installed acceptance and a separate restart provenance decision remain.
